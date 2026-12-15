from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

from ..mapping import inspect_source


class PostgreSQL:
    kind = 'postgresql'

    def __init__(self, dsn):
        self._dsn = dsn

    def probe(self):
        try:
            with psycopg.connect(self._dsn, autocommit=True) as conn:
                conn.execute('SELECT 1').fetchone()
                if conn.execute('SHOW transaction_read_only').fetchone()[0] != 'on':
                    raise ValueError('Подключение должно работать в режиме чтения')
        except psycopg.Error:
            raise ValueError('PostgreSQL недоступен. Проверьте адрес, порт, доступ из Docker, учётные данные и SSL') from None

    @contextmanager
    def reader(self, timeout=15):
        with psycopg.connect(self._dsn, autocommit=True, row_factory=dict_row, connect_timeout=8) as conn:
            conn.execute('SET default_transaction_read_only=on')
            conn.execute("SELECT set_config('statement_timeout', %s, false)", (str(timeout * 1000),))
            yield conn

    def objects(self):
        with self.reader(10) as conn:
            return conn.execute("""SELECT format('%I.%I',n.nspname,c.relname) AS name
                FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname NOT IN ('pg_catalog','information_schema')
                AND n.nspname NOT LIKE 'pg_toast%%' AND n.nspname NOT LIKE 'pg_temp_%%'
                AND c.relkind IN ('r','p','v','m','f') AND has_schema_privilege(n.oid,'USAGE')
                AND (has_table_privilege(c.oid,'SELECT') OR has_any_column_privilege(c.oid,'SELECT'))
                ORDER BY 1 LIMIT 500""").fetchall()

    def inspect(self, name):
        with self.reader() as conn:
            return inspect_source(conn, name)
