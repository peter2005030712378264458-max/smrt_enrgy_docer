"""Exercise Django's authenticated API, the real FastAPI service, and isolated PostgreSQL."""
import os
import subprocess
import sys
from time import monotonic, sleep
from uuid import uuid4

import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo


API = '/api/consumption/analytics'
SERVICE_URL = 'http://127.0.0.1:18301'
TEST_PASSWORD = 'Analytics-test-only-password'


def seed_aggregates(dsn):
    with psycopg.connect(dsn) as conn:
        conn.execute('''
            CREATE SCHEMA student_schema;
            CREATE TABLE student_schema.electricity_sensor_readings_hourly (
                bucket_start timestamptz NOT NULL, sensor_name text NOT NULL, points_count bigint NOT NULL,
                active_power_w_avg numeric, active_power_w_avg_count bigint,
                energy_kwh numeric, available_energy_kwh numeric, PRIMARY KEY(bucket_start, sensor_name)
            );
            CREATE TABLE public.device_type(id integer PRIMARY KEY, type text);
            CREATE TABLE public.device_list(id integer PRIMARY KEY, device_typeid integer);
            CREATE TABLE public.sensor_directory(id integer PRIMARY KEY, sensor_name text, device_listid integer);
            INSERT INTO public.device_type VALUES (1, 'Электросчётчик'), (2, 'Климатический датчик');
            INSERT INTO public.device_list VALUES (1, 1), (2, 2);
            INSERT INTO public.sensor_directory
                SELECT meter, 'Meter ' || meter, 1 FROM generate_series(1, 21) meter;
            INSERT INTO public.sensor_directory VALUES (22, 'Climate 1', 2);
            WITH input AS (
                SELECT ts, meter, EXTRACT(EPOCH FROM (ts - TIMESTAMPTZ '2026-10-01 00:00+03'))/3600 AS hour
                FROM generate_series(TIMESTAMPTZ '2026-10-01 00:00+03', TIMESTAMPTZ '2026-10-31 23:00+03',
                                     INTERVAL '1 hour') ts
                CROSS JOIN generate_series(1, 20) meter
            ), energies AS (
                SELECT ts, meter, CASE WHEN meter = 3 THEN 743 - hour ELSE hour * meter END AS energy FROM input
            )
            INSERT INTO student_schema.electricity_sensor_readings_hourly
                SELECT ts, 'Meter ' || meter, 2, energy*1000, 2, energy, energy FROM energies;

            -- These two values must stay outside October in Moscow, even though the second is in October UTC.
            INSERT INTO student_schema.electricity_sensor_readings_hourly VALUES
                ('2026-09-30 23:00+03', 'Meter 1', 2, 99000, 2, 99, 99),
                ('2026-11-01 00:00+03', 'Meter 1', 2, 99000, 2, 99, 99);
            UPDATE student_schema.electricity_sensor_readings_hourly
                SET energy_kwh=NULL, available_energy_kwh=999 WHERE sensor_name='Meter 20' AND bucket_start='2026-10-01 00:00+03';
            UPDATE student_schema.electricity_sensor_readings_hourly
                SET active_power_w_avg_count=NULL WHERE sensor_name='Meter 20' AND bucket_start='2026-10-01 01:00+03';
            UPDATE student_schema.electricity_sensor_readings_hourly
                SET points_count=0, active_power_w_avg_count=0 WHERE sensor_name='Meter 20' AND bucket_start='2026-10-01 02:00+03';
            UPDATE student_schema.electricity_sensor_readings_hourly
                SET active_power_w_avg_count=1 WHERE sensor_name='Meter 20' AND bucket_start='2026-10-01 03:00+03';
            UPDATE student_schema.electricity_sensor_readings_hourly
                SET energy_kwh='NaN' WHERE sensor_name='Meter 20' AND bucket_start='2026-10-01 04:00+03';
            DELETE FROM student_schema.electricity_sensor_readings_hourly
                WHERE sensor_name='Meter 20' AND bucket_start='2026-10-01 05:00+03';

            -- One meter has complete energy in September, but the pair only shares available energy.
            INSERT INTO student_schema.electricity_sensor_readings_hourly
                SELECT TIMESTAMPTZ '2026-09-01 00:00+03' + h * INTERVAL '1 hour', 'Meter ' || meter,
                       2, h * meter * 1000, 2, CASE WHEN meter = 1 THEN h END, h * meter
                FROM generate_series(0, 3) h CROSS JOIN generate_series(1, 2) meter;

            -- In August only mean power is verified. Include a real zero and ignore one legacy row.
            INSERT INTO student_schema.electricity_sensor_readings_hourly
                SELECT TIMESTAMPTZ '2026-08-01 00:00+03' + h * INTERVAL '1 hour', 'Meter ' || meter,
                       2, h * meter * 1000, CASE WHEN h < 4 THEN 1 END, NULL, NULL
                FROM generate_series(0, 4) h CROSS JOIN generate_series(1, 2) meter;
        ''')


