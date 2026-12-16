from datetime import datetime, timezone, timedelta
from decimal import Decimal
import os
import unittest
import psycopg
from adapter.runner import fingerprint, refresh
from unittest.mock import patch

from adapter.mapping import validate_profile, source_cte
from adapter.model import Settings
from adapter.queries import hourly_query
from adapter.sources import staging
from adapter.tests import source_baseline, test_adapter
from adapter.tests.test_source_profiles import example
from adapter.tests.test_mongo_source import ENTRY
from adapter.sources.mongo import MongoDB


@unittest.skipUnless(os.getenv('TEST_MONGO') == '1', 'Requires isolated sources')
class StageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source_baseline.main()
        cls.target = test_adapter.IntegrationTests.target_dsn
        cls.start = datetime(2026, 10, 14, 21, tzinfo=timezone.utc)
        cls.end = cls.start + timedelta(days=1)

    def settings(self, mode='packets'):
        source = test_adapter.IntegrationTests.source_dsn if mode == 'postgresql' else dict(ENTRY, kind='mongodb')
        profile = validate_profile(example(mode))
        return Settings(source, self.target, profile=profile, source_table=profile['source_table'],
                        sample_seconds=Decimal(3600))

    def test_equivalent_refresh(self):
        expected = None
        for mode in ('postgresql', 'documents', 'packets'):
            s = self.settings(mode)
            reader = staging.provider(s.source_dsn)
            if mode != 'postgresql':
                reader = MongoDB(ENTRY, tls=False)
            with patch.object(staging, 'provider', return_value=reader):
                for _ in range(2):
                    refresh(s, start=datetime(2026,10,15).date(), end=datetime(2026,10,17).date(),
                            now=datetime(2026,10,18,tzinfo=timezone.utc), apply=True, allowed_sensors={'Meter A'})
                    with psycopg.connect(s.target_dsn) as conn:
                        rows = [conn.execute('SELECT * FROM student_schema.electricity_sensor_readings_'+table+
                                             ' ORDER BY bucket_start').fetchall() for table in ('hourly','daily')]
                        self.assertEqual(list(map(len, rows)), [48,2])
                        # The provenance differs by source. Compare every measured
                        # column, including both exact support integrals.
                        self.assertEqual({r[-1] for r in rows[0]}, {fingerprint(s)})
                        rows[0] = [r[:-1] for r in rows[0]]
                        self.assertIsNone(rows[1][-1][-1])
                        self.assertEqual(rows[1][0][-1], Decimal('1.5'))
                        if expected is None:
                            expected = rows
                        self.assertEqual(rows, expected)

    def test_preview_equivalence(self):
        from adapter.notification_data import read_day, ZONE
        from apps.notifications.preview import preview_curve
        day = self.start.astimezone(ZONE).date()
        now = datetime(2026, 10, 15, 2, 45, tzinfo=ZONE)
        results = []
        for mode in ('postgresql', 'documents', 'packets'):
            settings = self.settings(mode)
            reader = staging.provider(settings.source_dsn) if mode=='postgresql' else MongoDB(ENTRY, tls=False)
            with patch.object(staging, 'provider', return_value=reader):
                rows = read_day(settings, ('Meter A',), day, now)
            self.assertEqual(sorted((r['hour'], Decimal(r['covered_seconds'])) for r in rows), [(0,3600),(1,3600)])
            with patch('apps.notifications.quality_data.request_adapter', return_value=(
                    {'state':'ready','rows':rows}, 200)):
                results.append(preview_curve(day, dict(data_mode='available', meters=['Meter A'],
                    day_group='all',mode='live'), Decimal(25), now))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], results[2])

    def test_missing_hour(self):
        s = self.settings()
        for zero in (False, True):
            readings = [dict(ts=self.start+timedelta(hours=h), sensor_name=m, p1=1000, p2=0, p3=0)
                        for m in 'AB' for h in range(24) if m=='A' or h<23]
            if zero:
                readings.append(dict(ts=self.start+timedelta(hours=23), sensor_name='B', p1=0, p2=0, p3=0))
            with patch.object(staging, 'projections') as p:
                p.return_value.__enter__.return_value.return_value = readings
                refresh(s, start=datetime(2026,10,15).date(), end=datetime(2026,10,16).date(),
                        now=datetime(2026,10,18,tzinfo=timezone.utc), apply=True, allowed_sensors={'A','B'})
            with psycopg.connect(s.target_dsn) as conn:
                totals = conn.execute("""SELECT sum(available_energy_kwh),count(energy_kwh)
                    FROM student_schema.electricity_sensor_readings_daily WHERE bucket_start='2026-10-15'""").fetchone()
                self.assertEqual(totals, (47, 2 if zero else 1))

    def test_bounds_cancel_and_limit(self):
        s = self.settings()
        with patch.object(staging, 'provider', return_value=MongoDB(ENTRY, tls=False)):
            with staging.reading(s, self.start, self.end) as conn:
                query = hourly_query(s.source_table, source_cte(s.profile, staging.types_for(s.profile)),
                                     sample_seconds=3600)
                data = conn.execute(query, dict(start=self.start, end=self.end, timezone='Europe/Moscow')).fetchall()
                self.assertEqual(sum(r['points_count'] for r in data), 3)
                with patch.dict(os.environ, ENERGY_ADAPTER_TEMP_MAX_ROWS='1'), self.assertRaises(ValueError):
                    staging.load(conn, s, self.start, self.end)
                with self.assertRaises(InterruptedError):
                    staging.load(conn, s, self.start, self.end, stop=lambda: True)
            self.assertTrue(conn.closed)

    def test_bad_time_outside_sample(self):
        s = self.settings()
        with staging.temporary(s) as conn, patch.object(staging, 'projections') as p:
            p.return_value.__enter__.return_value.return_value = [{'ts': self.end}]*110 + [{'ts': None}]
            with self.assertRaisesRegex(ValueError, 'времени'):
                staging.load(conn, s, self.start, self.end)
