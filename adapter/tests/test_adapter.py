from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from adapter.mapping import validate_profile, inspect_source, source_cte, column_types
from adapter.model import Settings, plan_window, METRICS
from adapter.runner import refresh, RefreshError, RefreshInterrupted, target_lock, fingerprint
from adapter.service import Controller, process_job, schedule_ranges, connections, directory_alias, build_settings
from adapter.store import Store

PROFILE = json.loads((Path(__file__).parents[1] / 'profiles/paradigm.json').read_text(encoding='utf-8'))


class ModelTests(unittest.TestCase):
    def test_directory_default_and_explicit_choice_are_independent_of_source(self):
        registry = {'paradigm': 'dbname=source', 'directory': 'dbname=metadata'}
        self.assertEqual(directory_alias(PROFILE, registry), 'directory')
        self.assertEqual(directory_alias({**PROFILE, 'directory_connection': 'paradigm'}, registry), 'paradigm')
        self.assertEqual(directory_alias(PROFILE, {'paradigm': 'dbname=source'}), 'paradigm')
        with self.assertRaises(ValueError):
            directory_alias({**PROFILE, 'directory_connection': 'missing'}, registry)
        controller = Controller(None, registry)
        self.assertEqual(controller.dispatch('GET', '/connections', {}), ['paradigm'])
        with self.assertRaises(ValueError):
            controller.dispatch('GET', '/tables?connection=directory', {})
        with self.assertRaises(ValueError):
            controller.dispatch('POST', '/inspect', {'connection': 'directory', 'source_table': 'public.sensor_directory'})

    def test_directory_dsn_is_registered_without_replacing_source(self):
        with patch.dict(os.environ, {'ENERGY_ADAPTER_CONNECTIONS': '{}',
                                    'ENERGY_AGG_SOURCE_DSN': 'dbname=raw user=raw_reader',
                                    'ENERGY_AGG_DIRECTORY_DSN': 'dbname=raw user=directory_reader'}):
            registry = connections()
            self.assertEqual(registry['paradigm'], 'dbname=raw user=raw_reader')
            self.assertEqual(registry['directory'], 'dbname=raw user=directory_reader')
            with patch.dict(os.environ, {'ENERGY_ADAPTER_CONNECTIONS': '{"directory":"dbname=other"}'}):
                with self.assertRaises(ValueError):
                    connections()

    def test_profile_requires_explicit_confirmation(self):
        with self.assertRaises(ValueError):
            validate_profile({**PROFILE, 'confirmed': False})

    def test_measurements_can_be_missing_but_time_and_meter_remain_required(self):
        profile = {**PROFILE, 'columns': {'ts': 'time', 'sensor_name': 'id'}}
        self.assertEqual(validate_profile(profile)['columns'], profile['columns'])
        profile['columns']['pt'] = 'kw'
        self.assertEqual(validate_profile(profile)['columns']['pt'], 'kw')

    def test_units_timezone_and_duplicate_sensor_mapping(self):
        for changes in ({'scales': {'pt': 0}}, {'source_timezone': 'Bad/Zone'},
                        {'sensor_map': {'1': 'a', '2': 'a'}}, {'quality': {'min_coverage': 2}}):
            with self.subTest(changes=changes), self.assertRaises((ValueError, KeyError)):
                validate_profile({**PROFILE, **changes})

    def test_manual_old_and_gap_ranges_are_independent(self):
        settings = Settings('dbname=a', 'dbname=b')
        begin, end = plan_window(settings, datetime(2026, 10, 18, 10, tzinfo=timezone.utc),
                                 date(2026, 10, 15), date(2026, 10, 16), datetime(2026, 9, 1, tzinfo=timezone.utc), True)
        self.assertEqual(begin.date(), date(2026, 10, 15))
        self.assertEqual(end.date(), date(2026, 10, 16))

    def test_unfinished_day_is_excluded(self):
        settings = Settings('dbname=a', 'dbname=b')
        begin, end = plan_window(settings, datetime(2026, 10, 18, 10, tzinfo=timezone.utc),
                                 date(2026, 10, 17), date(2026, 10, 20), None, True)
        self.assertEqual(end.date(), date(2026, 10, 18))
        self.assertEqual(begin.date(), date(2026, 10, 17))

    def test_schedule_yesterday_and_catchup_and_repeat(self):
        profile = {'id': 'p', 'document': PROFILE, 'processed_until': None}
        ranges = list(schedule_ranges(profile, datetime(2026, 10, 17, 21, tzinfo=timezone.utc), 15))
        self.assertEqual(ranges[0][:2], (date(2026, 10, 17), date(2026, 10, 18)))
        self.assertEqual(len(ranges), 1)
        profile['processed_until'] = date(2026, 10, 15)
        ranges = list(schedule_ranges(profile, datetime(2026, 10, 18, tzinfo=timezone.utc), 15))
        self.assertEqual(ranges[0][0], date(2026, 10, 15))
        self.assertEqual(len(ranges), 2)

    def test_daily_midnight_and_repeat_boundary_use_moscow_calendar(self):
        profile = {'id':'p', 'document':PROFILE, 'processed_until':date(2026,11,6),
                   'attempted_until':date(2026,11,6)}
        self.assertEqual(list(schedule_ranges(profile,datetime(2026,11,6,20,59,59,tzinfo=timezone.utc),0)),[])
        midnight=list(schedule_ranges(profile,datetime(2026,11,6,21,tzinfo=timezone.utc),15))
        self.assertEqual(midnight[0][:2],(date(2026,11,6),date(2026,11,7)))
        self.assertEqual(len(midnight),1)
        profile['processed_until']=profile['attempted_until']=date(2026,11,7)
        self.assertEqual(list(schedule_ranges(profile,datetime(2026,11,6,21,14,59,tzinfo=timezone.utc),15)),[])
        repeat=list(schedule_ranges(profile,datetime(2026,11,6,21,15,tzinfo=timezone.utc),15))
        self.assertEqual(repeat[0][:2],(date(2026,11,6),date(2026,11,7)))
        self.assertTrue(repeat[0][2].endswith(':repeat'))


