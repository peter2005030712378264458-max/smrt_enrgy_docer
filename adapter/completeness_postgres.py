"""Private calendar cache in the existing application PostgreSQL database."""
from contextlib import contextmanager
from datetime import datetime

import psycopg

from .availability import ZONE
from .completeness_cache import (
    DailyCache, MAX_DAILY_BYTES, MAX_DAYS, MAX_SNAPSHOT_BYTES, decode_daily, encode_payload,
)


DDL = '''
CREATE SCHEMA IF NOT EXISTS adapter_calendar_cache;
CREATE TABLE IF NOT EXISTS adapter_calendar_cache.daily (
    context text NOT NULL, day date NOT NULL, checked timestamptz NOT NULL,
    payload jsonb NOT NULL, size integer NOT NULL CHECK (size >= 0),
    PRIMARY KEY (context, day)
);
CREATE TABLE IF NOT EXISTS adapter_calendar_cache.snapshots (
    profile text NOT NULL, year integer NOT NULL, payload jsonb NOT NULL,
    saved timestamptz NOT NULL, PRIMARY KEY (profile, year)
);
'''


class PostgresDailyCache:
    fresh = staticmethod(DailyCache.fresh)

    def __init__(self, dsn, max_entries=MAX_DAYS, max_bytes=MAX_DAILY_BYTES):
        self.dsn = dsn
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.protected = set()

    @contextmanager
    def connect(self, read_only=False):
        with psycopg.connect(self.dsn, connect_timeout=8) as conn:
            if read_only:
                conn.execute('SET TRANSACTION READ ONLY')
            conn.execute("SET LOCAL statement_timeout = '15s'")
            yield conn

    def install(self):
        with self.connect() as conn:
            conn.execute(DDL)
            conn.execute('SELECT context,day,checked,payload,size FROM adapter_calendar_cache.daily LIMIT 0')
            conn.execute('SELECT profile,year,payload,saved FROM adapter_calendar_cache.snapshots LIMIT 0')

    def protect(self, context, days):
        self.protected = {(context, day) for day in days}

    def get_days(self, context, days):
        if not days:
            return {}
        with self.connect(read_only=True) as conn:
            rows = conn.execute('''SELECT day,payload,checked FROM adapter_calendar_cache.daily
                                   WHERE context=%s AND day=ANY(%s)''', (context, list(days))).fetchall()
        return {day: (decode_daily(payload), checked.astimezone(ZONE)) for day, payload, checked in rows}

    def snapshot(self, profile, year):
        with self.connect(read_only=True) as conn:
            row = conn.execute('SELECT payload FROM adapter_calendar_cache.snapshots WHERE profile=%s AND year=%s',
                               (profile, year)).fetchone()
        return row[0] if row else None

    def save_snapshot(self, profile, year, report):
        payload = encode_payload(report)
        if len(payload.encode()) > MAX_SNAPSHOT_BYTES:
            raise ValueError('Сводка превышает лимит кэша')
        with self.connect() as conn:
            conn.execute('LOCK TABLE adapter_calendar_cache.snapshots IN SHARE ROW EXCLUSIVE MODE')
            conn.execute('''INSERT INTO adapter_calendar_cache.snapshots(profile,year,payload,saved)
                    VALUES (%s,%s,%s::jsonb,%s) ON CONFLICT (profile,year) DO UPDATE
                    SET payload=EXCLUDED.payload,saved=EXCLUDED.saved''', (profile, year, payload, datetime.now(ZONE)))
            conn.execute('''DELETE FROM adapter_calendar_cache.snapshots WHERE (profile,year) IN
                    (SELECT profile,year FROM adapter_calendar_cache.snapshots ORDER BY saved DESC,profile,year OFFSET 2)''')

    def put(self, context, day, rows, checked_at):
        payload = encode_payload(rows)
        size = len(payload.encode())
        if size > self.max_bytes:
            raise ValueError('Суточная статистика превышает лимит кэша')
        with self.connect() as conn:
            conn.execute('LOCK TABLE adapter_calendar_cache.daily IN SHARE ROW EXCLUSIVE MODE')
            conn.execute('''INSERT INTO adapter_calendar_cache.daily(context,day,checked,payload,size)
                    VALUES (%s,%s,%s,%s::jsonb,%s) ON CONFLICT (context,day) DO UPDATE
                    SET checked=EXCLUDED.checked,payload=EXCLUDED.payload,size=EXCLUDED.size
                    WHERE EXCLUDED.checked >= daily.checked''', (context, day, checked_at, payload, size))
            count, used = conn.execute('SELECT COUNT(*),COALESCE(SUM(size),0) FROM adapter_calendar_cache.daily').fetchone()
            if count <= self.max_entries and used <= self.max_bytes:
                return
            old_rows = conn.execute('SELECT context,day,size FROM adapter_calendar_cache.daily ORDER BY checked,context,day')
            remove = []
            for old_context, old_day, old_size in old_rows:
                key = (old_context, old_day)
                if key in self.protected or key == (context, day):
                    continue
                remove.append(key)
                count -= 1
                used -= old_size
                if count <= self.max_entries and used <= self.max_bytes:
                    break
            if count > self.max_entries or used > self.max_bytes:
                raise ValueError('Достигнут лимит статистики текущего контекста')
            conn.cursor().executemany('DELETE FROM adapter_calendar_cache.daily WHERE context=%s AND day=%s', remove)
