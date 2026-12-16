from datetime import date,datetime,timezone
from decimal import Decimal
import os
import unittest
from unittest.mock import patch,MagicMock
from types import SimpleNamespace
import psycopg
from adapter.mapping import column_types
from adapter.notification_data import read_day,Reader
from adapter.model import Settings
from adapter.tests import test_adapter as fixtures


class NotificationReaderValidationTests(unittest.TestCase):
    def test_daily_query_uses_adapter_timeout(self):
        for seconds in (120, 45):
            settings = Settings('', '', profile={}, statement_timeout_seconds=seconds)
            with patch('adapter.notification_data.stored_hours', return_value=None), \
                    patch('adapter.notification_data.psycopg.connect') as connect, \
                    patch('adapter.notification_data.column_types', side_effect=ValueError('stop')):
                with self.assertRaisesRegex(ValueError, 'stop'):
                    read_day(settings, ['A'], date(2026, 10, 15), datetime(2026, 10, 17, tzinfo=timezone.utc))
                connect.return_value.__enter__.return_value.execute.assert_any_call(
                    "SELECT set_config('statement_timeout', %s, false)", (f'{seconds}s',))

    def test_invalid_body_does_not_connect(self):
        reader=Reader()
        try:
            for body in ({},{'days':[],'meters':['A']},{'days':['2026-11-11'],'meters':[]},
                         {'days':['2026-11-11'],'meters':['A','A']}):
                with self.assertRaises(ValueError):reader.get(None,body)
        finally:reader.pool.shutdown()


@unittest.skipUnless(os.environ.get('ADAPTER_TEST_ADMIN_DSN'),'Isolated PostgreSQL required')
class NotificationReaderSqlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):fixtures.IntegrationTests.setUpClass()

    def test_selective_coverage_preserves_metrics_and_rejects_mismatch(self):
        from adapter.notification_coverage import complete_day
        fixture = fixtures.IntegrationTests()
        fixture.setUp()
        day = date(2026, 10, 15)
        settings = fixture.settings
        fixture.run_refresh(apply=True)
        with psycopg.connect(settings.target_dsn, autocommit=True) as c:
            query = 'SELECT * FROM student_schema.electricity_sensor_readings_hourly ORDER BY bucket_start'
            original = c.execute(query).fetchall()
            c.execute("""UPDATE student_schema.electricity_sensor_readings_hourly
                SET coverage_profile=NULL,power_seconds_sum=NULL,power_seconds_count=NULL""")
            self.assertEqual(complete_day(settings, 'Meter A', day), 24)
            self.assertIsNone(c.execute(query).fetchone()[-1])
            self.assertEqual(complete_day(settings, 'Meter A', day, apply=True), 24)
            self.assertEqual(c.execute(query).fetchall(), original)
            self.assertEqual(complete_day(settings, 'Meter A', day, apply=True), 0)
            c.execute("""UPDATE student_schema.electricity_sensor_readings_hourly
                SET coverage_profile=NULL,power_seconds_sum=NULL,power_seconds_count=NULL,
                points_count=points_count+1""")
            before = c.execute(query).fetchall()
            with self.assertRaises(ValueError):
                complete_day(settings, 'Meter A', day, apply=True)
            self.assertEqual(c.execute(query).fetchall(), before)

    def test_exact_writer_snapshot_and_legacy_fallback(self):
        from dataclasses import replace
        from adapter.runner import refresh
        fixture = fixtures.IntegrationTests()
        fixture.setUp()
        day = date(2026, 10, 15)
        now = datetime(2026, 10, 17, tzinfo=timezone.utc)
        settings = replace(fixture.settings, sample_seconds=Decimal(5),
                           profile={**fixture.profile, 'sample_seconds': 5})
        with psycopg.connect(settings.source_dsn) as c:
            c.execute('TRUNCATE customer')
            c.execute("""INSERT INTO customer VALUES
                ('2026-10-14 23:59:58','42',1,230),
                ('2026-10-15 00:00:03','42',0,230),
                ('2026-10-15 01:59:58','42',2,230),
                ('2026-10-15 01:59:58','42',2,230),
                ('2026-10-15 01:59:58','42',2,231),
                ('2026-10-15 01:59:58','42',5,230),
                ('2026-10-15 02:00:02','42',NULL,230),
                ('2026-10-15 04:59:58','42',0,230)""")
        expected = read_day(settings, ['Meter A'], day, now)
        self.assertEqual([r['hour'] for r in expected], [0, 1, 2, 4, 5])
        self.assertEqual(Decimal(expected[2]['covered_seconds']), 2)
        self.assertEqual(Decimal(expected[2]['available_kwh']), Decimal(6000)/3600000)
        self.assertIsNone(expected[-1]['available_kwh'])
        refresh(settings, start=day, end=date(2026,10,16), apply=True, now=now,
                allowed_sensors={'Meter A', 'Empty'})
        with patch('adapter.notification_data.column_types', side_effect=AssertionError):
            self.assertEqual(read_day(settings, ['Meter A','Empty'], day, now), expected)
        other = replace(settings, profile={**settings.profile, 'name': 'Different source profile'})
        with patch('adapter.notification_data.column_types', wraps=column_types) as lookup:
            self.assertEqual(read_day(other, ['Meter A'], day, now), expected)
            lookup.assert_called_once()
        with self.assertRaisesRegex(ValueError, 'Превышено время'):
            read_day(other, ['Meter A'], day, now, deadline=0)
        with patch('adapter.notification_data.stored_hours', side_effect=AssertionError):
            live = read_day(settings, ['Meter A'], day, datetime(2026,10,15,0,tzinfo=timezone.utc))
            self.assertEqual(live, expected[:3])
        with psycopg.connect(settings.target_dsn) as c:
            c.execute("""UPDATE student_schema.electricity_sensor_readings_hourly
                SET coverage_profile=NULL WHERE sensor_name='Meter A' AND points_count=0""")
        with patch('adapter.notification_data.column_types', wraps=column_types) as lookup:
            self.assertEqual(read_day(settings, ['Meter A'], day, now), expected)
            lookup.assert_called_once()

    def test_exact_time_not_count_duplicates_zero_and_previous_boundary(self):
        fixture=fixtures.IntegrationTests();fixture.setUp()
        profile=fixture.profile
        profile['sample_seconds']=5
        settings=Settings(fixture.source_dsn,fixture.target_dsn,source_table='public.customer',sample_seconds=Decimal(5),profile=profile)
        with psycopg.connect(fixture.source_dsn) as c:
            c.execute('TRUNCATE customer')
            c.execute("""INSERT INTO customer VALUES
                ('2026-10-14 23:59:58','42',1,230),
                ('2026-10-15 00:00:03','42',0,230),
                ('2026-10-15 00:00:03','42',0,230),
                ('2026-10-15 00:00:08','42',NULL,230)""")
        rows=read_day(settings,['Meter A'],date(2026,10,15),datetime(2026,10,17,tzinfo=timezone.utc))
        self.assertEqual(len(rows),1)
        self.assertEqual(Decimal(rows[0]['covered_seconds']),8)
        self.assertEqual(Decimal(rows[0]['available_kwh']),Decimal(3000)/Decimal(3600000))
        with psycopg.connect(fixture.source_dsn) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM customer').fetchone()[0],4)

        with psycopg.connect(fixture.source_dsn) as c:
            c.execute('TRUNCATE customer')
            c.execute("INSERT INTO customer VALUES ('2026-10-14 23:59:58','42',1,230)")
        boundary=read_day(settings,['Meter A'],date(2026,10,15),datetime(2026,10,17,tzinfo=timezone.utc))
        self.assertEqual(Decimal(boundary[0]['covered_seconds']),3)
        self.assertIsNone(boundary[0]['available_kwh'])


