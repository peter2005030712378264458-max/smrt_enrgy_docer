"""Actual consumer SQL against test aggregates, independent of SQL-string assertions."""
import argparse
import os
import sys
from datetime import date, datetime, timedelta
from statistics import mean, variance
from types import SimpleNamespace
from unittest.mock import patch

import psycopg


def check_exact_metric_weights(q, metadata, settings_class, period_class, fetch_stats):
    from datetime import datetime, timezone
    from decimal import Decimal
    from django.test import override_settings
    from adapter.model import Settings
    from adapter.runner import refresh
    from adapter.tests.test_source_schema import SourceSchemaTests
    fixture = SourceSchemaTests()
    fixture.setUp()
    fixture.reset_source(('ts', 'sensor_name', 'pt', 'u1', 'frequency', 'i1'))
    with psycopg.connect(fixture.source_dsn) as connection:
        connection.execute("UPDATE public.review_readings SET pt=NULL,frequency=NULL WHERE ts < '2026-10-15 12:00+03'")
        connection.execute("UPDATE public.review_readings SET u1=NULL WHERE ts < '2026-10-15 23:00+03'")
        connection.execute("""INSERT INTO public.review_readings
            SELECT ts,'Meter A',3000,310,60,2 FROM generate_series(
            timestamptz '2026-10-16 00:00+03',timestamptz '2026-10-16 23:00+03',interval '1 hour') ts""")
    fixture.profile['quality']['min_coverage'] = 0
    config = Settings(fixture.source_dsn, fixture.target_dsn, source_table='public.review_readings',
                      sample_seconds=Decimal(3600), profile=fixture.profile)
    refresh(config, start=date(2026, 10, 15), end=date(2026, 10, 17), apply=True,
            now=datetime(2026, 10, 18, tzinfo=timezone.utc), allowed_sensors={'Meter A'})
    request = SimpleNamespace(query_params={'from':'2026-10-15T00:00:00+03:00',
        'to':'2026-10-16T23:59:59+03:00','granularity':'week'})
    with override_settings(ENERGY_USE_STORED_ENERGY=True), \
            patch.object(q, '_matching_data_names', return_value=['Meter A']), \
            patch.object(q, '_with_metadata', return_value=metadata), \
            patch.object(q, '_device_labels', return_value={}):
        summary = q.get_summary(request)
        assert abs(float(summary['avg_voltage_v']) - 306.8) < 1e-9, summary
        assert abs(float(summary['avg_frequency_hz']) - (50*12+60*24)/36) < 1e-9
        assert summary['total_energy_kwh'] is None
        points = [point for point in q.get_timeseries(request)['points'] if point['value'] is not None]
        assert len(points) == 1 and abs(float(points[0]['value']) - 7/3) < 1e-9, points
        assert abs(float(q.get_top_devices(request)[0]['avg_power_kw']) - 7/3) < 1e-9
        rooms = q.get_room_loads(request)
        assert abs(float(rooms[0]['avg_power_kw']) - 7/3) < 1e-9
        assert abs(float(q._aggregate_room_load_rows(rooms, 'Other')['avg_power_kw']) - 7/3) < 1e-9
        request.query_params['metric'] = 'voltage_avg_v'
        assert abs(float(q.get_timeseries(request)['points'][0]['value']) - 306.8) < 1e-9
        request.query_params.update(metric='current_avg_a', granularity='day')
        current = [point for point in q.get_timeseries(request)['points'] if point['value'] is not None]
        assert [float(point['value']) for point in current] == [1, 2], current
        assert all(point['timestamp'].astimezone(__import__('zoneinfo').ZoneInfo('Europe/Moscow')).hour == 0 for point in current)
        # Legacy rows with an unknown count cannot claim a precise mean.
        with psycopg.connect(fixture.target_dsn) as connection:
            connection.execute("UPDATE student_schema.electricity_sensor_readings_hourly SET voltage_avg_v_count=NULL WHERE voltage_avg_v IS NOT NULL")
        assert q.get_summary(request)['avg_voltage_v'] is None
        request.query_params.update({'from':'2026-10-16T00:00:00+03:00','to':'2026-10-16T23:59:59+03:00'})
        assert q.get_summary(request)['total_energy_kwh'] == 72
        with psycopg.connect(fixture.target_dsn) as connection:
            connection.execute("UPDATE student_schema.electricity_sensor_readings_hourly SET active_power_w_avg_count=NULL WHERE bucket_start >= '2026-10-16 00:00+03'")
        summary = q.get_summary(request)
        assert summary['unverified_rows'] == 24 and summary['total_energy_kwh'] is None
        assert summary['current_power_kw'] is None and summary['avg_power_kw'] is None and summary['max_power_kw'] is None
        assert q.get_top_devices(request)[0]['energy_kwh'] is None
    settings = settings_class(ANALYTICS_POSTGRES_HOST='db', ANALYTICS_POSTGRES_PORT=5432,
        ANALYTICS_POSTGRES_DB='test_adapter_target', ANALYTICS_POSTGRES_USER='postgres',
        ANALYTICS_POSTGRES_PASSWORD='adapter-test-only', ENERGY_USE_STORED_ENERGY=True)
    stats = fetch_stats(period_class(date_from=date(2026,10,16),date_to=date(2026,10,16)), 'period_1', ['Meter A'], settings)
    assert stats.mean_kw is None and stats.observations == 0 and stats.total_energy_kwh is None


