"""One private TEMP relation per reader. No source credentials in SQL or events."""
from contextlib import contextmanager
import os
from time import monotonic

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from . import provider
from .profile import MEASUREMENTS
from .records import identifier, number, projections, timestamp


class InvalidReading(ValueError):
    pass


def types_for(profile, kind='electricity'):
    return {key: {'ts': 'timestamptz', 'sensor_name': 'text'}.get(key, 'numeric')
            for key in profile['datasets'][kind]['fields']}


@contextmanager
def temporary(settings, kind='electricity'):
    fields = types_for(settings.profile, kind)
    definitions = [sql.SQL('{} {}').format(sql.Identifier(k), sql.SQL(t)) for k, t in fields.items()]
    dsn = os.getenv('ENERGY_ADAPTER_TEMP_DSN') or settings.target_dsn
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row, connect_timeout=8) as conn:
        conn.execute("SELECT set_config('statement_timeout',%s,false)", (str(settings.statement_timeout_seconds*1000),))
        conn.execute('SET jit=off')
        conn.execute(sql.SQL('CREATE TEMP TABLE source_readings ({})').format(sql.SQL(',').join(definitions)))
        yield conn


def load(conn, settings, start, end, kind='electricity', stop=None):
    spec = settings.profile['datasets'][kind]
    fields = list(spec['fields'])
    seen, missing = {}, set(fields) - {'ts', 'sensor_name'}
    limit = int(os.getenv('ENERGY_ADAPTER_TEMP_MAX_ROWS', '5000000'))
    deadline = monotonic() + settings.statement_timeout_seconds
    count = 0
    source = provider(settings.source_dsn)
    with projections(source) as read, conn.cursor() as cursor:
        cursor.execute('TRUNCATE pg_temp.source_readings')
        with cursor.copy('COPY pg_temp.source_readings FROM STDIN') as copy:
            for index, row in enumerate(read(spec)):
                if index % 256 == 0:
                    if monotonic() >= deadline:
                        raise TimeoutError('Истекло время чтения источника')
                    if stop and stop():
                        raise InterruptedError('Чтение отменено')
                instant = timestamp(row['ts'], spec['time'], settings.profile['source_timezone'])
                if not start <= instant < end:
                    continue
                count += 1
                if count > limit:
                    raise ValueError('Превышен лимит временных строк')
                try:
                    row['ts'] = instant
                    row['sensor_name'] = identifier(row['sensor_name'], seen)
                    for key in fields:
                        if key in MEASUREMENTS[kind]:
                            row[key] = number(row[key])
                            if row[key] is not None:
                                missing.discard(key)
                    copy.write_row(tuple(row[k] for k in fields))
                except ValueError as exc:
                    raise InvalidReading(str(exc)) from exc
    return sorted(missing)


@contextmanager
def reading(settings, start, end, kind='electricity'):
    if (settings.profile or {}).get('datasets'):
        with temporary(settings, kind) as conn:
            load(conn, settings, start, end, kind)
            yield conn
    else:
        with provider(settings.source_dsn).reader() as conn:
            yield conn
