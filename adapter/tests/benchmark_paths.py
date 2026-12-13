"""P1-06. Run only on a fresh isolated adapter test Compose project."""
from contextlib import nullcontext
from datetime import date
from statistics import median
import sys
from time import perf_counter
from unittest.mock import patch

import psycopg
from psycopg.rows import dict_row

from adapter.tests import benchmark_available
from adapter.tests.test_adapter import IntegrationTests
from adapter.tests.test_energy_consumers import configure_django


def measure(label, operation, repeats=30):
    times = []
    for _ in range(repeats):
        start = perf_counter()
        operation()
        times.append(1000 * (perf_counter() - start))
    print(label, 'ms median/min/max', median(times), min(times), max(times))


def main():
    configure_django()
    from apps.consumption import dashboard_queries as dashboard
    sys.path.insert(0, '/app/analytics')

    IntegrationTests.setUpClass()
    f = IntegrationTests()
    f.setUp()
    f.run_refresh(True)
    execute = psycopg.Connection.execute
    connect = psycopg.connect
    plans = set()
    stage = 'filters'
    samples = {}

    def traced(conn, query, params=None, **kw):
        statement = query if isinstance(query, str) else query.as_string(conn)
        label = stage
        if stage == 'writer':
            if 'percentile_cont' in statement:
                label = 'quality'
            elif 'WITH' in statement and 'active_power_w_avg' in statement and 'customer' in statement:
                label = 'hourly'
            else:
                return execute(conn, query, params, **kw)
        if statement not in plans and statement.lstrip().upper().startswith(('SELECT', 'WITH')):
            plans.add(statement)
            plan = execute(conn, 'EXPLAIN (ANALYZE, BUFFERS) ' + statement, params).fetchall()
            print(label, *[next(iter(r.values())) for r in plan], sep=chr(10))
        start = perf_counter()
        result = execute(conn, query, params, **kw)
        samples.setdefault(label, []).append(round(1000 * (perf_counter()-start), 3))
        return result

    if '--period-plans' in sys.argv:
        return period_plans()
    with connect(f.source_dsn, row_factory=dict_row) as source, connect(f.target_dsn, row_factory=dict_row) as target:
        measure('SELECT 1', lambda: target.execute('SELECT 1').fetchone())
        source.execute("""
            CREATE SCHEMA structure;
            CREATE TABLE structure.building(id int, building_name text);
            CREATE TABLE structure.room(id int, room_number text, floor_number text, room_description text,
                                        buildingid int, org_structureid int);
            CREATE TABLE structure.feeder(id int, feeder_name text, feeder_description text);
            CREATE TABLE structure.org_structure(id int, struc_name text);
            CREATE TABLE structure.room_feeder(feederid int, roomid int);
            ALTER TABLE sensor_directory ADD id int, ADD roomid int;
            TRUNCATE sensor_directory;
            INSERT INTO sensor_directory SELECT 'M'||n,n,n FROM generate_series(1,181)n;
            INSERT INTO structure.room SELECT n,n::text,'1','room',1,1 FROM generate_series(1,181)n;
            INSERT INTO structure.feeder SELECT n,'M'||n,'feed' FROM generate_series(1,181)n;
            INSERT INTO structure.room_feeder SELECT n,n FROM generate_series(1,181)n;
            INSERT INTO structure.org_structure VALUES(1,'office');
            INSERT INTO structure.building VALUES(1,'main')
        """)
        def connection(alias):
            return nullcontext(source if alias == dashboard._metadata_db_alias() else target)
        with patch.object(dashboard, 'dashboard_connection', connection), patch.object(psycopg.Connection, 'execute', traced):
            assert len(dashboard.get_filters()['devices']) == 181
            measure('seven filters', dashboard.get_filters)
        print('filter medians', [median(samples['filters'][i::7]) for i in range(7)])
        source.rollback()

    settings = analytics_settings()
    stage = 'period'
    def periods():
        read_periods(settings)

    def idle():
        f.store.query('SELECT * FROM settings WHERE id=1', one=True)
        f.store.claim()

    def busy():
        idle()
        f.run_refresh(False)

    for name, operation in [('idle', idle), ('claim and dry-run', busy), ('two periods', periods)]:
        durations = []
        def opened(*args, **kwargs):
            start = perf_counter()
            conn = connect(*args, **kwargs)
            durations.append((perf_counter()-start)*1000)
            return conn
        with patch.object(psycopg, 'connect', opened):
            measure(name, operation)
        print(name, 'connections per run', len(durations)/30, 'median ms', median(durations))
    with patch.object(psycopg.Connection, 'execute', traced):
        period_plans()
        stage = 'writer'
        benchmark_available.main()
        samples.clear()
        for _ in range(3):
            benchmark_available.main()
    print('writer ms', samples)


def analytics_settings():
    from app.core.config import Settings
    return Settings(ANALYTICS_POSTGRES_HOST='db', ANALYTICS_POSTGRES_PORT=5432,
                        ANALYTICS_POSTGRES_DB='test_adapter_target', ANALYTICS_POSTGRES_USER='postgres',
                        ANALYTICS_POSTGRES_PASSWORD='adapter-test-only', ENERGY_USE_STORED_ENERGY=True)


def read_periods(settings):
    from app.schemas.period_comparison import PeriodInput
    from app.services.period_comparison import fetch_period_stats
    for i in (1, 2):
        day = date(2026, 10, 14+i)
        fetch_period_stats(PeriodInput(date_from=day, date_to=day), f'period_{i}', ['Meter A'], settings)


def period_plans():
    execute = psycopg.Cursor.execute

    def explain(cursor, statement, params=None, **kw):
        if isinstance(statement, str) and 'meter_scope' in statement:
            execute(cursor, 'EXPLAIN (ANALYZE, BUFFERS) ' + statement, params)
            print(*[row['QUERY PLAN'] for row in cursor.fetchall()], sep=chr(10))
        return execute(cursor, statement, params, **kw)

    with patch.object(psycopg.Cursor, 'execute', explain):
        read_periods(analytics_settings())


if __name__ == '__main__':
    main()