def check_missing_measurements(q, metadata, request, settings_class, period_class, fetch_stats):
    from django.test import override_settings
    from adapter.tests.test_source_schema import SourceSchemaTests
    fixture = SourceSchemaTests()
    fixture.setUp()
    fixture.reset_source(('ts', 'sensor_name', 'u1', 'frequency'))
    fixture.run_refresh(True)
    request.query_params['granularity'] = 'hour'
    for stored in (False, True):
        with override_settings(ENERGY_USE_STORED_ENERGY=stored), \
                patch.object(q, '_matching_data_names', return_value=['Meter A']), \
                patch.object(q, '_with_metadata', return_value=metadata), \
                patch.object(q, '_device_labels', return_value={}):
            summary = q.get_summary(request)
            assert summary['total_energy_kwh'] is None
            assert summary['avg_power_kw'] is None
            assert summary['current_power_kw'] is None
            assert summary['avg_voltage_v'] == 230 and summary['avg_frequency_hz'] == 50
            points = q.get_timeseries(request)['points']
            assert points and all(point['value'] is None and point['energy_kwh'] is None for point in points)
            assert all(point['available_value'] is None and point['available_meters'] == 0
                       and point['total_meters'] == 1 for point in points)
            assert q.get_top_devices(request)[0]['energy_kwh'] is None
            assert q.get_room_loads(request)[0]['energy_kwh'] is None
            assert q.get_room_loads(request)[0]['avg_power_kw'] is None
            assert q._aggregate_room_load_rows(q.get_room_loads(request), 'Other')['avg_power_kw'] is None
            assert all(day['energy_kwh'] is None for day in q.get_weekday_heatmap(request)['meters'][0]['days'])
            request.query_params['granularity'] = 'day'
            assert q.get_timeseries(request)['points'][0]['value'] is None
            request.query_params['granularity'] = 'hour'
        settings = settings_class(ANALYTICS_POSTGRES_HOST='db', ANALYTICS_POSTGRES_PORT=5432,
                                  ANALYTICS_POSTGRES_DB='test_adapter_target', ANALYTICS_POSTGRES_USER='postgres',
                                  ANALYTICS_POSTGRES_PASSWORD='adapter-test-only', ENERGY_USE_STORED_ENERGY=stored)
        stats = fetch_stats(period_class(date_from=date(2026, 10, 15), date_to=date(2026, 10, 15)), 'period_1', ['Meter A'], settings)
        assert stats.mean_kw is None and stats.observations == 0 and stats.total_energy_kwh is None

    # A known zero must still be returned as zero, in either energy mode.
    fixture.reset_source(('ts', 'sensor_name', 'pt'))
    with psycopg.connect(fixture.source_dsn) as connection:
        connection.execute('UPDATE public.review_readings SET pt=0')
    fixture.run_refresh(True)
    for stored in (False, True):
        with override_settings(ENERGY_USE_STORED_ENERGY=stored), patch.object(q, '_matching_data_names', return_value=['Meter A']):
            assert q.get_summary(request)['total_energy_kwh'] == 0
            assert all(point['value'] == 0 and point['available_value'] == 0 and point['energy_kwh'] == 0
                       and point['available_meters'] == point['total_meters'] == 1
                       for point in q.get_timeseries(request)['points'])

    # An unknown meter is not silently omitted from total power or the z-test.
    fixture.fixture.setUp()
    fixture.fixture.add_meter_without_power()
    fixture.fixture.run_refresh(True, allowed_sensors={'Meter A', 'Meter B'})
    for stored in (False, True):
        with override_settings(ENERGY_USE_STORED_ENERGY=stored), patch.object(q, '_matching_data_names', return_value=['Meter A', 'Meter B']):
            assert q.get_summary(request)['current_power_kw'] is None
            assert q.get_summary(request)['total_energy_kwh'] is None
            assert all(point['value'] is None for point in q.get_timeseries(request)['points'])
            for granularity in ('hour', 'day', 'week'):
                request.query_params['granularity'] = granularity
                points = q.get_timeseries(request)['points']
                expected = [1] * 12 + [3] * 12 if granularity == 'hour' else [2]
                assert [point['available_value'] for point in points] == expected
                assert points and all(point['value'] is None
                                      and point['available_meters'] == 1 and point['total_meters'] == 2
                                      and point['energy_kwh'] is None for point in points), points
            request.query_params['granularity'] = 'hour'

    # A meter with no aggregate row in an hour still belongs to the range's
    # meter scope. Known measurements survive, but the full total stays NULL.
    with psycopg.connect(fixture.target_dsn) as connection:
        connection.execute("DELETE FROM student_schema.electricity_sensor_readings_hourly WHERE sensor_name='Meter B' AND bucket_start='2026-10-15 00:00+03'")
        connection.execute("DELETE FROM student_schema.electricity_sensor_readings_hourly WHERE sensor_name='Meter A' AND bucket_start='2026-10-15 01:00+03'")
    with override_settings(ENERGY_USE_STORED_ENERGY=True), patch.object(q, '_matching_data_names', return_value=['Meter A', 'Meter B']):
        points = q.get_timeseries(request)['points']
        assert points[0]['value'] is None and points[0]['available_value'] == 1
        assert points[0]['available_meters'] == 1 and points[0]['total_meters'] == 2
        assert points[1]['value'] is None and points[1]['available_value'] is None
        assert points[1]['available_meters'] == 0 and points[1]['total_meters'] == 2


