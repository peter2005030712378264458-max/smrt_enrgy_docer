"""Bounded read-only facts for notification curves; never touches the writer queue."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from collections import OrderedDict
import hashlib
import json
import threading
import secrets
import time as clock
from zoneinfo import ZoneInfo

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from .mapping import column_types, source_cte, source_capabilities
from .queries import hourly_query, table
from .runner import fingerprint

ZONE = ZoneInfo('Europe/Moscow')


def profile_settings(controller):
    from .service import build_settings
    p = controller.store.query('SELECT * FROM profiles WHERE active AND validated', one=True)
    if not p:
        raise ValueError('Для уведомлений нужен активный проверенный профиль источника')
    settings = build_settings(p['document'], controller.registry)
    if p['signature'] != fingerprint(settings):
        raise ValueError('Профиль требует проверки текущего алгоритма')
    if settings.profile.get('datasets'):
        from .sources.directory import published
        version = published(controller, p['id'])
        return settings, p['signature'] + ':' + str(version['version'])
    return settings, p['signature']


def electrical_meters(controller, settings):
    from .service import directory_alias
    if settings.profile.get('datasets'):
        row = controller.store.query("""SELECT v.payload FROM published_directory v
            JOIN profiles p ON p.id=v.profile_id WHERE p.signature=%s AND p.validated""",
            (fingerprint(settings),), one=True)
        if not row:
            raise ValueError('Нет опубликованного справочника')
        return [{'sensor_name': d['sensor_name'], 'model': d['model']}
                for d in row['payload']['devices'] if d['kind'] == 'electricity']
    with psycopg.connect(controller.registry[directory_alias(settings.profile, controller.registry)],
                         autocommit=True, row_factory=dict_row, connect_timeout=8) as c:
        c.execute('SET default_transaction_read_only=on')
        c.execute("SET statement_timeout='10s'")
        rows = c.execute("""SELECT sd.sensor_name, dl.device_name AS model
            FROM public.sensor_directory sd JOIN public.device_list dl ON dl.id=sd.device_listid
            JOIN public.device_type dt ON dt.id=dl.device_typeid
            WHERE replace(lower(dt.type),'ё','е')='электросчетчик' ORDER BY sd.sensor_name""").fetchall()
    names = [r['sensor_name'] for r in rows]
    if not names or len(set(names)) != len(names):
        raise ValueError('Электрический справочник пуст или неоднозначен')
    return rows


def stored_hours(settings, meters, days):
    """Fetch the exact requested hours in one snapshot, including nonadjacent dates."""
    if settings.timezone != 'Europe/Moscow':
        return None
    hours = [datetime.combine(day, time(h), ZONE) for day in days for h in range(24)]
    try:
        with psycopg.connect(settings.target_dsn, autocommit=True, row_factory=dict_row,
                             connect_timeout=5, options='-c default_transaction_read_only=on -c statement_timeout=10000') as c:
            rows = c.execute(sql.SQL("""
                SELECT bucket_start,sensor_name,points_count,power_seconds_sum,power_seconds_count
                FROM {} WHERE bucket_start = ANY(%s)
                  AND sensor_name = ANY(%s) AND coverage_profile = %s
                  AND power_seconds_count BETWEEN 0 AND 3600
                  AND (power_seconds_count > 0) = (power_seconds_sum IS NOT NULL)
                ORDER BY bucket_start,sensor_name
            """).format(table(settings.hourly_table)), (hours, list(meters), fingerprint(settings))).fetchall()
    except (psycopg.errors.UndefinedColumn, psycopg.errors.UndefinedTable):
        return None
    expected = {(hour, m) for m in meters for hour in hours}
    if len(rows) != len(expected) or {(r['bucket_start'], r['sensor_name']) for r in rows} != expected:
        return None
    # The writer materializes empty hours. The raw reader emits an hour only
    # for a timestamp or a support interval carried over the hour boundary.
    return [r for r in rows if r['points_count'] or r['power_seconds_count']]


def stored_preview(settings, meters, days):
    rows = stored_hours(settings, meters, days)
    if rows is None:
        return None
    grouped = {d: [] for d in days}
    for row in rows:
        grouped[row['bucket_start'].astimezone(ZONE).date()].append(row)
    result = []
    for day in days:
        begin = datetime.combine(day, time.min, ZONE)
        result.extend(format_hours(grouped[day], day, begin, begin + timedelta(days=1), {}))
    return {'state': 'ready', 'rows': result, 'as_of': datetime.now(ZONE).isoformat()}


def read_day(settings, meters, day, now=None, *, deadline=None):
    now = (now or datetime.now(ZONE)).astimezone(ZONE)
    begin = datetime.combine(day, time.min, ZONE)
    end = min(begin + timedelta(days=1), now.replace(minute=0, second=0, microsecond=0))
    if end <= begin:
        return []
    if day < now.date():
        stored = stored_hours(settings, meters, [day])
        if stored is not None:
            return format_hours(stored, day, begin, end, {})
    rows = source_hours(settings, meters, begin, end, deadline=deadline)
    return format_hours(rows, day, begin, end, settings.profile.get('sensor_map', {}))


def source_hours(settings, meters, begin, end, *, deadline=None, energy_only=True):
    mapping = settings.profile.get('sensor_map', {})
    raw_names = sorted({next((k for k,v in mapping.items() if v == m), m) for m in meters})
    from .sources import staging
    mapped = settings.profile.get('datasets')
    reader = staging.reading(settings, begin-timedelta(seconds=float(settings.sample_seconds)), end) if mapped else psycopg.connect(
        settings.source_dsn, autocommit=True, row_factory=dict_row, connect_timeout=8)
    with reader as c:
        c.execute('SET default_transaction_read_only=on')
        c.execute("SELECT set_config('statement_timeout', %s, false)",
                  (f'{settings.statement_timeout_seconds}s',))
        c.execute('SET jit=off')
        types = staging.types_for(settings.profile) if mapped else column_types(c, settings.profile)
        if 'active_power_w_avg' not in source_capabilities(settings.profile, types)['available_metrics']:
            raise ValueError('В источнике нет общей активной мощности')
        source = sql.SQL('SELECT * FROM ({}) notification_source WHERE sensor_name = ANY({})').format(
            source_cte(settings.profile, types), sql.Literal(raw_names))
        query = hourly_query(settings.source_table, source, sample_seconds=settings.sample_seconds,
                             energy_only=energy_only)
        lookback = timedelta(seconds=float(settings.sample_seconds))
        # Bound sparse disk reads per statement. TEMP input has already been
        # loaded for the entire day, so never rescan it for each slice.
        split = (not mapped and types[settings.profile['columns']['ts']] == 'timestamptz'
                 and lookback <= timedelta(hours=1))
        span = timedelta(hours=2) if split else end - begin
        rows = []
        with c.transaction():
            c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
            start = begin
            while start < end:
                if deadline is not None:
                    remaining = int((deadline - clock.monotonic()) * 1000)
                    if remaining <= 0:
                        raise ValueError('Превышено время проверки источника')
                    if remaining < settings.statement_timeout_seconds * 1000:
                        c.execute("SELECT set_config('statement_timeout', %s, true)", (str(remaining),))
                stop = min(start + span, end)
                batch = c.execute(query, {'start': start-lookback, 'end': stop,
                                          'timezone': 'Europe/Moscow'}).fetchall()
                rows.extend(row for row in batch if start <= row['bucket_start'] < stop)
                start = stop
    return rows


def format_hours(rows, day, begin, end, mapping):
    output, seen = [], set()
    for r in rows:
        if not begin <= r['bucket_start'] < end:
            continue
        meter = mapping.get(r['sensor_name'], r['sensor_name'])
        key = (r['bucket_start'].hour, meter)
        if key in seen:
            raise ValueError('Соответствия объединили разные счётчики')
        seen.add(key)
        seconds = r.get('power_seconds_count') or Decimal(0)
        energy = r.get('power_seconds_sum')
        output.append({'day':day.isoformat(), 'hour':r['bucket_start'].astimezone(ZONE).hour,
            'meter':meter, 'covered_seconds':str(seconds),
            'available_kwh':str(energy/Decimal(3600000)) if energy is not None and r['points_count'] > 0 else None})
    return output


class Reader:
    def __init__(self):
        self.lock = threading.Lock()
        self.snapshot_slot = threading.BoundedSemaphore(1)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='notification-reader')
        self.generation = secrets.token_hex(16)
        self.jobs = OrderedDict()
        self.daily = OrderedDict()

    def invalidate(self):
        with self.lock:
            self.generation = secrets.token_hex(16)

    def _expire(self):
        self.jobs = OrderedDict((k, v) for k, v in self.jobs.items()
            if not v.done() or clock.monotonic() - v.result()['_finished'] <
            (30 if v.result()['state'] == 'error' else 300))

    @staticmethod
    def _status(key, future):
        if not future.done():
            return {'state': 'pending', 'job_id': key, 'detail': 'Чтение покрытия и энергии из источника…'}
        return {k: v for k, v in future.result().items() if not k.startswith('_')}

    def get(self, controller, body):
        now = datetime.now(ZONE)
        with self.lock:
            generation = self.generation
            prefix = generation + now.strftime('%Y%m%d%H') + '-'
            if set(body) == {'job_id'}:
                key = body['job_id']
                self._expire()
                if not isinstance(key, str) or not key.startswith(prefix) or key not in self.jobs:
                    return {'state': 'expired'}
                return self._status(key, self.jobs[key])

        if set(body) != {'days','meters'}:
            raise ValueError('Нужны days и meters')
        days, meters = body['days'], body['meters']
        if (not isinstance(days,list) or not 1 <= len(days) <= 367 or
                not isinstance(meters,list) or not 1 <= len(meters) <= 500 or
                any(not isinstance(m,str) or not m or len(m)>255 for m in meters) or
                len(set(meters)) != len(meters)):
            raise ValueError('Некорректные даты или выбранные счётчики')
        days = sorted(set(date.fromisoformat(d) for d in days))
        if len(days)*len(meters)*24 > 50000:
            raise ValueError('Слишком большая выборка. Уменьшите число дней или счётчиков.')
        if days[-1] > now.date() or (days[-1]-days[0]).days > 428:
            raise ValueError('Недопустимый диапазон чтения')
        settings, signature = profile_settings(controller)
        allowed = {r['sensor_name'] for r in electrical_meters(controller, settings)}
        if not set(meters) <= allowed:
            raise ValueError('Выберите существующие электросчётчики')
        # A complete historical request needs no raw I/O. It must not queue
        # behind an unrelated slow source scan, or occupy a writer slot.
        if days[-1] < now.date() and self.snapshot_slot.acquire(timeout=1):
            try:
                ready = stored_preview(settings, meters, days)
            finally:
                self.snapshot_slot.release()
            if ready is not None:
                with self.lock:
                    if generation == self.generation:
                        return ready
                    return {'state': 'busy', 'detail': 'Профиль изменился. Повторите запрос.'}
        key = prefix + hashlib.sha256(json.dumps([signature,sorted(meters),[str(d) for d in days],
            now.replace(minute=0,second=0,microsecond=0).isoformat()]).encode()).hexdigest()
        with self.lock:
            if generation != self.generation:
                return {'state': 'busy', 'detail': 'Профиль изменился. Повторите запрос.'}
            self._expire()
            if key not in self.jobs:
                if sum(not f.done() for f in self.jobs.values()) >= 3:
                    return {'state':'busy','detail':'Проверка занята. Повторите позже.'}
                if len(self.jobs) >= 6:
                    removable = next((k for k,f in self.jobs.items() if f.done()),None)
                    if removable: self.jobs.pop(removable)
                self.jobs[key] = self.pool.submit(self.run, settings, tuple(sorted(meters)), days, now, (generation, signature))
            return self._status(key, self.jobs[key])

    def run(self, settings, meters, days, now, signature):
        rows, checked = [], []
        started = clock.monotonic()
        try:
            for day in days:
                if clock.monotonic()-started > 600:
                    raise ValueError('Превышено время проверки источника')
                key = (signature, meters, day, now.hour if day==now.date() else None)
                cached = self.daily.get(key)
                ttl = 300 if day==now.date() else 600
                if not cached or clock.monotonic()-cached[0] >= ttl:
                    values = read_day(settings, meters, day, now, deadline=started + 600)
                    cached = (clock.monotonic(),values,datetime.now(ZONE).isoformat())
                    self.daily[key] = cached
                    while len(self.daily)>400 or sum(len(v[1]) for v in self.daily.values())>50000:
                        self.daily.popitem(last=False)
                rows.extend(cached[1]); checked.append(cached[2])
            return {'state':'ready','rows':rows,'as_of':min(checked),
                    'read_finished_at':datetime.now(ZONE).isoformat(),'_finished':clock.monotonic()}
        except Exception as e:
            return {'state':'error','detail':str(e) if isinstance(e,ValueError) else
                'Источник недоступен или чтение превысило время. Показания не заменены нулями.',
                '_finished':clock.monotonic()}


READER = Reader()