@unittest.skipUnless(os.environ.get('ADAPTER_TEST_ADMIN_DSN'), 'Isolated test PostgreSQL not configured')
class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        admin = os.environ['ADAPTER_TEST_ADMIN_DSN']
        with psycopg.connect(admin, autocommit=True) as conn:
            for name in ('test_adapter_source', 'test_adapter_target'):
                if not conn.execute('SELECT 1 FROM pg_database WHERE datname=%s', (name,)).fetchone():
                    conn.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        cls.source_dsn = make_conninfo(admin, dbname='test_adapter_source')
        cls.target_dsn = make_conninfo(admin, dbname='test_adapter_target')
        with psycopg.connect(cls.source_dsn, autocommit=True) as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS public.customer (
                "время" timestamp, meter_id text, power_kw numeric, voltage numeric);
                CREATE TABLE IF NOT EXISTS public.sensor_directory(sensor_name text);
                TRUNCATE sensor_directory;
                INSERT INTO sensor_directory VALUES('Meter A');''')
        with psycopg.connect(cls.target_dsn, autocommit=True) as conn:
            conn.execute('CREATE SCHEMA IF NOT EXISTS student_schema')
            for table, columns, bucket_type in (
                ('electricity_sensor_readings_hourly', __import__('adapter.model', fromlist=['HOURLY_COLUMNS']).HOURLY_COLUMNS, 'timestamptz'),
                ('electricity_sensor_readings_daily', __import__('adapter.model', fromlist=['DAILY_COLUMNS']).DAILY_COLUMNS, 'date')):
                definitions = [sql.SQL('{} {}').format(sql.Identifier(c), sql.SQL(
                    bucket_type if c == 'bucket_start' else 'text' if c == 'sensor_name' else 'bigint' if c == 'points_count' or c.endswith('_count') else 'numeric')) for c in columns]
                conn.execute(sql.SQL('CREATE TABLE IF NOT EXISTS student_schema.{} ({}, PRIMARY KEY(bucket_start,sensor_name))').format(sql.Identifier(table), sql.SQL(',').join(definitions)))
        from adapter.schema import upgrade_aggregates
        upgrade_aggregates(Settings('', cls.target_dsn))
        cls.store = Store(cls.target_dsn)
        cls.store.install()

    def setUp(self):
        self.profile = validate_profile({**PROFILE, 'source_table': 'public.customer',
            'columns': {'ts': 'время', 'sensor_name': 'meter_id', 'pt': 'power_kw', 'u1': 'voltage'},
            'scales': {'pt': 1000}, 'sensor_map': {'42': 'Meter A'}, 'sample_seconds': 3600})
        self.settings = Settings(self.source_dsn, self.target_dsn, source_table='public.customer',
                                 sample_seconds=Decimal(3600), profile=self.profile)
        with psycopg.connect(self.source_dsn, autocommit=True) as conn:
            conn.execute('TRUNCATE customer')
            conn.execute("TRUNCATE sensor_directory; INSERT INTO sensor_directory VALUES('Meter A')")
            conn.execute("INSERT INTO customer SELECT ts,'42', CASE WHEN EXTRACT(hour FROM ts)<12 THEN 1 ELSE 3 END,230 FROM generate_series(timestamp '2026-10-15 00:00', timestamp '2026-10-15 23:00', interval '1 hour') ts")
        with psycopg.connect(self.target_dsn, autocommit=True) as conn:
            conn.execute('TRUNCATE student_schema.electricity_sensor_readings_hourly,student_schema.electricity_sensor_readings_daily,adapter_control.jobs,adapter_control.profiles CASCADE')
            conn.execute('UPDATE adapter_control.settings SET enabled=false')

    def run_refresh(self, apply=False, **kwargs):
        return refresh(self.settings, start=date(2026, 10, 15), end=date(2026, 10, 16), apply=apply,
                       now=datetime(2026, 10, 18, tzinfo=timezone.utc),
                       allowed_sensors=kwargs.pop('allowed_sensors', {'Meter A'}), **kwargs)

    def totals(self):
        with psycopg.connect(self.target_dsn, row_factory=dict_row) as conn:
            return conn.execute('SELECT COUNT(*) AS rows,SUM(energy_kwh) AS energy FROM student_schema.electricity_sensor_readings_hourly').fetchone()

    def test_dry_run_and_normalization_and_daily_energy(self):
        self.run_refresh()
        self.assertEqual(self.totals()['rows'], 0)
        self.run_refresh(True)
        self.assertEqual(self.totals(), {'rows': 24, 'energy': Decimal(48)})
        with psycopg.connect(self.target_dsn) as conn:
            avg, energy, voltage = conn.execute('SELECT active_power_w_avg,energy_kwh,voltage_avg_v FROM student_schema.electricity_sensor_readings_daily').fetchone()
            self.assertEqual((avg, energy, voltage), (Decimal(2000), Decimal(48), Decimal(230)))

    def test_idempotent_backfill_and_preserves_other_days_checkpoint(self):
        self.run_refresh(True)
        with psycopg.connect(self.target_dsn) as conn:
            conn.execute("INSERT INTO student_schema.electricity_sensor_readings_hourly(bucket_start,sensor_name,points_count,energy_kwh) VALUES('2026-10-20','Later',1,9)")
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory)/'checkpoint.json'
            checkpoint.write_text('old checkpoint unchanged')
            self.run_refresh(True, checkpoint_path=checkpoint)
            self.assertEqual(checkpoint.read_text(), 'old checkpoint unchanged')
        self.assertEqual(self.totals(), {'rows': 25, 'energy': Decimal(57)})

    def test_empty_and_partial_source_replace_target_with_available_data(self):
        self.run_refresh(True)
        with psycopg.connect(self.source_dsn) as conn:
            conn.execute("DELETE FROM customer WHERE время >= '2026-10-15 10:00'")
        self.run_refresh(True)
        self.assertEqual(self.totals()['energy'], 10)
        with psycopg.connect(self.source_dsn) as conn:
            conn.execute('TRUNCATE customer')
        self.run_refresh(True)
        self.assertEqual(self.totals()['rows'], 24)
        self.assertIsNone(self.totals()['energy'])

    def test_duplicates_are_combined_but_unknown_sensors_fail(self):
        with psycopg.connect(self.source_dsn) as conn:
            conn.execute('INSERT INTO customer SELECT * FROM customer LIMIT 1')
        self.run_refresh(True)
        self.assertEqual(self.totals()['energy'], 48)
        with psycopg.connect(self.source_dsn) as conn:
            conn.execute("UPDATE customer SET meter_id='unknown'")
        with self.assertRaises(RefreshError):
            self.run_refresh(True)
        self.assertEqual(self.totals()['energy'], 48)

    def test_atomic_pair_rollback(self):
        self.run_refresh(True)
        with psycopg.connect(self.target_dsn) as conn:
            conn.execute('ALTER TABLE student_schema.electricity_sensor_readings_daily ADD CONSTRAINT force_failure CHECK(energy_kwh < 0) NOT VALID')
        try:
            with self.assertRaises(RefreshError):
                self.run_refresh(True)
            self.assertEqual(self.totals()['energy'], 48)
        finally:
            with psycopg.connect(self.target_dsn) as conn:
                conn.execute('ALTER TABLE student_schema.electricity_sensor_readings_daily DROP CONSTRAINT force_failure')

    def test_parallel_target_lock(self):
        with psycopg.connect(self.target_dsn, autocommit=True, row_factory=dict_row) as conn:
            with target_lock(conn, self.settings):
                with self.assertRaises(RefreshError):
                    self.run_refresh(True)

    def test_source_is_read_only_and_shutdown_does_not_write(self):
        with patch('adapter.runner.hourly_query', return_value=sql.SQL('DELETE FROM public.customer RETURNING *')):
            with self.assertRaises(psycopg.errors.ReadOnlySqlTransaction):
                self.run_refresh(True)
        with psycopg.connect(self.source_dsn) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM customer').fetchone()[0], 24)
        with self.assertRaises(RefreshInterrupted):
            self.run_refresh(True, stop_requested=lambda: True)
        self.assertEqual(self.totals()['rows'], 0)

    def test_null_energy_remains_null_in_daily_aggregate(self):
        self.profile['quality']['min_coverage'] = 0
        with psycopg.connect(self.source_dsn) as conn:
            conn.execute("UPDATE customer SET power_kw=NULL WHERE время='2026-10-15 00:00'")
        self.run_refresh(True)
        with psycopg.connect(self.target_dsn) as conn:
            self.assertIsNone(conn.execute('SELECT energy_kwh FROM student_schema.electricity_sensor_readings_daily').fetchone()[0])

    def add_meter_without_power(self, value=None):
        self.profile['sensor_map']['43'] = 'Meter B'
        with psycopg.connect(self.source_dsn) as conn:
            conn.execute("INSERT INTO customer SELECT время,'43',%s,voltage FROM customer WHERE meter_id='42'", (value,))
            conn.execute("INSERT INTO sensor_directory VALUES('Meter B')")

    def test_missing_power_warns_and_preserves_other_metrics_and_valid_energy(self):
        self.add_meter_without_power()
        preview = self.run_refresh(allowed_sensors={'Meter A', 'Meter B'})
        quality = next(event for event in preview if event['event'] == 'quality')
        self.assertEqual(quality['errors'], [])
        self.assertEqual(quality['missing_power_sensors'], ['Meter B'])
        self.assertEqual(quality['coverage'], {'Meter A': 1, 'Meter B': 0})
        self.assertIn('NULL', quality['warnings'][0])
        self.assertEqual(self.totals()['rows'], 0)
        for _ in range(2):
            self.run_refresh(True, allowed_sensors={'Meter A', 'Meter B'})
        self.assertEqual(self.totals(), {'rows': 48, 'energy': Decimal(48)})
        with psycopg.connect(self.target_dsn) as conn:
            missing = conn.execute("""SELECT points_count,active_power_w_avg,active_power_w_max,
                energy_kwh,voltage_avg_v FROM student_schema.electricity_sensor_readings_daily
                WHERE sensor_name='Meter B'""").fetchone()
            self.assertEqual(missing, (24, None, None, None, Decimal(230)))
            self.assertEqual(conn.execute("""SELECT COUNT(*) FROM student_schema.electricity_sensor_readings_hourly
                WHERE sensor_name='Meter B' AND energy_kwh IS NULL AND active_power_w_avg IS NULL
                AND voltage_avg_v=230""").fetchone()[0], 24)
            # A complete total must remain unknown, rather than silently omitting Meter B.
            self.assertIsNone(conn.execute('''SELECT CASE WHEN COUNT(*)=COUNT(energy_kwh)
                THEN SUM(energy_kwh) ELSE NULL END FROM student_schema.electricity_sensor_readings_daily''').fetchone()[0])

    def test_real_zero_power_is_valid_and_has_zero_energy(self):
        with psycopg.connect(self.source_dsn) as conn:
            conn.execute('UPDATE customer SET power_kw=0')
        events = self.run_refresh(True)
        quality = next(event for event in events if event['event'] == 'quality')
        self.assertEqual(quality['warnings'], [])
        self.assertEqual(quality['missing_power_sensors'], [])
        self.assertEqual(quality['coverage'], {'Meter A': 1})
        self.assertEqual(self.totals(), {'rows': 24, 'energy': Decimal(0)})

    def test_no_valid_power_anywhere_writes_null_and_available_other_metrics(self):
        self.run_refresh(True)
        with psycopg.connect(self.source_dsn) as conn:
            conn.execute('UPDATE customer SET power_kw=NULL')
        self.run_refresh(True)
        self.assertEqual(self.totals(), {'rows': 24, 'energy': None})

    def test_partial_power_loss_writes_both_meters(self):
        self.run_refresh(True)
        self.add_meter_without_power()
        with psycopg.connect(self.source_dsn) as conn:
            conn.execute("UPDATE customer SET power_kw=NULL WHERE meter_id='42' AND время>='2026-10-15 02:00'")
        self.run_refresh(True, allowed_sensors={'Meter A', 'Meter B'})
        self.assertEqual(self.totals(), {'rows': 48, 'energy': Decimal(2)})

    def test_nonfinite_power_warns_without_writing_nonfinite_aggregates(self):
        self.add_meter_without_power(Decimal('NaN'))
        events = self.run_refresh(True, allowed_sensors={'Meter A', 'Meter B'})
        self.assertEqual(next(e for e in events if e['event'] == 'quality')['missing_power_sensors'], ['Meter B'])
        with psycopg.connect(self.target_dsn) as conn:
            self.assertIsNone(conn.execute("SELECT energy_kwh FROM student_schema.electricity_sensor_readings_daily WHERE sensor_name='Meter B'").fetchone()[0])

    def test_preview_with_warning_can_be_applied_through_service(self):
        self.add_meter_without_power()
        controller = self.controller()
        with patch.dict(os.environ, {'ENERGY_AGG_TARGET_DSN': self.target_dsn}):
            profile = controller.dispatch('POST', '/profiles', self.profile)
            request = {'profile_id': profile['id'], 'from': '2026-10-15', 'to': '2026-10-16'}
            preview = controller.dispatch('POST', '/jobs', request)
            process_job(controller, preview)
            self.assertTrue(self.store.profile(profile['id'])['validated'])
            self.assertTrue(next(e for e in self.store.job(preview['id'])['events'] if e['event'] == 'quality')['warnings'])
            self.store.query("UPDATE adapter_control.jobs SET status='succeeded' WHERE id=%s", (preview['id'],))
            apply = controller.dispatch('POST', '/jobs', {**request, 'kind': 'apply', 'preview_id': preview['id']})
            process_job(controller, apply)
            self.assertEqual(self.totals(), {'rows': 48, 'energy': Decimal(48)})

    def test_inspection_and_schema_change(self):
        with psycopg.connect(self.source_dsn, row_factory=dict_row) as conn:
            report = inspect_source(conn, 'public.customer')
            self.assertEqual(report['suggestions']['ts']['column'], 'время')
            self.assertEqual(report['suggestions']['sensor_name']['column'], 'meter_id')
            self.assertEqual(len(report['sample']), 5)
            with self.assertRaises(ValueError):
                source_cte(self.profile, {'время': 'timestamp'})

    def test_inspection_samples_indexed_timestamps_without_hardcoded_column_names(self):
        with psycopg.connect(self.source_dsn, row_factory=dict_row) as conn:
            conn.execute('CREATE INDEX test_customer_time_idx ON public.customer ("время")')
            try:
                report = inspect_source(conn, 'public.customer')
                self.assertEqual([row['время'].hour for row in report['sample']], [23, 22, 21, 20, 19])
            finally:
                conn.execute('DROP INDEX test_customer_time_idx')

    def test_inspection_without_timestamp(self):
        with psycopg.connect(self.source_dsn, row_factory=dict_row) as conn:
            report = inspect_source(conn, 'public.sensor_directory')
            self.assertIsNone(report['suggestions']['ts']['column'])
            self.assertEqual(report['sample'], [{'sensor_name': 'Meter A'}])

    def test_column_types_do_not_read_samples_when_source_rows_are_locked(self):
        with psycopg.connect(self.source_dsn) as blocker:
            blocker.execute('LOCK TABLE public.customer IN ACCESS EXCLUSIVE MODE')
            with psycopg.connect(self.source_dsn, row_factory=dict_row) as conn:
                conn.execute("SET statement_timeout='1s'")
                types = column_types(conn, self.profile)
                self.assertEqual(types['время'], 'timestamp')
                self.assertEqual(types['power_kw'], 'numeric')

    def controller(self):
        return Controller(self.store, {'paradigm': self.source_dsn})

    def approve_and_activate(self, controller, document, begin, end):
        profile = controller.dispatch('POST', '/profiles', document)
        preview = self.store.enqueue(profile['id'], 'preview', begin, end)
        process_job(controller, preview)
        self.assertEqual(self.store.job(preview['id'])['status'], 'succeeded')
        return controller.dispatch('POST', f"/profiles/{profile['id']}/activate", {})

    def test_compact_list_preserves_summary_and_warning_order(self):
        controller = self.controller()
        self.store.query("INSERT INTO profiles(id, document) VALUES ('p','{}')")
        job = self.store.enqueue('p', 'preview')
        for event in [{'event': 'day'}, {'event': 'day_skipped', 'date': '2026-10-12', 'warnings': ['a']},
                      {'event': 'summary', 'completed_days': 35, 'skipped_days': 2, 'warnings': ['b']}]:
            self.store.event(job['id'], event)
        compact, = controller.dispatch('GET', '/jobs?compact=1', {})
        full, = controller.dispatch('GET', '/jobs', {})
        self.assertNotIn('events', compact)
        self.assertEqual(compact['id'], full['id'])
        self.assertEqual((compact['completed_days'], compact['skipped_days']), (35, 2))
        self.assertEqual([w['warnings'] for w in compact['warnings']], [['a'], ['b']])
        self.assertEqual(controller.dispatch('GET', '/jobs/' + job['id'], {}), full)

    def test_control_workflow_preview_apply_activate_and_progress(self):
        controller = self.controller()
        with patch.dict(os.environ, {'ENERGY_AGG_TARGET_DSN': self.target_dsn}):
            profile = controller.dispatch('POST', '/profiles', self.profile)
            request = {'profile_id': profile['id'], 'from': '2026-10-15', 'to': '2026-10-16'}
            with self.assertRaises(ValueError):
                controller.dispatch('POST', '/jobs', {**request, 'kind': 'apply'})
            preview = controller.dispatch('POST', '/jobs', request)
            process_job(controller, preview)
            self.store.query("UPDATE adapter_control.jobs SET status='succeeded' WHERE id=%s", (preview['id'],))
            apply = controller.dispatch('POST', '/jobs', {**request, 'kind': 'apply', 'preview_id': preview['id']})
            process_job(controller, apply)
            self.assertEqual(self.totals()['energy'], 48)
            self.assertIsNone(self.store.profile(profile['id'])['processed_until'])
            controller.dispatch('POST', f"/profiles/{profile['id']}/activate", {})
            self.assertTrue(self.store.profile(profile['id'])['active'])
            auto = self.store.enqueue(profile['id'], 'scheduled', date(2026, 10, 15), date(2026, 10, 16))
            process_job(controller, auto)
            self.assertEqual(self.store.profile(profile['id'])['processed_until'], date(2026, 10, 16))
            with patch.dict(os.environ, {'ENERGY_AGG_TARGET_DSN': 'dbname=unavailable'}):
                with self.assertRaises(ValueError):
                    process_job(controller, apply)
            self.assertEqual(self.totals()['energy'], 48)

    def test_job_event_order_and_deduplication(self):
        from psycopg.types.json import Jsonb
        profile = self.store.query('INSERT INTO adapter_control.profiles(id,document) VALUES(%s,%s) RETURNING *', ('test', Jsonb(self.profile)), one=True)
        job = self.store.enqueue(profile['id'], 'scheduled', slot='daily')
        self.assertIsNone(self.store.enqueue(profile['id'], 'scheduled', slot='daily'))
        self.store.event(job['id'], {'event': 'first'})
        self.store.event(job['id'], {'event': 'second'})
        self.assertEqual([e['event'] for e in self.store.job(job['id'])['events']], ['first', 'second'])

    def test_worker_writes_two_successive_moscow_days_once(self):
        from adapter.completeness import resolve_profile
        from adapter.live import live_hours
        from adapter.notification_data import profile_settings
        from adapter.service import worker
        controller=self.controller()
        with psycopg.connect(self.source_dsn) as conn:
            conn.execute('''INSERT INTO customer SELECT "время"+interval '1 day',meter_id,power_kw,voltage
                FROM customer WHERE "время">='2026-10-15' AND "время"<'2026-10-16' ''')
            conn.execute('''INSERT INTO customer SELECT "время"+interval '2 days',meter_id,power_kw,voltage
                FROM customer WHERE "время">='2026-10-15' AND "время"<'2026-10-16' ''')
        class Clock(datetime):
            current=datetime(2026,10,16,20,59,59,tzinfo=timezone.utc)
            @classmethod
            def now(cls,tz=None):
                return cls.current.astimezone(tz or timezone.utc)
        class Stop:
            stopped=False
            waits=0
            calls=0
            def is_set(self):
                self.calls+=1
                if self.calls>100:
                    raise AssertionError('Worker did not finish the simulated schedule')
                return self.stopped
            def wait(self,timeout):
                self.waits+=1
                if self.waits==1: Clock.current=datetime(2026,10,16,21,tzinfo=timezone.utc)
                elif self.waits==2: Clock.current=datetime(2026,10,17,21,tzinfo=timezone.utc)
                else: self.stopped=True
                return self.stopped
        with patch.dict(os.environ,{'ENERGY_AGG_TARGET_DSN':self.target_dsn}):
            profile = IntegrationTests.approve_and_activate(
                self, controller, self.profile, date(2026, 10, 15), date(2026, 10, 16))
            self.store.query('UPDATE profiles SET processed_until=%s,attempted_until=%s WHERE id=%s',
                             (date(2026,10,16),date(2026,10,16),profile['id']))
            controller.dispatch('POST', '/schedule', {'enabled': True, 'repeat_minutes': 0})
            future = self.store.enqueue(profile['id'], 'preview', date(2026, 10, 16), date(2026, 10, 17))
            unavailable = self.store.enqueue(profile['id'], 'preview', date(2026, 10, 15), date(2026, 10, 16))
            interrupted = self.store.enqueue(profile['id'], 'preview', date(2026, 10, 15), date(2026, 10, 16))
            self.store.query("UPDATE jobs SET status='running', attempts=1 WHERE id=%s", (interrupted['id'],))
            self.store.event(interrupted['id'], {'event': 'plan', 'algorithm_version': 2,
                                                 'to_exclusive': '2026-10-15T00:00:00+03:00'})
            self.store.event(interrupted['id'], {'event': 'schema', 'signature': 'obsolete',
                                                 'directory_signature': 'obsolete'})
            self.assertTrue(self.store.profile(profile['id'])['validated'])
            checked_previews = []

            def verify_approval(*args):
                job = args[1]
                try:
                    if job['id'] == unavailable['id']:
                        with patch('adapter.service.directory_names',
                                   side_effect=psycopg.OperationalError('simulated source disconnect')):
                            return process_job(*args)
                    return process_job(*args)
                finally:
                    if job['kind'] == 'preview':
                        self.assertTrue(self.store.profile(profile['id'])['validated'])
                        self.assertEqual(resolve_profile(controller)[3], profile['id'])
                        self.assertEqual(profile_settings(controller)[1], profile['signature'])
                        live = live_hours(controller, datetime(2026, 10, 16, 21, tzinfo=timezone.utc))
                        self.assertEqual(live['profile_id'], profile['id'])
                        checked_previews.append(job['id'])

            with patch('adapter.service.datetime', Clock), \
                    patch('adapter.service.process_job', side_effect=verify_approval):
                worker(controller, Stop())
            queued_apply = controller.dispatch('POST', '/jobs', {
                'kind': 'apply', 'profile_id': profile['id'], 'preview_id': interrupted['id'],
                'from': '2026-10-15', 'to': '2026-10-16',
            })
            self.assertEqual(queued_apply['status'], 'queued')
        failed = self.store.job(future['id'])
        self.assertEqual(failed['status'], 'failed')
        self.assertIn('нет завершённых суток', failed['error'])
        self.assertEqual(self.store.job(unavailable['id'])['status'], 'failed')
        self.assertEqual((self.store.job(interrupted['id'])['status'],
                          self.store.job(interrupted['id'])['attempts']), ('succeeded', 2))
        self.assertEqual(checked_previews, [future['id'], unavailable['id'], interrupted['id']])
        jobs=self.store.query("SELECT status,date_from,date_to,slot FROM jobs WHERE kind='scheduled' ORDER BY date_from")
        self.assertEqual([(j['date_from'],j['date_to'],j['status']) for j in jobs],
                         [(date(2026,10,16),date(2026,10,17),'succeeded'),
                          (date(2026,10,17),date(2026,10,18),'succeeded')])
        self.assertEqual(len({j['slot'] for j in jobs}),2)
        current=self.store.profile(profile['id'])
        self.assertEqual(current['processed_until'],date(2026,10,18))
        self.assertEqual(current['attempted_until'],date(2026,10,18))
        with psycopg.connect(self.target_dsn) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*),SUM(energy_kwh) FROM student_schema.electricity_sensor_readings_daily').fetchone(),(2,Decimal(96)))

    def test_worker_retries_source_disconnect_without_losing_aggregates_or_progress(self):
        from adapter.service import worker
        controller=self.controller()
        with patch.dict(os.environ,{'ENERGY_AGG_TARGET_DSN':self.target_dsn}):
            profile=controller.dispatch('POST','/profiles',self.profile)
            preview=self.store.enqueue(profile['id'],'preview',date(2026,10,15),date(2026,10,16))
            process_job(controller,preview)
            self.store.query("UPDATE jobs SET status='succeeded' WHERE id=%s",(preview['id'],))
            apply=self.store.enqueue(profile['id'],'apply',date(2026,10,15),date(2026,10,16),preview_id=preview['id'])
            process_job(controller,apply)
            self.store.query("UPDATE jobs SET status='succeeded' WHERE id=%s",(apply['id'],))
            controller.dispatch('POST',f"/profiles/{profile['id']}/activate",{})
            job=self.store.enqueue(profile['id'],'scheduled',date(2026,10,15),date(2026,10,16),slot='retry-source-test')
            owner=self
            class Stop:
                stopped=False
                waits=0
                def is_set(self): return self.stopped
                def wait(self,timeout):
                    self.waits+=1
                    if self.waits==1:
                        queued=owner.store.query('SELECT *,available_at>now()+interval \'4 minutes\' AS delayed FROM jobs WHERE id=%s',
                                                 (job['id'],),one=True)
                        owner.assertEqual((queued['status'],queued['attempts']),('queued',1))
                        owner.assertTrue(queued['delayed'])
                        owner.assertEqual(owner.totals(),{'rows':24,'energy':Decimal(48)})
                        state=owner.store.profile(profile['id'])
                        owner.assertIsNone(state['processed_until'])
                        owner.assertIsNone(state['attempted_until'])
                        owner.store.query('UPDATE jobs SET available_at=now() WHERE id=%s',(job['id'],))
                    else: self.stopped=True
                    return self.stopped
            attempts=[]
            def disconnect_once(*args):
                attempts.append(args[1]['attempts'])
                if len(attempts)==1: raise psycopg.OperationalError('simulated source tunnel disconnect')
                return process_job(*args)
            with patch('adapter.service.process_job',side_effect=disconnect_once):
                worker(controller,Stop())
        current=self.store.job(job['id'])
        self.assertEqual(attempts,[1,2])
        self.assertEqual((current['status'],current['attempts']),('succeeded',2))
        self.assertEqual(self.totals(),{'rows':24,'energy':Decimal(48)})
        self.assertEqual(self.store.profile(profile['id'])['processed_until'],date(2026,10,16))

    def test_commit_before_control_failure_can_be_retried(self):
        controller = self.controller()
        with patch.dict(os.environ, {'ENERGY_AGG_TARGET_DSN': self.target_dsn}):
            profile = self.approve_and_activate(controller, self.profile, date(2026, 10, 15), date(2026, 10, 16))
            job = self.store.enqueue(profile['id'], 'scheduled', date(2026, 10, 15), date(2026, 10, 16))
            with patch.object(self.store, 'record_day', side_effect=psycopg.OperationalError('simulated control disconnect')):
                with self.assertRaises(psycopg.OperationalError):
                    process_job(controller, job)
            self.assertEqual(self.totals(), {'rows': 24, 'energy': Decimal(48)})
            self.assertIsNone(self.store.profile(profile['id'])['processed_until'])
            process_job(controller, job)
            self.assertEqual(self.totals()['rows'], 24)
            self.assertEqual(self.store.profile(profile['id'])['processed_until'], date(2026, 10, 16))

    def test_repeat_cannot_skip_a_failed_earlier_day(self):
        controller = self.controller()
        with patch.dict(os.environ, {'ENERGY_AGG_TARGET_DSN': self.target_dsn}):
            profile = self.approve_and_activate(controller, self.profile, date(2026, 10, 15), date(2026, 10, 16))
            self.store.query('UPDATE adapter_control.profiles SET processed_until=%s WHERE id=%s',
                             (date(2026, 10, 14), profile['id']))
            repeat = self.store.enqueue(profile['id'], 'scheduled', date(2026, 10, 15), date(2026, 10, 16), slot='repeat')
            process_job(controller, repeat)
            self.assertEqual(self.totals()['rows'], 24)
            self.assertEqual(self.store.profile(profile['id'])['processed_until'], date(2026, 10, 14))

    def test_separate_directory_reader_with_real_restricted_roles(self):
        raw_role, metadata_role = 'adapter_test_raw_reader', 'adapter_test_directory_reader'
        with psycopg.connect(self.source_dsn, autocommit=True) as conn:
            for role in (raw_role, metadata_role):
                if not conn.execute('SELECT 1 FROM pg_roles WHERE rolname=%s', (role,)).fetchone():
                    conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD 'test-only-reader'").format(sql.Identifier(role)))
                conn.execute(sql.SQL('GRANT USAGE ON SCHEMA public TO {}').format(sql.Identifier(role)))
            conn.execute(sql.SQL('GRANT SELECT ON public.customer TO {}').format(sql.Identifier(raw_role)))
            conn.execute(sql.SQL('GRANT SELECT ON public.sensor_directory TO {}').format(sql.Identifier(metadata_role)))
        raw_dsn = make_conninfo(self.source_dsn, user=raw_role, password='test-only-reader')
        directory_dsn = make_conninfo(self.source_dsn, user=metadata_role, password='test-only-reader')
        with psycopg.connect(raw_dsn) as conn:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                conn.execute('SELECT * FROM public.sensor_directory')
        with patch.dict(os.environ, {'ENERGY_AGG_TARGET_DSN': self.target_dsn}):
            controller = Controller(self.store, {'paradigm': raw_dsn, 'directory': directory_dsn})
            profile = controller.dispatch('POST', '/profiles', self.profile)
            stored_signature = self.store.profile(profile['id'])['signature']
            # An already saved source-only profile remains valid when a metadata reader is added.
            self.assertEqual(stored_signature, fingerprint(build_settings(self.profile, {'paradigm': raw_dsn})))
            preview = self.store.enqueue(profile['id'], 'preview', date(2026, 10, 15), date(2026, 10, 16))
            process_job(controller, preview)
            self.assertTrue(self.store.profile(profile['id'])['validated'])
            self.assertEqual(self.totals()['rows'], 0)
            self.store.query("UPDATE adapter_control.jobs SET status='succeeded' WHERE id=%s", (preview['id'],))
            apply = self.store.enqueue(profile['id'], 'apply', date(2026, 10, 15), date(2026, 10, 16), preview_id=preview['id'])
            process_job(controller, apply)
            self.assertEqual(self.totals(), {'rows': 24, 'energy': Decimal(48)})
            with psycopg.connect(directory_dsn) as conn:
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    conn.execute('SELECT * FROM public.customer')