def check_available_energy(q, fixture):
    from django.test import override_settings
    fixture.setUp()
    fixture.add_meter_without_power()
    with psycopg.connect(fixture.source_dsn) as conn:
        conn.execute("UPDATE customer SET power_kw=NULL WHERE meter_id='42' AND время='2026-10-15 00:00'")
    fixture.run_refresh(True, allowed_sensors={'Meter A', 'Meter B'})
    request = SimpleNamespace(query_params={'from':'2026-10-15T00:00:00+03:00',
        'to':'2026-10-15T23:59:59+03:00','granularity':'hour'})
    for stored in (False, True):
        with override_settings(ENERGY_USE_STORED_ENERGY=stored), patch.object(q, '_matching_data_names', return_value=None):
            summary = q.get_summary(request)
            assert summary['total_energy_kwh'] is None
            assert summary['available_energy_kwh'] == 47
            points = q.get_timeseries(request)['points']
            assert len(points) == 24 and points[0]['available_energy_kwh'] is None
            assert sum(p['available_energy_kwh'] for p in points if p['available_energy_kwh'] is not None) == 47
            assert all(p['energy_kwh'] is None for p in points)
            auto = SimpleNamespace(query_params={**request.query_params, 'energy_mode': 'auto'})
            metadata = 'WITH breakers AS (SELECT NULL::text data_name, NULL::text room WHERE FALSE)'
            with patch.object(q, '_with_metadata', return_value=metadata), patch.object(q, '_device_labels', return_value={}):
                meter, = q.get_top_devices(auto)
                room, = q.get_room_loads(auto)
                assert meter['energy_kwh'] is None and room['energy_kwh'] is None
                assert room['is_unallocated']
                assert meter['available_energy_kwh'] == room['available_energy_kwh'] == 47


