"""Private control API; a durable queue is consumed by one elected worker."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import logging
import math
import os
import signal
import threading
from urllib.parse import urlparse, parse_qs
import uuid
from zoneinfo import ZoneInfo

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .mapping import validate_profile
from .sources import provider, PostgreSQL
from .sources.directory import directory, digest
from .connections import saved_connections, add_connection, check_connection, registry_path, validate_registry
from .model import Settings, table_parts
from .runner import refresh, RefreshError, RefreshInterrupted, ProfileIncompatible, fingerprint, directory_signature
from .store import Store

LOG = logging.getLogger('adapter')


def serial(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value) if value.is_finite() else str(value)
    return str(value)


def clean_json(value):
    if isinstance(value, dict):
        return {key: clean_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean_json(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return json.loads(json.dumps(value, default=serial, allow_nan=False))


def connections():
    # Only server-side aliases, never accept connection strings over HTTP.
    registry = validate_registry(json.loads(os.environ.get('ENERGY_ADAPTER_CONNECTIONS', '{}')))
    if os.environ.get('ENERGY_AGG_SOURCE_DSN'):
        registry.setdefault('paradigm', os.environ['ENERGY_AGG_SOURCE_DSN'])
    directory_dsn = os.environ.get('ENERGY_AGG_DIRECTORY_DSN')
    if directory_dsn:
        if 'directory' in registry and registry['directory'] != directory_dsn:
            raise ValueError('Псевдоним directory уже задан с другим подключением')
        registry['directory'] = directory_dsn
    saved = saved_connections()
    if set(saved) & set(registry):
        raise ValueError('Имена сохранённых и серверных подключений пересекаются')
    merged = {**registry, **saved}
    if not merged and registry_path() is None:
        raise ValueError('Настройте серверные подключения ENERGY_ADAPTER_CONNECTIONS')
    return merged


def directory_alias(document, registry):
    """Explicit profile choice wins; otherwise use the dedicated metadata reader."""
    alias = document.get('directory_connection') or (
        'directory' if 'directory' in registry and not document.get('datasets') else document['connection'])
    if alias not in registry:
        raise ProfileIncompatible('Неизвестное подключение справочника')
    return alias


def build_settings(document, registry):
    profile = validate_profile(document)
    if profile.get('connection') not in registry or profile.get('connection') == 'directory':
        raise ProfileIncompatible('Неизвестное серверное подключение')
    directory = registry[directory_alias(profile, registry)]
    source = registry[profile['connection']]
    if profile.get('datasets'):
        from .sources.profile import CATALOG
        for key, spec in profile['datasets'].items():
            if provider(directory if key in CATALOG else source).kind != spec['kind']:
                raise ProfileIncompatible(f'{key}: тип подключения не совпадает с профилем')
    elif not isinstance(source, str) or not isinstance(directory, str):
        raise ProfileIncompatible('MongoDB требует профиль версии 2')
    return Settings(registry[profile['connection']], os.environ['ENERGY_AGG_TARGET_DSN'],
                    source_table=profile['source_table'], profile=profile,
                    directory_dsn=directory if profile.get('datasets') else None,
                    sample_seconds=Decimal(str(profile['sample_seconds'])), timezone=profile.get('timezone', 'Europe/Moscow'),
                    lookback_days=0, statement_timeout_seconds=int(os.environ.get('ENERGY_ADAPTER_STATEMENT_TIMEOUT', '120')))


def directory_names(document, registry):
    dsn = registry[directory_alias(document, registry)]
    with PostgreSQL(dsn).reader() as conn:
        try:
            names = [row['name'] for row in conn.execute(sql.SQL('SELECT {}::text AS name FROM {}').format(
                sql.Identifier(document.get('directory_column', 'sensor_name')),
                sql.Identifier(*table_parts(document.get('directory_table', 'public.sensor_directory'))))).fetchall()]
        except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn,
                psycopg.errors.InvalidSchemaName, psycopg.errors.InsufficientPrivilege) as exc:
            raise ProfileIncompatible('Таблица или столбец справочника недоступны; агрегаты не изменены') from exc
        if not names or any(name is None or not name.strip() for name in names):
            raise ProfileIncompatible('Справочник пуст или содержит пустые идентификаторы; агрегаты не изменены')
        return set(names)


def schedule_ranges(profile, now, repeat_minutes):
    today = now.astimezone(ZoneInfo(profile['document'].get('timezone', 'Europe/Moscow'))).date()
    begin = profile.get('attempted_until') or profile['processed_until'] or today-timedelta(days=1)
    if begin < today:
        yield begin, today, f"{profile['id']}:{today}:daily"
    local = now.astimezone(ZoneInfo('Europe/Moscow'))
    if repeat_minutes and local.hour*60+local.minute >= repeat_minutes:
        yield today-timedelta(days=1), today, f"{profile['id']}:{today}:repeat"


class Controller:
    def __init__(self, store, registry):
        self.store, self.registry = store, registry

    def dispatch(self, method, path, body):
        if method == 'POST' and path.strip('/') in ('connections', 'connections/test'):
            if path.strip('/') == 'connections/test':
                alias, _ = check_connection(body)
                return {'alias': alias, 'status': 'ok'}
            result = add_connection(body, self.registry)
            self.registry = {**self.registry, **saved_connections()}
            return result
        parts = urlparse(path)
        route = parts.path.strip('/').split('/')
        if method == 'GET' and route == ['device-availability']:
            from .availability import REPORTS
            params = parse_qs(parts.query)
            if set(params) - {'period', 'refresh'}:
                raise ValueError('Неизвестные параметры отчёта')
            return REPORTS.get(self, params.get('period', ['day'])[0],
                               refresh=params.get('refresh', ['0'])[0] == '1')
        if method == 'GET' and route == ['device-completeness']:
            from .completeness import REPORTS, parse_parameters
            year, refresh = parse_parameters(parse_qs(parts.query, keep_blank_values=True))
            return REPORTS.get(self, year, refresh=refresh)
        if method == 'GET' and route == ['notification-meters']:
            from .notification_data import electrical_meters, profile_settings
            settings, _ = profile_settings(self)
            return {'meters': electrical_meters(self, settings)}
        if method == 'POST' and route == ['notification-data']:
            from .notification_data import READER
            return READER.get(self, body)
        if method == 'GET' and route == ['live-hours']:
            from .live import live_hours
            return live_hours(self)
        if method == 'GET' and route == ['health']:
            self.store.query('SELECT id FROM settings WHERE id=1')
            return {'status': 'ok', 'algorithm_version': 3, 'control_schema': self.store.schema}
        if method == 'GET' and route == ['connections']:
            return sorted(alias for alias in self.registry if alias != 'directory')
        if method == 'GET' and route in (['tables'], ['source-info']):
            alias = parse_qs(parts.query).get('connection', [''])[0]
            if alias not in self.registry or alias == 'directory':
                raise ValueError('Неизвестное подключение')
            source = provider(self.registry[alias])
            if route == ['source-info']:
                return {'kind': source.kind, 'objects': source.objects()}
            return source.objects()
        if method == 'GET' and route == ['profiles']:
            return self.store.query("SELECT * FROM profiles WHERE document ? 'columns' ORDER BY created_at DESC LIMIT 100")
        if method == 'POST' and route == ['profiles']:
            document = validate_profile(body)
            signature = fingerprint(build_settings(document, self.registry))
            return self.store.query('INSERT INTO profiles(id,document,signature) VALUES(%s,%s,%s) RETURNING *',
                                    (str(uuid.uuid4()), Jsonb(document), signature), one=True)
        if method == 'POST' and len(route) == 3 and route[0] == 'profiles' and route[2] == 'activate':
            profile = self.store.profile(route[1])
            if profile['signature'] != fingerprint(build_settings(profile['document'], self.registry)):
                raise ValueError('Нужна новая версия профиля и предварительный расчёт нового алгоритма')
            snapshot = None
            if profile['document'].get('datasets'):
                snapshot = directory(profile['document'], self.registry)
            self.store.activate(route[1], snapshot)
            self.directory_revision = getattr(self, 'directory_revision', 0) + 1
            from .completeness import REPORTS as calendar_reports
            from .notification_data import READER
            READER.invalidate()
            calendar_reports.invalidate()
            return self.store.profile(route[1])
        if route == ['schedule']:
            if method == 'GET':
                state = self.store.query('SELECT * FROM settings WHERE id=1', one=True)
                profile = self.store.query('SELECT * FROM profiles WHERE active', one=True)
                state['active_profile'] = profile
                if profile and profile['document'].get('datasets'):
                    version = self.store.query('SELECT published_at FROM published_directory', one=True)
                    state['directory_published_at'] = version['published_at'] if version else None
                state['next_run'] = (datetime.combine(datetime.now(ZoneInfo('Europe/Moscow')).date()+timedelta(days=1),
                    datetime.min.time(), ZoneInfo('Europe/Moscow')).isoformat()) if state['enabled'] else None
                return state
            if method == 'POST':
                if set(body) - {'enabled', 'repeat_minutes'}:
                    raise ValueError('Неизвестные настройки расписания')
                for key in ('enabled',):
                    if key in body and not isinstance(body[key], bool):
                        raise ValueError('Ожидается логическое значение')
                if 'repeat_minutes' in body and (type(body['repeat_minutes']) is not int or not 0 <= body['repeat_minutes'] <= 1439):
                    raise ValueError('Повтор: от 0 до 1439 минут после полуночи')
                if body.get('enabled') and not self.store.query('SELECT id FROM profiles WHERE active AND validated'):
                    raise ValueError('Нет проверенного активного профиля')
                for key, value in body.items():
                    self.store.query(sql.SQL('UPDATE settings SET {}=%s WHERE id=1').format(sql.Identifier(key)), (value,))
                return self.dispatch('GET', '/schedule', {})
        if method == 'GET' and route == ['jobs']:
            if parse_qs(parts.query).get('compact') == ['1']:
                return self.store.query("""
                    SELECT id, profile_id, kind, status, date_from, date_to, created_at, error,
                           COALESCE((summary->>'completed_days')::int, completed) AS completed_days,
                           COALESCE((summary->>'skipped_days')::int, skipped) AS skipped_days,
                           warnings
                    FROM (SELECT * FROM jobs ORDER BY created_at DESC LIMIT 50) j
                    CROSS JOIN LATERAL (
                        SELECT count(*) FILTER (WHERE e->>'event'='day') AS completed,
                               count(*) FILTER (WHERE e->>'event'='day_skipped') AS skipped,
                               (array_agg(e ORDER BY n DESC) FILTER (WHERE e->>'event'='summary'))[1] AS summary,
                               COALESCE(jsonb_agg(jsonb_build_object('date', e->'date', 'warnings', e->'warnings')
                                   ORDER BY n) FILTER (WHERE jsonb_array_length(e->'warnings') > 0), '[]') AS warnings
                        FROM jsonb_array_elements(j.events) WITH ORDINALITY AS log(e,n)
                    ) totals ORDER BY created_at DESC""")
            return self.store.query('SELECT * FROM jobs ORDER BY created_at DESC LIMIT 50')
        if method == 'GET' and route == ['day-results']:
            profile_id = parse_qs(parts.query).get('profile_id', [''])[0]
            return self.store.query('SELECT * FROM day_results WHERE profile_id=%s ORDER BY day DESC LIMIT 366',
                                    (profile_id,))
        if method == 'GET' and len(route) == 2 and route[0] == 'jobs':
            return self.store.job(route[1])
        if method == 'POST' and route == ['inspect']:
            # Inspection needs only table/alias; not an approved measurement mapping.
            alias, table = body['connection'], body['source_table']
            if alias not in self.registry or alias == 'directory':
                raise ValueError('Неизвестное подключение')
            if set(body) - {'connection', 'source_table'}:
                raise ValueError('Ожидаются подключение и имя объекта')
            if provider(self.registry[alias]).kind == 'mongodb':
                from .sources.mongo import collection_name
                collection_name(table)
            else:
                table_parts(table)
            # Store an immutable inspection document, not an activatable profile.
            profile = self.store.query('INSERT INTO profiles(id,document) VALUES(%s,%s) RETURNING *',
                (str(uuid.uuid4()), Jsonb({'connection': alias, 'source_table': table, 'name': 'Обследование'})), one=True)
            return self.store.enqueue(profile['id'], 'inspect')
        if method == 'POST' and route == ['jobs']:
            profile = self.store.profile(body['profile_id'])
            build_settings(profile['document'], self.registry)
            kind = body.get('kind', 'preview')
            if kind not in ('preview', 'apply'):
                raise ValueError('Разрешены preview и apply')
            begin, end = date.fromisoformat(body['from']), date.fromisoformat(body['to'])
            if begin >= end or (end-begin).days > 366:
                raise ValueError('Выберите диапазон от 1 до 366 дней; конечная дата не включается')
            preview_id = body.get('preview_id')
            if kind == 'apply':
                if profile['document'].get('datasets') and body.get('replace_confirmed') is not True:
                    raise ValueError('Подтвердите замену агрегатов')
                preview = self.store.job(preview_id or '')
                if preview['kind'] != 'preview' or preview['status'] != 'succeeded' or preview['profile_id'] != profile['id'] or preview['date_from'] != begin or preview['date_to'] != end:
                    raise ValueError('Нужен успешный предварительный расчёт того же профиля и диапазона')
                plan = preview_event(preview, 'plan')
                effective_end = min(end, datetime.now(ZoneInfo('Europe/Moscow')).date())
                if not plan or date.fromisoformat(plan['to_exclusive'][:10]) != effective_end:
                    raise ValueError('После предварительного расчёта изменилась граница завершённых суток. Повторите проверку.')
                if not preview_event(preview, 'schema'):
                    raise ValueError('Нужен новый предварительный расчёт с проверкой доступных столбцов')
            return self.store.enqueue(profile['id'], kind, begin, end, preview_id)
        raise ValueError('Неизвестная операция')


def preview_event(preview, event_type):
    if not preview:
        return {}
    return next((event for event in reversed(preview['events']) if event['event'] == event_type), {})


def apply_preview_schema(store, job, now):
    preview = store.job(job.get('preview_id') or '')
    if (preview['status'] != 'succeeded' or preview['kind'] != 'preview'
            or preview['profile_id'] != job['profile_id']
            or (preview['date_from'], preview['date_to']) != (job['date_from'], job['date_to'])):
        raise ValueError('Нужен успешный предварительный расчёт того же профиля и диапазона')
    plan = preview_event(preview, 'plan')
    if not plan or plan.get('algorithm_version') != 3:
        raise ValueError('Выполните новый предварительный расчёт текущего алгоритма')
    effective_end = min(job['date_to'], now.astimezone(ZoneInfo('Europe/Moscow')).date())
    if date.fromisoformat(plan['to_exclusive'][:10]) != effective_end:
        raise ValueError('После предварительного расчёта изменилась граница завершённых суток. Повторите проверку.')
    schema = preview_event(preview, 'schema')
    if not schema.get('signature') or not schema.get('directory_signature'):
        raise ValueError('Выполните новый предварительный расчёт с проверкой столбцов и справочника')
    return schema


def process_job(controller, job, stop_requested=None):
    store = controller.store
    profile_record = store.profile(job['profile_id'])
    document = profile_record['document']
    if job['kind'] == 'inspect':
        inspection = provider(controller.registry[document['connection']]).inspect(document['source_table'])
        store.event(job['id'], clean_json({'event': 'inspection', **inspection}))
        return
    kind = job['kind']
    writing = kind in ('apply', 'scheduled')
    if kind == 'scheduled' and not profile_record['active']:
        raise ValueError('Профиль задания больше не активен')
    if writing and not profile_record['validated']:
        raise ValueError('Допуск профиля закрыт. Выполните успешный предварительный расчёт.')
    from .completeness import REPORTS as calendar_reports

    latest = store.latest_preview(job['profile_id'])
    preview_id = latest['id'] if latest else None
    approved = preview_event(latest, 'schema') if profile_record['validated'] else {}

    def block(reason):
        if store.revoke_profile(job, reason, preview_id):
            from .notification_data import READER
            READER.invalidate()
            calendar_reports.invalidate()

    def observe_schema(signature):
        if signature != approved.get('signature'):
            block('Структура источника изменилась после предварительного расчёта.')

    def guard_write():
        if mapped and digest(directory(document, controller.registry)) != catalog_signature:
            raise ProfileIncompatible('Справочник изменился перед записью')
        return store.guard_write(job['profile_id'], preview_id, scheduled=kind == 'scheduled')

    now = datetime.now(timezone.utc)
    days = []

    def emit(event):
        if event['event'] == 'day':
            days.append(event)
        if writing and event['event'] in ('day', 'day_skipped'):
            store.record_day(job['profile_id'], job['id'], event, scheduled=kind == 'scheduled')
        store.event(job['id'], clean_json(event))

    try:
        settings = build_settings(document, controller.registry)
        if profile_record['signature'] != fingerprint(settings):
            raise ProfileIncompatible('Подключения или параметры назначения изменились. Создайте и проверьте новую версию профиля.')
        if writing and (not approved.get('signature') or not approved.get('directory_signature')):
            raise ProfileIncompatible('Нет сохранённых подписей. Выполните новый предварительный расчёт.')
        if kind == 'apply':
            preview = apply_preview_schema(store, job, now)
            if any(preview[key] != approved[key] for key in ('signature', 'directory_signature')):
                raise ValueError('Этот предварительный расчёт использует устаревшие подписи. Повторите проверку диапазона.')
        mapped = bool(document.get('datasets'))
        if mapped:
            snapshot = directory(document, controller.registry)
            catalog_signature = digest(snapshot)
            allowed = {d['sensor_name'] for d in snapshot['devices']}
            if kind == 'scheduled':
                published = store.query('SELECT signature FROM published_directory WHERE profile_id=%s',
                                        (profile_record['id'],), one=True)
                if not published or published['signature'] != catalog_signature:
                    raise ProfileIncompatible('Требуется публикация актуального справочника')
        else:
            allowed = directory_names(document, controller.registry)
            catalog_signature = directory_signature(allowed)
        if approved and approved.get('directory_signature') != catalog_signature:
            reason = 'Состав справочника изменился; выполните новый предварительный расчёт'
            if writing:
                raise ProfileIncompatible(reason)
            block(reason)
        refresh(settings, start=job['date_from'], end=job['date_to'], apply=writing, now=now,
                emit=emit, allowed_sensors=allowed, stop_requested=stop_requested,
                expected_schema_signature=approved['signature'] if writing else None,
                observe_source_schema=observe_schema if not writing and approved else None,
                write_guard=guard_write, catalog_signature=catalog_signature)
    except ProfileIncompatible as exc:
        block(str(exc))
        raise
    if not days:
        raise RefreshError('В диапазоне нет завершённых суток; запись не выполнялась')
    if kind == 'preview' and store.complete_preview(job, preview_id):
        from .notification_data import READER
        READER.invalidate()
        calendar_reports.invalidate()


def worker(controller, stop):
    """One leader across replicas; PostgreSQL releases leadership on disconnect."""
    while not stop.is_set():
        try:
            with psycopg.connect(controller.store.dsn, autocommit=True, row_factory=dict_row, connect_timeout=8) as leader:
                if not leader.execute('SELECT pg_try_advisory_lock(482019771) AS acquired' if controller.store.schema == 'adapter_control'
                    else 'SELECT pg_try_advisory_lock(hashtextextended(%s,482019771)) AS acquired',
                    () if controller.store.schema == 'adapter_control' else (controller.store.schema,)).fetchone()['acquired']:
                    stop.wait(5)
                    continue
                controller.store.query("UPDATE jobs SET status='queued', error='Возобновлено после перезапуска' WHERE status='running'")
                while not stop.is_set():
                    leader.execute('SELECT 1')
                    state = controller.store.query('SELECT * FROM settings WHERE id=1', one=True)
                    if state['enabled']:
                        profile = controller.store.query('SELECT * FROM profiles WHERE active AND validated', one=True)
                        if profile:
                            for begin, end, slot in schedule_ranges(profile, datetime.now(timezone.utc), state['repeat_minutes']):
                                controller.store.enqueue(profile['id'], 'scheduled', begin, end, slot=slot)
                    job = controller.store.claim()
                    if not job:
                        stop.wait(2)
                        continue
                    try:
                        process_job(controller, job, stop.is_set)
                        if job['kind'] != 'preview':
                            controller.store.query("""UPDATE jobs SET status='succeeded', finished_at=now()
                                WHERE id=%s AND status='running' AND attempts=%s""", (job['id'], job['attempts']))
                    except Exception as exc:
                        if isinstance(exc, RefreshInterrupted):
                            controller.store.query("""UPDATE jobs SET status='queued',attempts=attempts-1,error=%s
                                WHERE id=%s AND status='running' AND attempts=%s""", (str(exc), job['id'], job['attempts']))
                            continue
                        from .sources.mongo import SourceUnavailable
                        retry = job['kind'] == 'scheduled' and job['attempts'] < 5 and isinstance(exc, (psycopg.OperationalError, SourceUnavailable))
                        message = ('Ошибка PostgreSQL; проверьте доступность, права и структуру' if isinstance(exc, psycopg.Error)
                                   else str(exc) if isinstance(exc, (ValueError, RefreshError)) else 'Внутренняя ошибка задания')
                        controller.store.query('''UPDATE jobs SET status=%s,error=%s,finished_at=now(),
                            available_at=now()+interval '5 minutes' WHERE id=%s AND status='running' AND attempts=%s''',
                            ('queued' if retry else 'failed', message, job['id'], job['attempts']))
                        LOG.error('job=%s status=%s error=%s', job['id'], 'retry' if retry else 'failed', message)
        except Exception:
            LOG.error('Worker unavailable; retrying control database connection')
            stop.wait(5)


def serve():
    token = os.environ.get('ENERGY_ADAPTER_TOKEN', '')
    if len(token) < 24:
        raise ValueError('ENERGY_ADAPTER_TOKEN: задайте внутренний токен длиной не менее 24 символов')
    store = Store(os.environ.get('ENERGY_ADAPTER_CONTROL_DSN') or os.environ['ENERGY_AGG_TARGET_DSN'])
    controller = Controller(store, connections())
    # Installation is intentionally explicit, not performed on startup.
    version = store.query('SELECT schema_version FROM settings WHERE id=1', one=True)
    if not version or version['schema_version'] != 2:
        raise ValueError('Неподдерживаемая версия служебной схемы')
    stop = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass  # Never log URLs, request bodies or connection credentials.

        def handle_request(self):
            if not hmac.compare_digest(self.headers.get('X-Internal-Token', ''), token):
                self.send_response(403)
                self.end_headers()
                return
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 <= size <= 131072:
                    raise ValueError('Слишком большой запрос')
                body = json.loads(self.rfile.read(size)) if size else {}
                if not isinstance(body, dict):
                    raise ValueError('Ожидается JSON-объект')
                result = controller.dispatch(self.command, self.path, body)
                payload, status = clean_json(result), 200
            except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
                payload, status = {'detail': str(exc) if isinstance(exc, ValueError) else 'Некорректные параметры запроса'}, 400
            except psycopg.Error:
                payload, status = {'detail': 'База недоступна или служебная схема не установлена'}, 503
            except Exception:
                payload, status = {'detail': 'Внутренняя ошибка адаптера'}, 500
            data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = handle_request
        do_POST = handle_request

    server = ThreadingHTTPServer((os.environ.get('ENERGY_ADAPTER_HOST', '0.0.0.0'),
                                 int(os.environ.get('ENERGY_ADAPTER_PORT', '8002'))), Handler)
    server.timeout = 1
    server.daemon_threads = True
    thread = threading.Thread(target=worker, args=(controller, stop), daemon=True)
    thread.start()
    from .completeness import REPORTS as calendar_reports
    calendar_reports.start_maintenance(controller, stop)
    def shutdown(*_args):
        stop.set()
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        while not stop.is_set():
            server.handle_request()
    finally:
        server.server_close()
        from .completeness import REPORTS as calendar_reports
        calendar_reports.shutdown()
        thread.join()  # Let the current day commit or roll back before exit.
