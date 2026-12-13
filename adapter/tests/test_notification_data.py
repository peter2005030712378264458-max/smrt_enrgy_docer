from datetime import date,datetime,timezone
from decimal import Decimal
import os
import unittest
from unittest.mock import patch,MagicMock
from types import SimpleNamespace
import psycopg
from adapter.notification_data import read_day,Reader
from adapter.model import Settings
from adapter.tests import test_adapter as fixtures


class NotificationReaderValidationTests(unittest.TestCase):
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
    def test_identical_pending_requests_are_coalesced_and_private_fields_hidden(self):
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