def check_dashboard_energy_fallback(q, fixture):
    from django.test import override_settings
    from rest_framework.test import APIRequestFactory, force_authenticate
    from apps.consumption.dashboard_views import DashboardTopDevicesView, DashboardRoomLoadsView

    with psycopg.connect(fixture.target_dsn) as conn:
        conn.execute("""
            TRUNCATE student_schema.electricity_sensor_readings_hourly;
            INSERT INTO student_schema.electricity_sensor_readings_hourly
                (sensor_name, bucket_start, points_count, active_power_w_avg_count,
                 active_power_w_avg, energy_kwh, available_energy_kwh)
            SELECT name, '2026-10-15 00:00+03'::timestamptz + h * interval '1 hour',
                   1, 1, amount * 1000, amount, amount
            FROM (VALUES ('A',1), ('B',2), ('C',0), ('D',NULL)) m(name,amount)
            CROSS JOIN generate_series(0,23) h WHERE name <> 'B' OR h < 23
        """)
    metadata = """WITH breakers(data_name,room) AS (
        VALUES ('A','Shared'),('B','Shared'),('B','Second'),('C','Zero'),('D','Unknown'))"""
    params = {'from': '2026-10-15T00:00:00+03:00', 'to': '2026-10-15T23:59:59+03:00',
              'energy_mode': 'auto'}

    def fetch(view):
        request = APIRequestFactory().get('/', params)
        force_authenticate(request, user=SimpleNamespace(is_authenticated=True))
        response = view.as_view()(request)
        assert response.status_code == 200, response.data
        return response.data

    for stored in (True, False):
        with override_settings(ENERGY_USE_STORED_ENERGY=stored), patch.object(q, '_matching_data_names', return_value=None), \
                patch.object(q, '_with_metadata', return_value=metadata), patch.object(q, '_device_labels', return_value={}):
            top = fetch(DashboardTopDevicesView)
            assert [(r['data_name'], r['energy_kwh'], r['available_energy_kwh']) for r in top] == [
                ('B', None, 46), ('A', 24, 24), ('C', 0, 0)], top
            request = SimpleNamespace(query_params=params)
            assert q.get_top_devices(request, limit=1) == top[:1]
            rooms = fetch(DashboardRoomLoadsView)
            assert [(r['room'], r['energy_kwh'], r['available_energy_kwh']) for r in rooms] == [
                ('Shared', None, 47), ('Second', None, 23), ('Zero', 0, 0)], rooms
            other = q.get_room_loads(request, limit=1)[0]
            assert other['is_other'] and other['energy_kwh'] is None
            assert other['available_energy_kwh'] == q.get_summary(request)['available_energy_kwh'] == 70
            unbounded = SimpleNamespace(query_params={'energy_mode': 'auto'})
            assert q.get_top_devices(unbounded) == top
            assert q.get_room_loads(unbounded) == rooms
            legacy = SimpleNamespace(query_params={})
            assert all('available_energy_kwh' not in row for row in q.get_top_devices(legacy) + q.get_room_loads(legacy))


def check_seven_daily_positions(q, fixture):
    """The reported week: adjacent days plus an isolated last measured zero."""
    from django.test import override_settings
    from zoneinfo import ZoneInfo
    with psycopg.connect(fixture.target_dsn) as conn:
        conn.execute('TRUNCATE student_schema.electricity_sensor_readings_daily')
        for day, value in [('2026-10-30', 1000), ('2026-10-31', 2000), ('2026-11-04', 0)]:
            conn.execute('''INSERT INTO student_schema.electricity_sensor_readings_daily
                (bucket_start,sensor_name,points_count,active_power_w_avg,active_power_w_avg_count,
                 available_energy_kwh) VALUES(%s,'Meter A',1,%s,1,0),(%s,'Silent',0,NULL,0,NULL)''',
                (day,value,day))
    request = SimpleNamespace(query_params={'from':'2026-10-29T00:00:00+03:00',
        'to':'2026-11-04T23:59:59+03:00','granularity':'day'})
    with override_settings(ENERGY_USE_STORED_ENERGY=True), patch.object(q, '_matching_data_names', return_value=None):
        points = q.get_timeseries(request)['points']
        assert len(points) == 7
        assert [p['timestamp'].astimezone(ZoneInfo('Europe/Moscow')).date().isoformat() for p in points] == [
            '2026-10-29','2026-10-30','2026-10-31','2026-11-01','2026-11-02','2026-11-03','2026-11-04']
        assert [p['available_value'] for p in points] == [None,1,2,None,None,None,0]
        assert all(p['total_meters'] == 2 for p in points)
        assert all(p['value'] is None and p['energy_kwh'] is None for p in points)