class NotificationReaderCacheTests(unittest.TestCase):
    def test_completed_history_bypasses_saturated_source_queue(self):
        from concurrent.futures import Future
        reader = Reader()
        reader.jobs.update({str(i): Future() for i in range(3)})
        body = {'days':['2026-10-13','2026-10-15'], 'meters':['A']}
        ready = {'state':'ready','rows':[]}
        try:
            with patch('adapter.notification_data.profile_settings', return_value=(object(),'sig')), \
                    patch('adapter.notification_data.electrical_meters',return_value=[{'sensor_name':'A'}]), \
                    patch('adapter.notification_data.stored_preview',side_effect=[ready,None]), \
                    patch.object(reader.pool,'submit',side_effect=AssertionError):
                self.assertEqual(reader.get(None, body), ready)
                self.assertEqual(reader.get(None, body)['state'], 'busy')
        finally:
            reader.pool.shutdown()

    @patch('adapter.notification_data.stored_preview', return_value=None)
    def test_identical_pending_requests_are_coalesced_and_private_fields_hidden(self, snapshot):
        from concurrent.futures import Future
        import time
        reader=Reader();future=Future()
        body={'days':['2026-11-11'],'meters':['A']}
        try:
            with patch('adapter.notification_data.profile_settings',return_value=(object(),'sig')),patch('adapter.notification_data.electrical_meters',return_value=[{'sensor_name':'A'}]),patch.object(reader.pool,'submit',return_value=future) as submit:
                with patch('adapter.notification_data.electrical_meters', return_value=[{'sensor_name':'A'}]) as directory:
                    status = {'job_id': reader.get(None,body)['job_id']}
                    for _ in range(10):
                        self.assertEqual(reader.get(None,status)['state'], 'pending')
                    directory.assert_called_once()
                    self.assertEqual(Reader().get(None,status)['state'], 'expired')
                self.assertEqual(submit.call_count,1)
                future.set_result({'state':'ready','rows':[],'_finished':time.monotonic()})
                self.assertEqual(reader.get(None,status), {'state':'ready','rows':[]})
                with patch('adapter.notification_data.clock.monotonic',return_value=time.monotonic()+301):
                    self.assertEqual(reader.get(None,status)['state'], 'expired')
                reader.invalidate()
                self.assertEqual(reader.get(None,status)['state'], 'expired')
        finally:reader.pool.shutdown()

    def test_daily_reuse_and_failure_do_not_invent_zero_rows(self):
        reader=Reader()
        try:
            day=date(2026,11,11);now=datetime(2026,11,15,tzinfo=timezone.utc)
            with patch('adapter.notification_data.read_day',return_value=[{'available_kwh':'0'}]) as read:
                first=reader.run(None,('A',),[day],now,'sig')
                second=reader.run(None,('A',),[day],now,'sig')
                self.assertEqual(read.call_count,1)
                self.assertEqual(first['rows'],second['rows'])
            with patch('adapter.notification_data.read_day',side_effect=psycopg.OperationalError('secret-DSN')):
                result=reader.run(None,('B',),[day],now,'sig')
                self.assertEqual(result['state'],'error')
                self.assertNotIn('rows',result)
                self.assertNotIn('secret',result['detail'])
        finally:reader.pool.shutdown()
