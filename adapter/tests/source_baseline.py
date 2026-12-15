"""Regression oracle for the isolated Compose suite, before introducing new providers."""
import os
from unittest.mock import patch

import psycopg

from .test_energy_consumers import configure_django
from .test_source_schema import SourceSchemaTests

FIELDS = ('ts', 'sensor_name', 'p1', 'p2', 'p3')
ROWS = [
    ('2026-10-14 23:30+03', 'Meter A', 100, 200, 700),
    ('2026-10-15 00:30+03', 'Meter A', 100, 200, 700),
    ('2026-10-15 00:30+03', 'Meter A', 100, 200, 700),
    ('2026-10-15 01:30+03', 'Meter A', 0, 0, 0),
    ('2026-10-15 03:00+03', 'Meter A', 100, 200, None),
]
ROOMS = ('101', '102')


def verify(fixture):
    from apps.consumption import dashboard_queries as queries
    from apps.consumption.dashboard_views import DashboardRoomLoadsView
    from rest_framework.test import APIRequestFactory, force_authenticate
    from types import SimpleNamespace

    with psycopg.connect(fixture.target_dsn) as conn:
        hourly = conn.execute("""SELECT points_count, active_power_w_avg_count,
            active_power_w_avg, energy_kwh, available_energy_kwh
            FROM student_schema.electricity_sensor_readings_hourly ORDER BY bucket_start""").fetchall()
    empty = (0, 0, None, None, None)
    assert hourly == [(1, 1, 1000, 1, 1), (1, 1, 0, 0.5, 0.5), empty,
                      (1, 0, None, None, None)] + [empty] * 20, hourly
    daily = fixture.daily()
    assert tuple(daily[k] for k in ('points_count', 'active_power_w_avg_count', 'active_power_w_avg',
                                    'energy_kwh', 'available_energy_kwh')) == (3, 2, 500, None, 1.5), daily
    request = APIRequestFactory().get('/', {'from': '2026-10-15T00:00:00+03:00',
        'to': '2026-10-15T23:59:59+03:00', 'energy_mode': 'auto'})
    force_authenticate(request, user=SimpleNamespace(is_authenticated=True))
    # Isolate the room allocation contract from the customer's metadata schema.
    metadata = "WITH breakers(data_name,room) AS (VALUES ('Meter A','101'),('Meter A','102'))"
    with patch.object(queries, '_matching_data_names', return_value=None), \
            patch.object(queries, '_with_metadata', return_value=metadata):
        response = DashboardRoomLoadsView.as_view()(request)
    assert response.status_code == 200, response.data
    rooms = sorted((r['room'], r['energy_kwh'], r['available_energy_kwh']) for r in response.data)
    assert rooms == [(room, None, 0.75) for room in ROOMS], rooms
    print('24 hours, daily row and room API verified', rooms)


def main():
    if not os.environ.get('ADAPTER_TEST_ADMIN_DSN'):
        raise SystemExit('Isolated Compose test database required')
    configure_django()
    SourceSchemaTests.setUpClass()
    fixture = SourceSchemaTests()
    fixture.setUp()
    fixture.reset_source(FIELDS)
    with psycopg.connect(fixture.source_dsn) as conn:
        conn.execute('TRUNCATE public.review_readings')
        with conn.cursor() as cursor:
            cursor.executemany('INSERT INTO public.review_readings VALUES (%s,%s,%s,%s,%s)', ROWS)
        conn.execute("""
            CREATE SCHEMA IF NOT EXISTS site;
            CREATE OR REPLACE VIEW site.samples AS
                SELECT ts AS observed, sensor_name AS code, p1 AS a, p2 AS b, p3 AS c
                FROM public.review_readings;
            CREATE OR REPLACE VIEW site.links(code, room) AS
                VALUES ('Meter A','101'), ('Meter A','102');
            CREATE OR REPLACE VIEW site.devices(code, kind) AS VALUES ('Meter A','electricity');
            CREATE OR REPLACE VIEW site.rooms(room) AS VALUES ('101'), ('102')
        """)
        assert conn.execute('SELECT count(*) FROM site.samples').fetchone()[0] == len(ROWS)
        assert conn.execute('SELECT room FROM site.links ORDER BY room').fetchall() == [(r,) for r in ROOMS]
    fixture.run_refresh(True)
    verify(fixture)


if __name__ == '__main__':
    main()