def check_missing_hourly_row(q, fixture, analytics_settings=None):
    """Check the dashboard and optionally analytics on the same disposable fixture."""
    from django.test import override_settings

    if analytics_settings is not None:
        from app.schemas.period_comparison import PeriodComparisonRequest, PeriodInput
        from app.services.period_comparison import compare_periods

        day = date(2026, 10, 15)
        next_day = day + timedelta(days=1)
        period = PeriodInput(date_from=day, date_to=day)
        comparison_period = PeriodInput(date_from=next_day, date_to=next_day)
    request = SimpleNamespace(query_params={
        'from': '2026-10-15T00:00:00+03:00', 'to': '2026-10-15T23:59:59+03:00',
        'granularity': 'hour',
    })
    start = datetime.fromisoformat(request.query_params['from'])
    expected_timestamps = [start + timedelta(hours=hour) for hour in range(24)]
    table = 'student_schema.electricity_sensor_readings_hourly'
    last_hour = "bucket_start = TIMESTAMPTZ '2026-10-15 23:00+03'"
    last_b = f"{last_hour} AND sensor_name = 'Meter B'"
    first_day_b = "bucket_start < TIMESTAMPTZ '2026-10-16 00:00+03' AND sensor_name = 'Meter B'"
    both = ['Meter A', 'Meter B']

    # Day expectations: full energy, available energy, strict power hours.
    # Final hour: full energy, strict power, available energy and power, available meters, total meters.
    # The fixture keeps available energy in kWh equal to available power in kW.
    # Scope is the names present in each filtered period. A meter absent
    # throughout the period cannot be discovered from its aggregate rows.
    cases = (
        ('complete', None, both, (48, 48, 24), (2, 2, 2, 2, 2)),
        ('missing B at 23:00', f'DELETE FROM {table} WHERE {last_b}', both, (None, 47, 23), (None, None, 1, 1, 2)),
        ('missing B, filtered to A', f'DELETE FROM {table} WHERE {last_b}', ['Meter A'], (24, 24, 24), (1, 1, 1, 1, 1)),
        ('missing B at peak hour', f'DELETE FROM {table} WHERE {last_b}; '
         f'UPDATE {table} SET active_power_w_avg = 10000, energy_kwh = 10, available_energy_kwh = 10 '
         f'WHERE {last_hour}', both, (None, 56, 23), (None, None, 10, 1, 2)),
        ('explicit NULL', f'UPDATE {table} SET active_power_w_avg = NULL, active_power_w_avg_count = 0, '
         f'energy_kwh = NULL, available_energy_kwh = NULL WHERE {last_b}', both, (None, 47, 23), (None, None, 1, 1, 2)),
        ('missing energy with known power', f'UPDATE {table} SET energy_kwh = NULL WHERE {last_b}',
         both, (None, 48, 24), (None, 2, 2, 2, 2)),
        ('measured zero', f'UPDATE {table} SET active_power_w_avg = 0, energy_kwh = 0, '
         f'available_energy_kwh = 0 WHERE {last_b}', both, (47, 47, 24), (1, 1, 1, 2, 2)),
        ('missing hour', f'DELETE FROM {table} WHERE {last_hour}', both, (None, 46, 23), (None, None, None, 0, 2)),
        ('legacy unknown metric count', f'UPDATE {table} SET active_power_w_avg_count = NULL, '
         f'available_energy_kwh = NULL WHERE {last_b}', both, (None, 47, 23), (None, None, 1, 1, 2)),
        ('B only in period 2', f'DELETE FROM {table} WHERE {first_day_b}', both, (24, 24, 24), (1, 1, 1, 1, 1)),
    )
    differences = []
    for label, change, meters, (full, available, hours), final_hour in cases:
        with psycopg.connect(fixture.target_dsn) as connection:
            connection.execute(f'TRUNCATE {table}')
            connection.execute(f'''
                INSERT INTO {table} (bucket_start, sensor_name, points_count,
                    active_power_w_avg, active_power_w_avg_count, energy_kwh, available_energy_kwh)
                SELECT ts, meter, 1, 1000, 1, 1, 1
                FROM generate_series(TIMESTAMPTZ '2026-10-15 00:00+03',
                    TIMESTAMPTZ '2026-10-16 23:00+03', INTERVAL '1 hour') AS hours(ts)
                CROSS JOIN (VALUES ('Meter A'), ('Meter B')) AS meters(meter)
            ''')
            # Vary period 2 so a difference in means has a defined Z statistic.
            connection.execute(f'''
                UPDATE {table}
                SET active_power_w_avg = 2000, energy_kwh = 2, available_energy_kwh = 2
                WHERE bucket_start = TIMESTAMPTZ '2026-10-16 00:00+03' AND sensor_name = 'Meter B'
            ''')
            if change:
                connection.execute(change)

        request.query_params['data_name'] = ','.join(meters)
        if analytics_settings is not None:
            comparison = PeriodComparisonRequest(
                period_1=period, period_2=comparison_period, data_names=meters,
            )
        for stored in (False, True):
            with override_settings(ENERGY_USE_STORED_ENERGY=stored):
                summary = q.get_summary(request)
                points = q.get_timeseries(request)['points']
                if label == 'missing B at 23:00':
                    check_missing_row_device_detail(q, request)
            last_point = points[-1] if points else {}
            last_full, last_power, last_available, last_available_meters, scope = final_hour
            # Every stored row in this fixture has one source point.
            latest_point = next((point for point in reversed(points) if point['points']), {})
            strict_power = [p['value'] for p in points if p['value'] is not None]
            avg_power = sum(strict_power) / len(strict_power) if strict_power else None
            summary_avg = summary['avg_power_kw']
            chart_energy = [p['energy_kwh'] for p in points if p['energy_kwh'] is not None]
            chart_total = sum(chart_energy) if len(chart_energy) == 24 else None
            chart_available = sum(p['available_energy_kwh'] for p in points if p['available_energy_kwh'] is not None)
            checks = (
                ('Django summary full energy', full, summary['total_energy_kwh']),
                ('Django summary available energy', available, summary['available_energy_kwh']),
                ('Django summary meter scope', scope, summary['devices_count']),
                ('Django summary current power', latest_point.get('value'), summary['current_power_kw']),
                ('Django summary current timestamp', latest_point.get('timestamp'), summary['timestamp_iso']),
                ('Django summary average power', round(avg_power, 12) if avg_power is not None else None,
                 round(summary_avg, 12) if summary_avg is not None else None),
                ('Django summary peak power', max(strict_power, default=None), summary['max_power_kw']),
                ('Django chart Moscow hours', expected_timestamps, [p['timestamp'] for p in points]),
                ('Django chart full energy', full, chart_total),
                ('Django chart available energy', available, chart_available),
                ('Django chart strict hours', hours, len(strict_power)),
                ('Django chart final hour full energy', last_full, last_point.get('energy_kwh')),
                ('Django chart final hour available energy', last_available, last_point.get('available_energy_kwh')),
                ('Django chart final hour strict power', last_power, last_point.get('value')),
                ('Django chart final hour available power', last_available, last_point.get('available_value')),
                ('Django chart final hour available meters', last_available_meters, last_point.get('available_meters')),
                ('Django chart final hour meter scope', scope, last_point.get('total_meters')),
            )
            if analytics_settings is not None:
                configured = analytics_settings.model_copy(update={'use_stored_energy': stored})
                result = compare_periods(comparison, configured)
                stats, next_stats = result.periods
                first_power = [scope] * 23
                if last_power is not None:
                    first_power.append(last_power)
                second_power = [3] + [2] * 23 if meters == both else [1] * 24
                for observed, expected_energy, expected_hours, expected_power in (
                    (stats, full, hours, first_power),
                    (next_stats, sum(second_power), 24, second_power),
                ):
                    checks += (
                        (f'FastAPI {observed.key} full energy', expected_energy, observed.total_energy_kwh),
                        (f'FastAPI {observed.key} strict hours', expected_hours, observed.observations),
                        (f'FastAPI {observed.key} mean power', round(mean(expected_power), 12),
                         round(observed.mean_kw, 12) if observed.mean_kw is not None else None),
                        (f'FastAPI {observed.key} variance', round(variance(expected_power), 12),
                         round(observed.variance_kw2, 12) if observed.variance_kw2 is not None else None),
                    )
                if label == 'missing B at 23:00':
                    swapped_request = comparison.model_copy(update={
                        'period_1': comparison_period, 'period_2': period,
                    })
                    swapped_result = compare_periods(swapped_request, configured)
                    checks += (
                        ('FastAPI swapped period 1', next_stats.model_copy(update={'key': 'period_1'}),
                         swapped_result.periods[0]),
                        ('FastAPI swapped period 2', stats.model_copy(update={'key': 'period_2'}),
                         swapped_result.periods[1]),
                        ('FastAPI swapped Z statistic', -result.z_statistic, swapped_result.z_statistic),
                    )
            for metric, expected, actual in checks:
                if actual != expected:
                    differences.append(f'{label} (stored={int(stored)}): {metric}: expected {expected}, got {actual}')

    if differences:
        raise SystemExit('Missing hourly row contract differences:\n' + '\n'.join(differences))
    print('Missing hourly row contract passed in both energy modes.')