def wait_for_analytics(process):
    start = monotonic()
    while monotonic() - start < 8 and process.poll() is None:
        try:
            if httpx.get(f'{SERVICE_URL}/health', timeout=1).status_code == 200:
                return
        except httpx.RequestError:
            pass
        sleep(0.05)
    raise RuntimeError('Test analytics service did not start')


def login(email):
    from rest_framework.test import APIClient

    client = APIClient()
    response = client.post('/api/auth/login/', {'email': email, 'password': TEST_PASSWORD}, format='json')
    assert response.status_code == 200, response.status_code
    client.credentials(HTTP_AUTHORIZATION=f'Bearer {response.json()["access"]}')
    return client


def check_matrix(client):
    catalog = client.get(f'{API}/correlation-meters/')
    assert catalog.status_code == 200, catalog.status_code
    assert {int(item['id']) for item in catalog.json()['meters']} == set(range(1, 22))
    selection = {'month': '2026-10', 'meter_ids': [str(i) for i in range(1, 21)]}
    for method in ('pearson', 'spearman'):
        started = monotonic()
        response = client.post(f'{API}/correlation-matrix/', {**selection, 'method': method, 'metric': 'auto'}, format='json')
        elapsed = monotonic() - started
        assert response.status_code == 200, response.content
        matrix = response.json()
        cells = matrix['cells']
        assert matrix['metric'] == 'energy_kwh' and matrix['unit'] == 'kWh'
        assert matrix['start_at'] == '2026-10-01T00:00:00+03:00' and matrix['end_at'] == '2026-11-01T00:00:00+03:00'
        assert [item['id'] for item in matrix['meters']] == selection['meter_ids']
        assert len(cells) == 20 and all(len(row) == 20 for row in cells)
        assert cells[0][0]['observations'] == 744 and cells[0][0]['coefficient'] == 1
        assert cells[0][1]['coefficient'] > 0.99999 and cells[0][2]['coefficient'] < -0.99999
        assert cells[19][0]['observations'] == 738 and cells[19][0] == cells[0][19]
        print(f'Correlation {method}, 20 × 20, 31 days: {elapsed:.3f} s; 744 known hours, 738 for incomplete pair')

    missing = client.post(f'{API}/correlation-matrix/', {
        'month': '2026-10', 'method': 'pearson', 'meter_ids': ['1', '21'],
    }, format='json')
    assert missing.status_code == 200
    assert missing.json()['cells'][0][1] == {'coefficient': None, 'observations': 0, 'reason': 'insufficient_overlap'}
    wrong_type = client.post(f'{API}/correlation-matrix/', {
        'month': '2026-10', 'method': 'pearson', 'meter_ids': ['1', '22'],
    }, format='json')
    assert wrong_type.status_code == 400

    pair = {'method': 'pearson', 'meter_ids': ['1', '2']}
    strict = client.post(f'{API}/correlation-matrix/', {**pair, 'month': '2026-09', 'metric': 'energy_kwh'}, format='json')
    assert strict.status_code == 200, strict.content
    assert strict.json()['cells'][0][1]['reason'] == 'insufficient_overlap'
    for month, metric, unit in [('2026-09', 'available_energy_kwh', 'kWh'), ('2026-08', 'active_power_w_avg', 'kW')]:
        response = client.post(f'{API}/correlation-matrix/', {**pair, 'month': month, 'metric': 'auto'}, format='json')
        assert response.status_code == 200, response.content
        matrix = response.json()
        assert matrix['requested_metric'] == 'auto' and matrix['metric'] == metric and matrix['unit'] == unit
        assert matrix['cells'][0][1]['observations'] == 4 and matrix['cells'][0][1]['coefficient'] > 0.99999
        print(f'Correlation {month}: selected {metric}, 4 shared hours including measured zero')


