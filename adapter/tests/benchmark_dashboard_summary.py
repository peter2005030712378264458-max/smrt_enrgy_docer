"""Compare summary queries on the disposable test PostgreSQL.

Read dashboard_queries.py from the trusted baseline Git revision on stdin.
"""
import ast
import json
import os
import platform
import sys
from statistics import median
from types import SimpleNamespace

import psycopg

from adapter.tests.test_adapter import IntegrationTests
from adapter.tests.test_energy_consumers import configure_django


def load_baseline_summary(module, source):
    function = next(node for node in ast.parse(source).body
                    if isinstance(node, ast.FunctionDef) and node.name == 'get_summary')
    namespace = vars(module).copy()
    exec(compile(ast.Module(body=[function], type_ignores=[]), '<baseline dashboard_queries>', 'exec'), namespace)
    return namespace['get_summary']


def capture_summary(connection, get_summary, request, renderer):
    statements = []

    def record(execute, sql, params, many, context):
        statements.append((sql, params))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(record):
        payload = renderer.render(get_summary(request))
    assert len(statements) == 1, len(statements)
    return payload, statements[0]


def scan_nodes(node):
    scans = []
    if node.get('Relation Name') or node.get('CTE Name'):
        scans.append({
            'type': node['Node Type'],
            'relation': node.get('Relation Name') or node.get('CTE Name'),
            'rows_per_loop': node['Actual Rows'],
            'loops': node['Actual Loops'],
        })
    for child in node.get('Plans', []):
        scans.extend(scan_nodes(child))
    return scans


def benchmark_queries(connection, statements):
    samples = {name: [] for name, _ in statements}
    for run in range(4):
        order = statements if run % 2 == 0 else reversed(statements)
        for name, (sql, params) in order:
            plan = connection.execute('EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) ' + sql, params).fetchone()[0][0]
            if run:
                samples[name].append(plan)

    result = {}
    for name, plans in samples.items():
        timings = [plan['Execution Time'] for plan in plans]
        root = plans[-1]['Plan']
        result[name] = {
            'execution_ms_median': median(timings),
            'execution_ms_range': [min(timings), max(timings)],
            'planning_ms_median': median(plan['Planning Time'] for plan in plans),
            'buffers': {key: root[key] for key in root if key.endswith(' Blocks') and root[key]},
            'scans': scan_nodes(root),
        }
    return result


def main():
    if not os.environ.get('ADAPTER_TEST_ADMIN_DSN'):
        raise SystemExit('Requires isolated ADAPTER_TEST_ADMIN_DSN')
    source = sys.stdin.read()
    if not source.strip():
        raise SystemExit('Pipe the baseline dashboard_queries.py from Git to stdin')

    IntegrationTests.setUpClass()
    fixture = IntegrationTests()
    fixture.setUp()
    configure_django()
    from django.db import connections
    from django.test import override_settings
    from rest_framework.renderers import JSONRenderer
    from apps.consumption import dashboard_queries as q

    baseline_summary = load_baseline_summary(q, source)
    alias = connections[q._analytics_db_alias()]
    renderer = JSONRenderer()
    with psycopg.connect(fixture.target_dsn, autocommit=True) as connection:
        connection.execute("""
            INSERT INTO student_schema.electricity_sensor_readings_hourly
                (bucket_start, sensor_name, points_count, active_power_w_avg, active_power_w_avg_count,
                 energy_kwh, available_energy_kwh, voltage_avg_v, voltage_avg_v_count,
                 frequency_hz_avg, frequency_hz_avg_count)
            SELECT ts, 'Meter ' || meter, 1, 1000 + meter, 1,
                1 + meter / 1000.0, 1 + meter / 1000.0, 230, 1, 50, 1
            FROM generate_series(TIMESTAMPTZ '2026-10-01 00:00+03',
                                 TIMESTAMPTZ '2026-10-30 23:00+03', INTERVAL '1 hour') AS hours(ts)
            CROSS JOIN generate_series(1, 181) AS meters(meter)
        """)
        connection.execute('VACUUM ANALYZE student_schema.electricity_sensor_readings_hourly')
        connection.execute('SET default_transaction_read_only = on')
        print(json.dumps({'python': platform.python_version(), 'postgresql': connection.info.server_version,
                          'meters': 181, 'fixture_rows': 130320, 'route': 'test container to db',
                          'warmups_per_query': 1, 'measured_runs_per_query': 3}))
        for days in (1, 30):
            request = SimpleNamespace(query_params={
                'from': '2026-10-01T00:00:00+03:00', 'to': f'2026-10-{days:02d}T23:59:59+03:00',
            })
            for stored in (False, True):
                with override_settings(ENERGY_USE_STORED_ENERGY=stored):
                    before, baseline_sql = capture_summary(alias, baseline_summary, request, renderer)
                    after, current_sql = capture_summary(alias, q.get_summary, request, renderer)
                assert before == after, (days, stored, before, after)
                assert json.loads(after)['points'] == 24 * days * 181, after
                report = benchmark_queries(connection, [('baseline', baseline_sql), ('current', current_sql)])
                print(json.dumps({'days': days, 'stored_energy': stored, 'identical_json': True, **report}))


if __name__ == '__main__':
    main()