def check_missing_row_device_detail(q, request):
    from rest_framework.test import APIRequestFactory, force_authenticate
    from apps.consumption.dashboard_views import DashboardDeviceDetailView

    metadata = """WITH devices(data_name) AS (VALUES ('Meter A'), ('Meter B')),
        links AS (
            SELECT NULL::text AS data_name, NULL::text AS room, NULL::text AS floor, NULL::text AS building,
                NULL::text AS phase1_color, NULL::text AS phase2_color, NULL::text AS phase3_color
            WHERE FALSE
        ),
        breakers AS (SELECT *, NULL::text AS breaker FROM links),
        consumers AS (SELECT *, NULL::text AS power_consumer, NULL::text AS consumer_class FROM links)"""
    view = DashboardDeviceDetailView.as_view()
    factory = APIRequestFactory()
    with patch.object(q, '_with_metadata', return_value=metadata):
        for meter, full, available in (('Meter A', 24, 24), ('Meter B', None, 23)):
            detail_request = factory.get('/', request.query_params)
            force_authenticate(detail_request, user=SimpleNamespace(is_authenticated=True))
            response = view(detail_request, data_name=meter)
            assert response.status_code == 200, response.data
            detail = response.data
            assert detail['device']['data_name'] == meter, detail
            metadata_request = factory.get('/', {'include_summary': '0'})
            force_authenticate(metadata_request, user=SimpleNamespace(is_authenticated=True))
            with patch.object(q, 'get_summary', side_effect=AssertionError('unexpected summary')):
                metadata = view(metadata_request, data_name=meter)
            assert metadata.data == {**detail, 'summary': None}
            summary = detail['summary']
            assert summary['devices_count'] == 1, summary
            assert summary['total_energy_kwh'] == full, summary
            assert summary['available_energy_kwh'] == available, summary


