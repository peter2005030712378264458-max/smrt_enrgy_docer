"""Disposable private daily statistics; never stores raw readings or credentials."""
from datetime import datetime, timedelta
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3

from .availability import ZONE


class DailyCache:
    def __init__(self, path=None, max_entries=1200, max_bytes=64 * 1024 * 1024):
        self.path = Path(path or os.environ.get('ENERGY_COMPLETENESS_CACHE_FILE',
                                               'adapter/state/completeness-cache.sqlite3'))
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self.protected = set()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            version = conn.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1):
                raise ValueError('Неподдерживаемый формат кэша карты')
            conn.execute('''CREATE TABLE IF NOT EXISTS daily (
                context TEXT NOT NULL, day TEXT NOT NULL, checked TEXT NOT NULL,
                payload TEXT NOT NULL, size INTEGER NOT NULL, PRIMARY KEY(context,day))''')
            conn.execute('PRAGMA user_version=1')
            conn.execute('''CREATE TABLE IF NOT EXISTS snapshots (
                profile TEXT NOT NULL, year INTEGER NOT NULL, payload TEXT NOT NULL,
                saved TEXT NOT NULL, PRIMARY KEY(profile,year))''')
        if os.name != 'nt':
            self.path.chmod(0o600)

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, timeout=1)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def protect(self, context, days):
        self.protected = {(context, day.isoformat()) for day in days}

    @staticmethod
    def fresh(day, today, checked, now=None):
        age = ((now or datetime.now(ZONE)) - checked).total_seconds()
        return age >= 0 and (day < today - timedelta(days=3) or age < 600)

    def get(self, context, day, today, now=None, allow_stale=False):
        with self.connect() as conn:
            row = conn.execute('SELECT payload,checked FROM daily WHERE context=? AND day=?',
                               (context, day.isoformat())).fetchone()
        if row is None:
            return None
        checked = datetime.fromisoformat(row[1])
        if not allow_stale and not self.fresh(day, today, checked, now):
            return None
        rows = json.loads(row[0])
        for record in rows:
            if record.get('last_valid'):
                record['last_valid'] = datetime.fromisoformat(record['last_valid'])
        return rows, checked

    def snapshot(self, profile, year):
        with self.connect() as conn:
            row = conn.execute('SELECT payload FROM snapshots WHERE profile=? AND year=?', (profile,year)).fetchone()
        return json.loads(row[0]) if row else None

    def save_snapshot(self, profile, year, report):
        payload = json.dumps(report, ensure_ascii=False, separators=(',', ':'))
        if len(payload.encode()) > 256 * 1024:
            raise ValueError('Сводка превышает лимит кэша')
        with self.connect() as conn:
            conn.execute('INSERT OR REPLACE INTO snapshots VALUES(?,?,?,?)',
                         (profile,year,payload,datetime.now(ZONE).isoformat()))
            conn.execute('DELETE FROM snapshots WHERE rowid NOT IN (SELECT rowid FROM snapshots ORDER BY saved DESC LIMIT 2)')

    def put(self, context, day, rows, checked_at):
        payload = json.dumps(rows, default=lambda v: v.isoformat(), ensure_ascii=False, separators=(',', ':'))
        size = len(payload.encode())
        if size > self.max_bytes:
            raise ValueError('Суточная статистика превышает лимит кэша')
        with self.connect() as conn:
            conn.execute('INSERT OR REPLACE INTO daily VALUES(?,?,?,?,?)',
                         (context, day.isoformat(), checked_at.isoformat(), payload, size))
            while True:
                count, used = conn.execute('SELECT COUNT(*),COALESCE(SUM(size),0) FROM daily').fetchone()
                if count <= self.max_entries and used <= self.max_bytes:
                    break
                old = next((r for r in conn.execute('SELECT rowid,context,day FROM daily ORDER BY checked')
                            if (r[1], r[2]) not in self.protected
                            and (r[1], r[2]) != (context, day.isoformat())), None)
                if old is None:
                    raise ValueError('Достигнут лимит статистики текущего контекста')
                conn.execute('DELETE FROM daily WHERE rowid=?', (old[0],))
