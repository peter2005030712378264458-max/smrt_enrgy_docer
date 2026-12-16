"""Compare old reader, exact source slices and the writer snapshot, disposable DB only."""
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
import os
from statistics import median
from time import perf_counter

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from adapter.mapping import column_types, source_cte
from adapter.notification_data import ZONE, format_hours, read_day
from adapter.queries import hourly_query
from adapter.runner import refresh
from adapter.tests.test_adapter import IntegrationTests


def main():
    if not os.getenv('ADAPTER_TEST_ADMIN_DSN'):
        raise SystemExit('Requires isolated ADAPTER_TEST_ADMIN_DSN')
    IntegrationTests.setUpClass()
    fixture = IntegrationTests()
    fixture.setUp()
    begin = datetime(2026, 10, 15, tzinfo=ZONE)
    end = begin + timedelta(days=1)
    now = end + timedelta(hours=4)
    profile = {**fixture.profile, 'sample_seconds': 5, 'source_table': 'public.notification_bench'}
    settings = replace(fixture.settings, profile=profile, source_table=profile['source_table'],
                       sample_seconds=Decimal(5))
    with psycopg.connect(settings.source_dsn) as c:
        c.execute('''CREATE TABLE IF NOT EXISTS notification_bench
            ("время" timestamptz, meter_id text, power_kw numeric, voltage numeric);
            TRUNCATE notification_bench;
            CREATE INDEX IF NOT EXISTS notification_meter_ts ON notification_bench(meter_id,"время")''')
        c.execute("""INSERT INTO notification_bench
            SELECT ts,'42',CASE WHEN extract(second FROM ts)=3 THEN NULL ELSE 1 END,230
            FROM generate_series(%s::timestamptz, %s::timestamptz, interval '5 seconds') ts""",
            (begin - timedelta(seconds=2), end))
        c.execute("""INSERT INTO notification_bench SELECT * FROM notification_bench
                     WHERE extract(second FROM "время")=13""")
        c.execute('ANALYZE notification_bench')
        print('rows', c.execute('SELECT count(*) FROM notification_bench').fetchone()[0])

    def original():
        with psycopg.connect(settings.source_dsn, autocommit=True, row_factory=dict_row) as c:
            c.execute('SET default_transaction_read_only=on')
            c.execute('SET jit=off')
            source = sql.SQL("SELECT * FROM ({}) r WHERE sensor_name=ANY(ARRAY['42'])").format(
                source_cte(profile, column_types(c, profile)))
            rows = c.execute(hourly_query(settings.source_table, source, sample_seconds=Decimal(5)),
                {'start':begin-timedelta(seconds=5), 'end':end, 'timezone':'Europe/Moscow'}).fetchall()
        return format_hours(rows, begin.date(), begin, end, profile['sensor_map'])

    def measure(label, function):
        elapsed = []
        for i in range(4):
            start = perf_counter()
            result = function()
            if i:
                elapsed.append(perf_counter()-start)
            assert result == expected, label
        print(label, round(median(elapsed)*1000, 2), 'ms')

    def read():
        return read_day(settings, ['Meter A'], begin.date(), now)

    expected = original()
    assert len(expected) == 24
    measure('original', original)
    measure('source', read)
    refresh(settings, start=begin.date(), end=end.date(), now=now,
            allowed_sensors={'Meter A'}, apply=True)
    measure('stored', read)


if __name__ == '__main__':
    main()