def configure_django():
    os.environ.update({
        'POSTGRES_HOST': 'db', 'POSTGRES_PORT': '5432', 'POSTGRES_USER': 'postgres',
        'POSTGRES_PASSWORD': 'adapter-test-only', 'DJANGO_POSTGRES_DB': 'test_adapter_target',
        'ENERGY_AGG_POSTGRES_DB': 'test_adapter_target', 'SOURCE_POSTGRES_DB': 'test_adapter_source',
        'ENERGY_USE_STORED_ENERGY': '1', 'DJANGO_SETTINGS_MODULE': 'config.settings',
    })
    sys.path.insert(0, '/app/backend')
    import django
    django.setup()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check-missing-row-contract', nargs='?', const='both', choices=('django', 'both'))
    args = parser.parse_args()
    from adapter.tests.test_adapter import IntegrationTests
    IntegrationTests.setUpClass()
    fixture = IntegrationTests()
    fixture.setUp()
    configure_django()
    from apps.consumption import dashboard_queries as q
    if args.check_missing_row_contract == 'django':
        check_missing_hourly_row(q, fixture)
        return

    sys.path.insert(0, '/app/analytics')
    from app.core.config import Settings
    from app.schemas.period_comparison import PeriodInput
    from app.services.period_comparison import fetch_period_stats
    settings = Settings(ANALYTICS_POSTGRES_HOST='db', ANALYTICS_POSTGRES_PORT=5432,
                        ANALYTICS_POSTGRES_DB='test_adapter_target', ANALYTICS_POSTGRES_USER='postgres',
                        ANALYTICS_POSTGRES_PASSWORD='adapter-test-only', ENERGY_USE_STORED_ENERGY=True)
    if args.check_missing_row_contract:
        check_missing_hourly_row(q, fixture, settings)
        return

    fixture.run_refresh(True)
    request = SimpleNamespace(query_params={'from': '2026-10-15T00:00:00+03:00', 'to': '2026-10-15T23:59:59+03:00', 'granularity': 'hour'})
    metadata = "WITH devices AS (SELECT 'Meter A'::text data_name, 'Meter A'::text dashboard_label, '101'::text power_location), breakers AS (SELECT 'Meter A'::text data_name, '101'::text room)"
    with patch.object(q, '_matching_data_names', return_value=['Meter A']), patch.object(q, '_with_metadata', return_value=metadata), patch.object(q, '_device_labels', return_value={}):
        assert q.get_summary(request)['total_energy_kwh'] == 48
        assert sum(p['energy_kwh'] for p in q.get_timeseries(request)['points']) == 48
        assert q.get_top_devices(request)[0]['energy_kwh'] == 48
        assert q.get_room_loads(request)[0]['energy_kwh'] == 48
        assert sum(d['energy_kwh'] or 0 for d in q.get_weekday_heatmap(request)['meters'][0]['days']) == 48
        request.query_params['granularity'] = 'day'
        assert q.get_timeseries(request)['points'][0]['energy_kwh'] == 48
        with psycopg.connect(fixture.target_dsn) as conn:
            conn.execute("UPDATE student_schema.electricity_sensor_readings_hourly SET energy_kwh=NULL WHERE bucket_start='2026-10-15 00:00+03'")
        assert q.get_summary(request)['total_energy_kwh'] is None
        assert q.get_top_devices(request)[0]['energy_kwh'] is None
        assert q.get_room_loads(request)[0]['energy_kwh'] is None
    result = fetch_period_stats(PeriodInput(date_from=date(2026, 10, 15), date_to=date(2026, 10, 15)), 'period_1', ['Meter A'], settings)
    assert result.total_energy_kwh is None
    assert result.mean_kw == 2 and result.observations == 24
    check_missing_measurements(q, metadata, request, Settings, PeriodInput, fetch_period_stats)
    check_exact_metric_weights(q, metadata, Settings, PeriodInput, fetch_period_stats)
    from apps.notifications.energy import load_days
    days = load_days(date(2026,10,15), date(2026,10,17))
    assert days[date(2026,10,15)]['Meter A'] is None
    assert days[date(2026,10,16)]['Meter A'] == 72
    with psycopg.connect(fixture.target_dsn) as connection:
        connection.execute("UPDATE student_schema.electricity_sensor_readings_daily SET active_power_w_avg_count=NULL WHERE bucket_start='2026-10-16'")
    assert load_days(date(2026,10,16), date(2026,10,17))[date(2026,10,16)]['Meter A'] is None
    check_available_energy(q, fixture)
    check_seven_daily_positions(q, fixture)
    check_missing_hourly_row(q, fixture, settings)
    check_dashboard_energy_fallback(q, fixture)
    print('Consumer SQL checks passed: numeric weights, both energy modes, available data, seven Moscow dates and isolated zero.')


if __name__ == '__main__':
    main()