def check_saved_results(dsn, owner_email, other_email):
    client = login(owner_email)
    check_matrix(client)
    comparison = {
        'period1_from': '2026-10-01', 'period1_to': '2026-10-01',
        'period2_from': '2026-10-02', 'period2_to': '2026-10-02', 'data_name': 'Meter 1',
    }
    legacy = client.get(f'{API}/period-comparison/', comparison)
    assert legacy.status_code == 200, legacy.content
    result = client.get(f'{API}/period-comparison/', {**comparison, 'include_snapshot': '1'})
    assert result.status_code == 200, result.content
    statistics = result.json()
    candidate = statistics.pop('save_candidate')
    assert statistics == legacy.json()
    assert statistics['reject_null'] is True and statistics['z_statistic'] < 0
    assert [p['observations'] for p in statistics['periods']] == [24, 24]
    assert [p['total_energy_kwh'] for p in statistics['periods']] == [276, 852]

    saved = client.post(f'{API}/saved-results/', {'name': 'Октябрьский тест', 'snapshot': candidate['snapshot']}, format='json')
    assert saved.status_code == 201, saved.content
    entry = saved.json()
    detail = f'{API}/saved-results/{entry["id"]}/'

    # Change the aggregates after saving so reopening can detect a recalculation.
    with psycopg.connect(dsn) as connection:
        connection.execute("""
            DELETE FROM student_schema.electricity_sensor_readings_hourly
            WHERE sensor_name = 'Meter 1' AND bucket_start = TIMESTAMPTZ '2026-10-01 05:00+03';
            DELETE FROM student_schema.electricity_sensor_readings_hourly
            WHERE sensor_name = 'Meter 2'
              AND bucket_start >= TIMESTAMPTZ '2026-10-01 01:00+03'
              AND bucket_start < TIMESTAMPTZ '2026-10-02 00:00+03'
        """)
    fresh = client.get(f'{API}/period-comparison/', comparison)
    assert fresh.status_code == 200, fresh.content
    fresh_periods = fresh.json()['periods']
    assert [period['observations'] for period in fresh_periods] == [23, 24], fresh_periods
    assert [period['total_energy_kwh'] for period in fresh_periods] == [None, 852], fresh_periods
    insufficient = client.get(f'{API}/period-comparison/', {**comparison, 'data_name': 'Meter 1,Meter 2'})
    assert insufficient.status_code == 400, insufficient.content
    assert 'минимум 2 часовых наблюдения' in insufficient.json()['detail'], insufficient.content

    assert login(other_email).get(detail).status_code == 404
    assert client.post('/api/auth/logout/').status_code in (200, 204)
    reopened = login(owner_email).get(detail)
    assert reopened.status_code == 200 and reopened.json() == entry
    assert entry['result'] == statistics and entry['parameters'] == candidate['parameters']
    print('Z-test: insufficient complete hours rejected, saved statistics preserved after aggregate changes')


def run(dsn, database):
    seed_aggregates(dsn)
    token = uuid4().hex
    os.environ.update({
        'DJANGO_SETTINGS_MODULE': 'config.settings', 'DJANGO_DEBUG': '1', 'DJANGO_ALLOWED_HOSTS': 'testserver',
        'DJANGO_SECRET_KEY': uuid4().hex, 'DJANGO_POSTGRES_OPTIONS': '-c search_path=student_schema,public',
        'POSTGRES_HOST': 'db', 'POSTGRES_PORT': '5432', 'POSTGRES_USER': 'postgres',
        'POSTGRES_PASSWORD': 'adapter-test-only', 'DJANGO_POSTGRES_DB': database,
        'SOURCE_POSTGRES_DB': database, 'ENERGY_AGG_POSTGRES_DB': database,
        'ENERGY_USE_STORED_ENERGY': '1', 'ANALYTICS_SERVICE_URL': SERVICE_URL,
        'ANALYTICS_SERVICE_TOKEN': token, 'ANALYTICS_INTERNAL_TOKEN': token, 'ANALYTICS_POSTGRES_DB': database,
        'ANALYTICS_POSTGRES_HOST': 'db', 'ANALYTICS_POSTGRES_PORT': '5432',
        'ANALYTICS_POSTGRES_USER': 'postgres', 'ANALYTICS_POSTGRES_PASSWORD': 'adapter-test-only',
    })
    sys.path.insert(0, '/app/backend')
    import django
    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    from django.db import connections

    django.setup()
    owner_email = 'analytics-owner@example.invalid'
    other_email = 'analytics-other@example.invalid'
    try:
        call_command('migrate', 'users', verbosity=0)
        call_command('migrate', 'token_blacklist', verbosity=0)
        users = get_user_model().objects
        owner = users.create_user(owner_email, TEST_PASSWORD)
        users.create_user(other_email, TEST_PASSWORD)
        call_command('migrate', 'consumption', verbosity=0)
        assert users.get(email=owner_email).pk == owner.pk

        server = subprocess.Popen([
            sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '18301',
            '--no-access-log', '--log-level', 'warning',
        ], cwd='/app/analytics')
        try:
            wait_for_analytics(server)
            check_saved_results(dsn, owner_email, other_email)
        finally:
            server.terminate()
            server.wait(timeout=8)
    finally:
        connections.close_all()


if __name__ == '__main__':
    admin_dsn = os.environ['ADAPTER_TEST_ADMIN_DSN']
    config = conninfo_to_dict(admin_dsn)
    if config.get('host') != 'db' or config.get('dbname') != 'postgres':
        raise RuntimeError('Use the isolated adapter test PostgreSQL container')
    database = f'test_analytics_{uuid4().hex[:12]}'
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(database)))
        try:
            run(make_conninfo(admin_dsn, dbname=database), database)
        finally:
            admin.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(database)))
