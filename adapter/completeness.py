"""Read-only calendar of electrical data completeness, separate from writers."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import hashlib
import json
import logging
import os
import threading
import time as clock

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from .availability import ZONE, classify, stats_query
from .sources import staging
from .mapping import column_types, source_capabilities, source_cte
from .queries import phase_total
from .runner import fingerprint

LOG = logging.getLogger('adapter.completeness')
ALGORITHM_VERSION = 1


def year_bounds(year, now=None):
    today = (now or datetime.now(ZONE)).astimezone(ZONE).date()
    if isinstance(year, bool) or not isinstance(year, int) or not 2 <= year <= today.year:
        raise ValueError('Выберите год от 2 до текущего года по Москве')
    start, end = date(year, 1, 1), date(year + 1, 1, 1)
    return start, end, min(end, today), today


def dates(start, end):
    return [start + timedelta(days=i) for i in range((end - start).days)]


def parse_parameters(parameters, now=None):
    if set(parameters) - {'year', 'refresh'} or any(len(v) != 1 for v in parameters.values()):
        raise ValueError('Недопустимые параметры календаря')
    raw = parameters.get('year', [str((now or datetime.now(ZONE)).astimezone(ZONE).year)])[0]
    refresh = parameters.get('refresh', ['0'])[0]
    if not raw.isascii() or not raw.isdigit() or len(raw) > 4 or refresh not in ('0', '1'):
        raise ValueError('Некорректный год или параметр обновления')
    year = int(raw)
    year_bounds(year, now)
    return year, refresh == '1'


class Calendar:
    """Pure rollup; absence of a verified daily read is never a measured zero."""
    def __init__(self, year, devices, now=None):
        self.start, self.end, self.completed_end, self.today = year_bounds(year, now)
        self.year, self.devices = year, devices
        self.statistics, self.checked, self.failed, self.finished = {}, {}, set(), {}
        self.stale = set()

    def accept(self, day, rows, checked_at, stale=False):
        for series in self.statistics.values():
            series.pop(day, None)
        for affected in dates(max(day,self.start), min(day+timedelta(days=31),self.end)):
            self.finished.pop(affected, None)
        if stale:
            self.stale.add(day)
        else:
            self.stale.discard(day)
        for row in rows:
            self.statistics.setdefault(row['sensor_name'], {})[day] = {
                'valid': int(row['valid']), 'records': int(row['records']),
                'cadence': row.get('cadence'), 'last_valid': row.get('last_valid'),
            }
        self.checked[day] = checked_at
        self.failed.discard(day)

    def day(self, day, pending=False):
        if day in self.finished:
            return self.finished[day]
        total = len(self.devices)
        row = dict(date=day.isoformat(), state='unknown', completeness_percent=None,
                   evaluated_meters=0, unknown_meters=total, limitations={}, data_checked_from=None)
        if day >= self.today:
            row['state'] = 'unfinished' if day == self.today else 'future'
            row['unknown_meters'] = 0
            return row
        if day not in self.checked:
            waiting = pending and day not in self.failed
            row.update(state='pending' if waiting else 'unknown',
                       limitations={'pending' if waiting else 'source_unavailable': total})
            return row
        history = dates(day - timedelta(days=30), day)
        complete_history = all(d in self.checked for d in history)
        classified = {}
        needs_reference = any(self.statistics.get(d['sensor_name'], {}).get(day, {}).get('valid', 0) > 0
                              for d in self.devices)
        if complete_history and needs_reference:
            begin = datetime.combine(day, time.min, ZONE)
            classified = {r['id']: r for r in classify(
                self.devices, self.statistics, begin, begin + timedelta(days=1))[0]}
        values, limitations, reference_used = [], {}, False
        for device in self.devices:
            count = self.statistics.get(device['sensor_name'], {}).get(day, {}).get('valid', 0)
            if count == 0:
                values.append(Decimal(0))
            elif complete_history and classified[device['id']]['coverage_percent'] is not None:
                values.append(min(Decimal(100), Decimal(str(classified[device['id']]['coverage_percent']))))
                reference_used = True
            else:
                reason = 'reference_unavailable' if complete_history else 'history_incomplete'
                limitations[reason] = limitations.get(reason, 0) + 1
        row.update(completeness_percent=float(sum(values) / len(values)) if values else None,
                   evaluated_meters=len(values), unknown_meters=total - len(values), limitations=limitations,
                   data_checked_from=min(self.checked[d] for d in [day, *history]
                                         if d in self.checked).isoformat())
        row['state'] = ('partial' if len(values) < total else 'known') if values else 'unknown'
        stale = day in self.stale or (any(d in self.stale for d in history) and reference_used)
        if stale and values:
            row['state'] = 'partial'
            row['is_stale'] = True
            row['limitations']['stale_data'] = len(values)
            if any(d in self.failed for d in [day,*history]):
                row['limitations']['source_unavailable'] = len(values)
        if not stale and (complete_history or len(values) == total):
            self.finished[day] = row
        return row

    def report(self, pending=False, progress=None):
        rows = [self.day(day, pending) for day in dates(self.start, self.end)]
        partial = any(r['state'] in ('partial', 'unknown') for r in rows)
        return dict(state='pending' if pending else 'partial' if partial and self.devices else 'ready',
                    year=self.year, timezone='Europe/Moscow', as_of_date=self.today.isoformat(),
                    total_meters=len(self.devices), days=rows, progress=progress or {},
                    poll_after_seconds=3 if pending else None)


def resolve_profile(controller):
    from .service import build_settings, directory_alias
    profile_id = os.environ.get('ENERGY_AVAILABILITY_PROFILE_ID')
    profile = controller.store.profile(profile_id) if profile_id else controller.store.query(
        'SELECT * FROM profiles WHERE active AND validated', one=True)
    if not profile or not profile['validated']:
        raise ValueError('Для карты нужен проверенный профиль источника')
    registry = dict(controller.registry)
    settings = build_settings(profile['document'], registry)
    if profile['signature'] != fingerprint(settings):
        raise ValueError('Профиль требует проверки текущего алгоритма')
    directory_dsn = registry[directory_alias(settings.profile, registry)]
    key = hashlib.sha256(json.dumps([
        ALGORITHM_VERSION, controller.store.schema, str(profile['id']), profile['signature'],
        settings.profile, settings.source_dsn, directory_dsn,
    ], sort_keys=True, default=str).encode()).hexdigest()
    return settings, directory_dsn, key, str(profile['id']), profile['signature']


def read_context(controller, resolved=None):
    settings, directory_dsn, profile_key, profile_id, signature = resolved or resolve_profile(controller)
    mapped = settings.profile.get('datasets')
    if mapped:
        from .sources.directory import published
        version = published(controller, profile_id)
        devices = [d for d in version['payload']['devices'] if d['kind'] == 'electricity']
        signature = [signature, version['version']]
    else:
        with psycopg.connect(directory_dsn, autocommit=True, row_factory=dict_row, connect_timeout=8) as conn:
            conn.execute('SET default_transaction_read_only=on')
            conn.execute("SET statement_timeout='15s'")
            devices = conn.execute('''SELECT sd.id,sd.sensor_name,sd.device_listid AS model_id
                FROM public.sensor_directory sd
                JOIN public.device_list dl ON dl.id=sd.device_listid
                JOIN public.device_type dt ON dt.id=dl.device_typeid
                WHERE replace(lower(dt.type),'ё','е')='электросчетчик' ORDER BY sd.id''').fetchall()
    if (len({d['id'] for d in devices}) != len(devices)
            or len({d['sensor_name'] for d in devices}) != len(devices)
            or any(not d['sensor_name'] or not d['sensor_name'].strip() for d in devices)):
        raise ValueError('Электрический справочник неоднозначен')
    devices = [{**d, 'kind': 'electricity'} for d in devices]
    checked_at = datetime.now(ZONE)
    types, query = {}, None
    if devices:
        if mapped:
            types = staging.types_for(settings.profile)
        else:
            with psycopg.connect(settings.source_dsn, autocommit=True, row_factory=dict_row, connect_timeout=8) as conn:
                conn.execute('SET default_transaction_read_only=on')
                conn.execute("SET statement_timeout='15s'")
                types = column_types(conn, settings.profile)
        if 'active_power_w_avg' not in source_capabilities(settings.profile, types)['available_metrics']:
            raise ValueError('В источнике недоступна активная мощность')
        clean = [sql.SQL("CASE WHEN {f}::text IN ('NaN','Infinity','-Infinity') THEN NULL ELSE {f} END AS {f}")
                 .format(f=sql.Identifier(field)) for field in ('pt', 'p1', 'p2', 'p3')]
        source = sql.SQL('SELECT ts,sensor_name,{} FROM ({}) readings').format(
            sql.SQL(',').join(clean), source_cte(settings.profile, types))
        query = stats_query(source, sql.SQL('(' + phase_total('pt', ('p1', 'p2', 'p3')) + ') <> 0'))
    context = hashlib.sha256(json.dumps([
        ALGORITHM_VERSION, controller.store.schema, profile_id, signature,
        settings.profile, settings.source_dsn, directory_dsn, types, devices,
    ], sort_keys=True, default=str).encode()).hexdigest()
    return settings, devices, query, context, checked_at


def mark_stale(report, reason='stale_data', now=None):
    today = (now or datetime.now(ZONE)).astimezone(ZONE).date().isoformat()
    rows = []
    for item in report.get('days', []):
        if item['date'] >= today:
            item = {**item, 'state':'unfinished' if item['date'] == today else 'future',
                    'completeness_percent':None, 'evaluated_meters':0, 'unknown_meters':0, 'limitations':{}}
        elif item.get('completeness_percent') is not None:
            item = {**item, 'state':'partial', 'is_stale':True,
                    'limitations':{**item.get('limitations',{}), reason:item['evaluated_meters']}}
        elif item['state'] in ('unfinished','future'):
            item = {**item,'state':'pending','limitations':{'pending':report.get('total_meters',0)}}
        rows.append(item)
    return {**report, 'state':'pending', 'days':rows, 'poll_after_seconds':3,
            'as_of_date':today, 'progress':{}}


def source_bounds(conn, settings):
    from .model import table_parts
    column = sql.Identifier(settings.profile['columns']['ts'])
    table = sql.Identifier(*table_parts(settings.profile['source_table']))
    row = conn.execute(sql.SQL('SELECT MIN({c}) AS first,MAX({c}) AS last FROM {t}').format(c=column,t=table)).fetchone()
    first, last = row['first'], row['last']
    if first is None and last is None:
        return None, None
    if first is None or last is None:
        raise ValueError('Не удалось определить границы источника')
    naive = first.tzinfo is None
    if naive:
        row = conn.execute('SELECT %s::timestamp AT TIME ZONE %s AS first, %s::timestamp AT TIME ZONE %s AS last',
                           (first, settings.profile.get('source_timezone','Europe/Moscow'),
                            last, settings.profile.get('source_timezone','Europe/Moscow'))).fetchone()
        first, last = row['first'], row['last']
    # A one-day safety margin also handles non-monotonic naive DST timestamps.
    margin = timedelta(days=1 if naive else 0)
    return first.astimezone(ZONE).date()-margin, last.astimezone(ZONE).date()+margin


def read_year(controller, year, publish, now=None, cache=None, budget=3600,
              stop_requested=lambda: False, force_history=False, resolved=None):
    from .completeness_cache import cache_from_store
    started = clock.monotonic()
    settings, devices, query, context, directory_checked_at = read_context(controller, resolved)
    calendar = Calendar(year, devices, now)
    needed = dates(calendar.start - timedelta(days=30), calendar.completed_end) if devices else []
    cache = cache or cache_from_store(controller.store)
    progress = dict(checked_days=0, total_days=len(needed), reused_days=0, queried_days=0, range_verified_days=0)

    def report(pending):
        result = calendar.report(pending, dict(progress))
        result['directory_checked_at'] = directory_checked_at.isoformat()
        result['generated_at'] = datetime.now(ZONE).isoformat()
        return result

    missing = []
    saved_days = cache.get_days(context, needed)
    for day in needed:
        item = saved_days.get(day)
        if item is None:
            missing.append(day)
        else:
            fresh = not force_history and cache.fresh(day,calendar.today,item[1])
            calendar.accept(day, *item, stale=not fresh)
            if fresh:
                progress['reused_days'] += 1
                progress['checked_days'] += 1
            else:
                missing.append(day)
    publish(report(True))
    mapping = settings.profile.get('sensor_map', {})
    expected = {d['sensor_name'] for d in devices}
    # Include unmapped directory names: raw "a" -> "b" must not merge raw "b".
    identities = {name: name for name in expected if name not in set(mapping.values())}
    for raw, name in mapping.items():
        if name in expected:
            identities[name] = raw
    cache.protect(context, needed)
    conn = None
    try:
        mapped = settings.profile.get('datasets')
        if missing and not mapped and not stop_requested() and clock.monotonic()-started < budget:
            try:
                conn = psycopg.connect(settings.source_dsn, autocommit=True, row_factory=dict_row, connect_timeout=8)
                conn.execute('SET default_transaction_read_only=on')
                conn.execute('SET jit=off')
                seconds = max(1,min(8,int(budget-(clock.monotonic()-started))))
                conn.execute(sql.SQL('SET statement_timeout={}').format(sql.Literal(f'{seconds}s')))
                bounds = source_bounds(conn,settings)
            except (psycopg.Error,ValueError):
                bounds = None
                if conn is not None:
                    conn.close()
                    conn = None
                LOG.warning('Calendar source bounds unavailable; checking days individually')
            if bounds is not None:
                checked = datetime.now(ZONE)
                remaining_days = []
                for day in missing:
                    if bounds[0] is None or day < bounds[0] or day > bounds[1]:
                        cache.put(context,day,[],checked)
                        calendar.accept(day,[],checked)
                        progress['checked_days'] += 1
                        progress['range_verified_days'] += 1
                    else:
                        remaining_days.append(day)
                missing = remaining_days
                publish(report(True))
        for day in missing:
            if stop_requested():
                break
            remaining = min(120, int(budget - (clock.monotonic() - started)))
            if remaining <= 0:
                break
            try:
                if mapped:
                    begin = datetime.combine(day, time.min, ZONE)
                    finish = begin + timedelta(days=1)
                    with staging.reading(settings, begin, finish) as reader:
                        rows = reader.execute(query, {'start':begin, 'end':finish}).fetchall()
                else:
                    if conn is None:
                        conn = psycopg.connect(settings.source_dsn, autocommit=True, row_factory=dict_row,
                                               connect_timeout=min(8, remaining))
                        conn.execute('SET default_transaction_read_only=on')
                        conn.execute('SET jit=off')
                    conn.execute(sql.SQL('SET statement_timeout={}').format(sql.Literal(f'{remaining}s')))
                    begin = datetime.combine(day, time.min, ZONE)
                    rows = conn.execute(query, {'start': begin, 'end': begin + timedelta(days=1)}).fetchall()
                output = []
                for record in rows:
                    raw = record['sensor_name']
                    name = mapping.get(raw, raw)
                    if name not in expected:
                        continue
                    if name in identities and identities[name] != raw:
                        raise ValueError('Соответствия объединили разные счётчики')
                    identities[name] = raw
                    output.append(dict(sensor_name=name, valid=int(record['valid']), records=int(record['records']),
                                       cadence=float(record['cadence']) if record['cadence'] else None,
                                       last_valid=record['last_valid']))
                checked = datetime.now(ZONE)
            except (psycopg.Error, staging.InvalidReading, TimeoutError):
                calendar.failed.add(day)
                if conn is not None:
                    conn.close()
                    conn = None
                LOG.warning('Calendar daily read failed: day=%s', day)
            else:
                cache.put(context, day, output, checked)
                calendar.accept(day, output, checked)
                progress['checked_days'] += 1
            progress['queried_days'] += 1
            publish(report(True))
    finally:
        if conn is not None:
            conn.close()
    return report(False)


class CalendarReader:
    """HTTP only checks in-memory snapshots; storage and source SQL run in the worker."""
    def __init__(self, reader=read_year):
        self.reader = reader
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='completeness')
        self.lock = threading.RLock()
        self.entries = {}
        self.revision = 0
        self.stopping = threading.Event()

    def shutdown(self):
        self.stopping.set()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def start_maintenance(self, controller, stop):
        def maintain():
            last_day = None
            while not stop.is_set():
                now = datetime.now(ZONE)
                if last_day is None or (now.date() != last_day and now.time() >= time(0,30)):
                    self.get(controller,now.year)
                    last_day = now.date()
                stop.wait(60)
        thread = threading.Thread(target=maintain, name='completeness-maintenance', daemon=True)
        thread.start()
        return thread

    def invalidate(self):
        with self.lock:
            self.revision += 1

    def get(self, controller, year, refresh=False, now=None):
        if self.stopping.is_set():
            return dict(state='busy',year=year,poll_after_seconds=5)
        _, _, _, today = year_bounds(year, now)
        resolved = None
        if self.reader is read_year:
            try:
                resolved = resolve_profile(controller)
            except (ValueError, KeyError, psycopg.Error):
                return dict(state='error', year=year, detail='Не удалось проверить полноту данных')
        identity = hashlib.sha256(json.dumps([controller.registry,
            os.environ.get('ENERGY_AVAILABILITY_PROFILE_ID'), resolved[2] if resolved else None,
            self.revision], sort_keys=True).encode()).hexdigest()
        key = (controller.store.schema, year, today, identity)
        with self.lock:
            entry = self.entries.get(key)
            previous = entry['result'] if entry else None
            if entry and entry['future'].done():
                age = clock.monotonic() - entry['completed']
                result = entry['result']
                incomplete = any(d.get('limitations',{}).get(reason)
                                 for d in result.get('days',[])
                                 for reason in ('source_unavailable','history_incomplete'))
                ttl = 600 if result['state'] in ('ready','partial') and not incomplete else 30
                if age >= ttl or (refresh and (not entry.get('full_refresh') or age >= 30)):
                    entry = None
            if entry is None:
                if sum(not e['future'].done() for e in self.entries.values()) >= 2:
                    return dict(state='busy', year=year, poll_after_seconds=5)
                # Never discard running jobs; bound ready responses across contexts.
                finished = sorted((k for k, e in self.entries.items() if e['future'].done()),
                                  key=lambda k: self.entries[k]['completed'], reverse=True)
                for old in finished[1:]:
                    del self.entries[old]
                entry = dict(result=mark_stale(previous,now=now) if previous else Calendar(year, [], now).report(True), completed=0, full_refresh=refresh)
                self.entries[key] = entry

                def publish(result):
                    with self.lock:
                        entry['result'] = result

                def work():
                    try:
                        options = {'now': now}
                        if self.reader is read_year:
                            from .completeness_cache import cache_from_store
                            cache = cache_from_store(controller.store)
                            current = resolve_profile(controller)
                            if current[2] != resolved[2]:
                                raise ValueError('Профиль изменился до начала проверки')
                            saved = cache.snapshot(current[2],year)
                            if saved:
                                publish(mark_stale(saved,now=now))
                            options.update(cache=cache,resolved=current,force_history=refresh)
                            options['stop_requested'] = self.stopping.is_set
                        result = self.reader(controller, year, publish, **options)
                        if self.reader is read_year:
                            cache.save_snapshot(current[2],year,result)
                    except Exception as exc:
                        LOG.warning('Calendar check failed: %s.%s', type(exc).__module__, type(exc).__name__)
                        if isinstance(exc,psycopg.Error) and any(d.get('completeness_percent') is not None for d in entry['result'].get('days', [])):
                            result = {**mark_stale(entry['result'],'source_unavailable',now=now), 'state':'partial'}
                        else:
                            result = dict(state='error', year=year, detail='Не удалось проверить полноту данных')
                    with self.lock:
                        entry['result'] = result
                        entry['completed'] = clock.monotonic()
                        completed = sorted((k for k, e in self.entries.items() if e['completed']),
                                           key=lambda k: self.entries[k]['completed'], reverse=True)
                        for old in completed[2:]:
                            del self.entries[old]
                    return result

                entry['future'] = self.pool.submit(work)
            return entry['result']


REPORTS = CalendarReader()
