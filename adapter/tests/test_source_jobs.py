import os
from datetime import date
import unittest
from unittest.mock import patch

import psycopg

from adapter.service import Controller, process_job
from adapter.runner import ProfileIncompatible
from adapter.sources.mongo import SourceUnavailable
from adapter.tests import source_baseline, test_adapter
from adapter.tests.test_source_profiles import example


@unittest.skipUnless(os.getenv('ADAPTER_TEST_ADMIN_DSN'), 'Isolated PostgreSQL required')
class JobTests(unittest.TestCase):
    def setUp(self):
        source_baseline.main()
        fixture = test_adapter.IntegrationTests
        self.store = fixture.store
        self.store.install_directory()
        self.source = fixture.source_dsn
        env = patch.dict(os.environ, ENERGY_AGG_TARGET_DSN=fixture.target_dsn)
        env.start()
        self.addCleanup(env.stop)
        self.api = Controller(self.store, {'customer': self.source})
        profile = self.api.dispatch('POST', '/profiles', example('postgresql'))
        self.pid = profile['id']
        self.params = dict(profile_id=self.pid, **{'from':'2026-10-15', 'to':'2026-10-16'})
        self.preview = self.api.dispatch('POST', '/jobs', self.params)
        process_job(self.api, self.store.claim())
        self.api.dispatch('POST', '/profiles/'+self.pid+'/activate', {})
        self.params.update(kind='apply', preview_id=self.preview['id'], replace_confirmed=True)

    def test_independent_reports(self):
        from datetime import datetime
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from adapter.availability import read_report, ZONE
        from adapter.completeness import read_year
        from adapter.completeness_cache import DailyCache
        now = datetime(2026, 10, 16, 8, tzinfo=ZONE)
        with patch.object(self.store, 'enqueue', side_effect=AssertionError):
            report = read_report(self.api, 'day', now)
            self.assertEqual(report['rows'][0]['valid_records'], 1)
            with TemporaryDirectory() as tmp:
                cache = DailyCache(Path(tmp)/'calendar.sqlite3')
                year = read_year(self.api, 2026, lambda *_:None, now=datetime(2026,1,2,tzinfo=ZONE), cache=cache)
                self.assertEqual(year['days'][0]['completeness_percent'], 0)
                self.api.dispatch('POST', '/profiles/'+self.pid+'/activate', {})
                again = read_year(self.api, 2026, lambda *_:None, now=datetime(2026,1,2,tzinfo=ZONE), cache=cache)
                self.assertEqual(again['progress']['reused_days'], 0)

    def test_repair(self):
        begin, end = date(2026,10,15), date(2026,10,16)
        job = self.store.enqueue(self.pid, 'scheduled', begin, end, slot='repair')
        self.store.record_day(self.pid, job['id'], dict(event='day_skipped',date=str(begin)), scheduled=True)
        self.store.query("UPDATE jobs SET status='failed' WHERE id=%s", (job['id'],))
        self.assertEqual(self.store.profile(self.pid)['processed_until'], begin)
        with psycopg.connect(self.source) as conn:
            conn.execute("CREATE OR REPLACE VIEW site.rooms(room) AS VALUES ('101'), ('102'), ('103')")
        preview = self.api.dispatch('POST', '/jobs', dict(self.params, kind='preview', preview_id=None))
        process_job(self.api, self.store.claim())
        self.api.dispatch('POST', '/profiles/'+self.pid+'/activate', {})
        self.api.dispatch('POST', '/jobs', dict(self.params, preview_id=preview['id']))
        process_job(self.api, self.store.claim())
        self.assertEqual(self.store.profile(self.pid)['processed_until'], end)
        self.assertEqual(self.store.query('SELECT outcome FROM day_results WHERE profile_id=%s',
                                         (self.pid,),one=True)['outcome'], 'written')

    def test_workstation_switches_with_active_profile(self):
        from django.test import override_settings, RequestFactory
        from apps.consumption.dashboard_queries import _metadata_db_alias
        from apps.consumption.published import directory_middleware, DirectoryUnavailable
        request = RequestFactory().get('/api/consumption/dashboard/filters/')
        read = directory_middleware(lambda _: _metadata_db_alias())
        with override_settings(ENERGY_METADATA_MODE='profile', ENERGY_METADATA_DB_ALIAS='source',
                               ENERGY_DIRECTORY_DB_ALIAS='analytics'):
            self.assertEqual(read(request), 'analytics')
            self.store.query("UPDATE profiles SET active=false")
            self.store.query("""INSERT INTO profiles(id,document,active,validated)
                                VALUES ('original','{"connection":"paradigm"}',true,true)""")
            self.assertEqual(read(request), 'source')
            self.store.query("UPDATE profiles SET active=false")
            self.store.query('UPDATE profiles SET active=true WHERE id=%s', (self.pid,))
            self.assertEqual(read(request), 'analytics')
            self.store.query('DELETE FROM directory_versions WHERE profile_id=%s', (self.pid,))
            with self.assertRaises(DirectoryUnavailable):
                read(request)

    def test_published_api(self):
        from django.test import override_settings
        from django.db import connections
        from rest_framework.test import APIClient
        from types import SimpleNamespace
        client = APIClient()
        client.force_authenticate(user=SimpleNamespace(is_authenticated=True))
        with override_settings(ENERGY_METADATA_MODE='published', ALLOWED_HOSTS=['testserver']), \
                patch.object(connections['source'], 'cursor', side_effect=AssertionError):
            root = '/api/consumption/'
            base = root+'dashboard/'
            filters = client.get(base+'filters/')
            self.assertEqual(filters.status_code, 200)
            self.assertEqual([r['room'] for r in filters.data['rooms']], ['101','102'])
            detail = client.get(base+'devices/Meter%20A/')
            self.assertEqual(len(detail.data['breakers']), 2)
            self.assertEqual(client.get(root+'analytics/correlation-meters/').data['meters'][0]['label'], 'Meter A')
            with patch('apps.consumption.analytics_views.request_period_comparison', return_value={}) as compare:
                result = client.get(root+'analytics/period-comparison/', dict(room='101',
                    period1_from='2026-10-01', period1_to='2026-10-03',
                    period2_from='2026-10-04', period2_to='2026-10-06'))
                self.assertEqual(result.status_code, 200, result.data)
                self.assertEqual(compare.call_args.args[0]['data_names'], ['Meter A'])
            with psycopg.connect(self.store.dsn) as conn:
                conn.execute("""UPDATE student_schema.electricity_sensor_readings_hourly
                    SET available_energy_kwh=CASE WHEN bucket_start='2026-10-15 00:00+03' THEN 10 ELSE NULL END""")
            rooms = client.get(base+'room-loads/', dict(energy_mode='auto'))
            self.assertEqual([r['available_energy_kwh'] for r in rooms.data], [5,5])
            self.store.query("UPDATE profiles SET active=false")
            self.assertEqual(client.get(base+'filters/').status_code, 503)

    def test_schedule(self):
        with self.assertRaises(ValueError):
            self.api.dispatch('POST', '/jobs', dict(self.params, to='2026-10-17'))
        self.api.dispatch('POST', '/jobs', self.params)
        process_job(self.api, self.store.claim())
        self.assertIsNone(self.store.profile(self.pid)['attempted_until'])
        self.store.enqueue(self.pid, 'scheduled', date(2026,10,15), date(2026,10,16), slot='fixture')
        job = self.store.claim()
        with patch('adapter.sources.staging.load', side_effect=SourceUnavailable('offline')), self.assertRaises(SourceUnavailable):
            process_job(self.api, job)
        self.assertIsNone(self.store.profile(self.pid)['processed_until'])
        process_job(self.api, job)
        p = self.store.profile(self.pid)
        self.assertEqual(p['processed_until'], date(2026,10,16))
        self.assertEqual(p['attempted_until'], p['processed_until'])

    def test_changed_directory(self):
        self.api.dispatch('POST', '/jobs', self.params)
        with psycopg.connect(self.source) as conn:
            conn.execute("CREATE OR REPLACE VIEW site.rooms(room) AS VALUES ('101'), ('102'), ('103')")
        with self.assertRaises(ProfileIncompatible):
            process_job(self.api, self.store.claim())
        self.assertFalse(self.store.profile(self.pid)['validated'])

    def test_changed_schema(self):
        self.api.dispatch('POST', '/jobs', self.params)
        with psycopg.connect(self.source) as conn:
            conn.execute('ALTER VIEW site.samples RENAME COLUMN a TO other')
        with self.assertRaises(ProfileIncompatible):
            process_job(self.api, self.store.claim())
