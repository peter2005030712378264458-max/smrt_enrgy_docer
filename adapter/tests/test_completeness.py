from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from adapter.availability import ZONE
from adapter.completeness import Calendar, CalendarReader, dates, parse_parameters, read_year, year_bounds
from adapter.completeness_cache import DailyCache


NOW = datetime(2026, 11, 5, 12, tzinfo=ZONE)
DAY = date(2026, 11, 4)


class CalculationTests(unittest.TestCase):
    def calendar(self, counts=(200, 50, 0)):
        devices = [dict(id=i, sensor_name=str(i), model_id=i, kind='electricity') for i in range(len(counts))]
        calendar = Calendar(2026, devices, NOW)
        for day in dates(DAY-timedelta(days=30), DAY):
            calendar.accept(day, [dict(sensor_name=str(i), valid=100, records=100, cadence=5)
                                  for i in range(len(counts))], NOW)
        calendar.accept(DAY, [dict(sensor_name=str(i), valid=n, records=n, cadence=5)
                              for i, n in enumerate(counts)], NOW)
        return calendar

    def test_equal_device_weights_and_cap_before_average(self):
        row = self.calendar().day(DAY)
        self.assertEqual(row['completeness_percent'], 50)
        self.assertEqual(row['evaluated_meters'], 3)
        self.assertEqual(row['state'], 'known')

    def test_unknown_reference_is_excluded_but_confirmed_silence_is_zero(self):
        calendar = self.calendar((100, 0, 10))
        for day in dates(DAY-timedelta(days=30), DAY):
            calendar.statistics['2'].pop(day)
        row = calendar.day(DAY)
        self.assertEqual(row['completeness_percent'], 50)
        self.assertEqual(row['evaluated_meters'], 2)
        self.assertEqual(row['unknown_meters'], 1)
        self.assertEqual(row['limitations'], {'reference_unavailable': 1})

    def test_unread_history_is_not_a_zero_in_median(self):
        calendar = self.calendar((100, 0))
        calendar.checked.pop(DAY-timedelta(days=1))
        row = calendar.day(DAY)
        self.assertEqual(row['completeness_percent'], 0)
        self.assertEqual(row['evaluated_meters'], 1)
        self.assertEqual(row['limitations'], {'history_incomplete': 1})

    def test_empty_success_is_distinct_from_failed_read(self):
        calendar = self.calendar((0, 0))
        self.assertEqual(calendar.day(DAY)['completeness_percent'], 0)
        calendar = self.calendar((0, 0))
        calendar.checked.pop(DAY)
        calendar.failed.add(DAY)
        row = calendar.day(DAY, pending=True)
        self.assertIsNone(row['completeness_percent'])
        self.assertEqual(row['state'], 'unknown')

    def test_no_unknowns_are_reported_as_full_coverage(self):
        calendar = self.calendar((100,))
        calendar.checked.clear()
        row = calendar.day(DAY)
        self.assertIsNone(row['completeness_percent'])
        self.assertEqual(row['evaluated_meters'], 0)

    def test_refreshed_empty_day_removes_old_values_and_recomputes_dependents(self):
        calendar = self.calendar((50,))
        self.assertEqual(calendar.day(DAY)['completeness_percent'],50)
        for day in dates(DAY-timedelta(days=30),DAY):
            calendar.accept(day,[dict(sensor_name='0',valid=50,records=50,cadence=5)],NOW)
        self.assertEqual(calendar.day(DAY)['completeness_percent'],100)
        calendar.accept(DAY,[],NOW)
        self.assertEqual(calendar.day(DAY)['completeness_percent'],0)

    def test_old_result_is_identified_and_not_replaced_with_zero(self):
        calendar = self.calendar((50,))
        calendar.accept(DAY,[dict(sensor_name='0',valid=50,records=50,cadence=5)],NOW,stale=True)
        self.assertEqual(calendar.day(DAY)['completeness_percent'],50)
        self.assertTrue(calendar.day(DAY)['is_stale'])
        calendar.accept(DAY,[dict(sensor_name='0',valid=100,records=100,cadence=5)],NOW)
        self.assertEqual(calendar.day(DAY)['completeness_percent'],100)
        self.assertFalse(calendar.day(DAY).get('is_stale',False))

    def test_each_day_uses_own_prior_history_and_not_future(self):
        calendar = self.calendar((50,))
        calendar.statistics['0'][DAY+timedelta(days=1)] = dict(valid=100000, records=100000)
        self.assertEqual(calendar.day(DAY)['completeness_percent'], 50)
        calendar.accept(DAY+timedelta(days=1), [], NOW)
        self.assertEqual(calendar.day(DAY+timedelta(days=1))['state'], 'unfinished')

    def test_calendar_boundaries_moscow_leap_and_size(self):
        calendar = Calendar(2024, [], NOW)
        report = calendar.report()
        self.assertEqual(len(report['days']), 366)
        self.assertEqual(report['days'][59]['date'], '2024-02-29')
        self.assertEqual(report['days'][-1]['date'], '2024-12-31')
        self.assertEqual(report['state'], 'ready')
        self.assertLess(len(json.dumps(report).encode()), 256*1024)
        self.assertEqual(year_bounds(2026, datetime.fromisoformat('2026-11-04T22:00:00+00:00'))[3], date(2026, 11, 5))
        self.assertEqual(len(dates(date(2024, 1, 1)-timedelta(days=30), date(2025, 1, 1))), 396)

    def test_parameters_reject_unknown_duplicate_and_unsafe_values(self):
        self.assertEqual(parse_parameters({'year':['2026'], 'refresh':['1']}, NOW), (2026, True))
        for parameters in ({'year':['2027']}, {'year':['1']}, {'year':['2026','2025']},
                           {'year':['']}, {'year':['٢٠٢٦']}, {'sql':['anything']}, {'refresh':['yes']}):
            with self.subTest(parameters=parameters), self.assertRaises(ValueError):
                parse_parameters(parameters, NOW)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'stats.sqlite3'

    def test_persists_empty_success_and_time_not_errors_or_credentials(self):
        cache = DailyCache(self.path)
        cache.put('hashed-context', DAY, [], NOW)
        reopened = DailyCache(self.path)
        self.assertEqual(reopened.get('hashed-context', DAY, DAY+timedelta(days=1), now=NOW), ([], NOW))
        self.assertIsNone(reopened.get('other-profile', DAY, DAY, now=NOW))

    def test_recent_expiration_and_history_without_automatic_expiration(self):
        cache = DailyCache(self.path)
        cache.put('context', DAY, [], NOW)
        self.assertIsNone(cache.get('context', DAY, DAY+timedelta(days=1), now=NOW+timedelta(minutes=10)))
        self.assertIsNotNone(cache.get('context', DAY, DAY+timedelta(days=10), now=NOW+timedelta(hours=23)))
        self.assertIsNotNone(cache.get('context', DAY, DAY+timedelta(days=10), now=NOW+timedelta(days=60)))
        self.assertIsNotNone(cache.get('context', DAY, DAY+timedelta(days=1), now=NOW+timedelta(hours=1), allow_stale=True))

    def test_snapshot_persists_and_is_scoped_to_profile_and_year(self):
        cache = DailyCache(self.path)
        cache.save_snapshot('profile',2026,{'year':2026,'state':'ready'})
        self.assertEqual(DailyCache(self.path).snapshot('profile',2026)['year'],2026)
        self.assertIsNone(cache.snapshot('other-profile',2026))
        self.assertIsNone(cache.snapshot('profile',2025))

    def test_same_context_can_evict_old_year_but_protect_current_pass(self):
        cache = DailyCache(self.path, max_entries=2)
        cache.put('context', DAY-timedelta(days=1), [], NOW-timedelta(seconds=1))
        cache.put('context', DAY, [], NOW)
        cache.protect('context', [DAY, DAY+timedelta(days=1)])
        cache.put('context', DAY+timedelta(days=1), [], NOW)
        self.assertIsNone(cache.get('context', DAY-timedelta(days=1), DAY, now=NOW))
        self.assertIsNotNone(cache.get('context', DAY, DAY, now=NOW))

    def test_byte_limit_and_corrupted_file_are_explicit(self):
        cache = DailyCache(self.path, max_bytes=2)
        with self.assertRaises(ValueError):
            cache.put('context', DAY, [{'valid':1}], NOW)
        self.path.write_bytes(b'not sqlite')
        with self.assertRaises(Exception):
            DailyCache(self.path)


class ReaderTests(unittest.TestCase):
    def test_unknown_baseline_does_not_expire_a_complete_snapshot_every_30_seconds(self):
        calls=[]
        def read(controller,year,publish,now=None):
            calls.append(year)
            return dict(state='partial',year=year,days=[dict(date=DAY.isoformat(),state='partial',
                completeness_percent=0,evaluated_meters=1,unknown_meters=1,
                limitations={'reference_unavailable':1})])
        reader=CalendarReader(read)
        self.addCleanup(reader.pool.shutdown)
        controller=SimpleNamespace(store=SimpleNamespace(schema='test'),registry={})
        reader.get(controller,2026,now=NOW)
        entry=list(reader.entries.values())[0]
        entry['future'].result(timeout=2)
        entry['completed']-=31
        self.assertEqual(reader.get(controller,2026,now=NOW)['state'],'partial')
        self.assertEqual(calls,[2026])

    def test_first_manual_history_refresh_is_not_lost_after_normal_load(self):
        calls=[]
        def read(controller,year,publish,now=None):
            calls.append(year)
            return dict(state='ready',year=year,days=[])
        reader=CalendarReader(read)
        self.addCleanup(reader.pool.shutdown)
        controller=SimpleNamespace(store=SimpleNamespace(schema='test'),registry={})
        reader.get(controller,2026,now=NOW)
        list(reader.entries.values())[0]['future'].result(timeout=2)
        reader.get(controller,2026,refresh=True,now=NOW)
        list(reader.entries.values())[0]['future'].result(timeout=2)
        self.assertEqual(calls,[2026,2026])
        reader.get(controller,2026,refresh=True,now=NOW)
        self.assertEqual(calls,[2026,2026])

    def test_persisted_snapshot_is_visible_while_source_is_unavailable(self):
        import psycopg
        entered, release = threading.Event(), threading.Event()
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'snapshot.sqlite3'
            report={'year':2026,'state':'ready','total_meters':1,'days':[
                dict(date=DAY.isoformat(),state='known',completeness_percent=50,
                     evaluated_meters=1,unknown_meters=0,limitations={},data_checked_from=NOW.isoformat())]}
            DailyCache(path).save_snapshot('profile',2026,report)
            def blocked(*args,**kwargs):
                entered.set()
                release.wait(3)
                raise psycopg.OperationalError('source unavailable')
            reader=CalendarReader()
            controller=SimpleNamespace(store=SimpleNamespace(schema='test'),registry={})
            with patch.dict(os.environ,{'ENERGY_COMPLETENESS_CACHE_FILE':str(path)}), \
                    patch('adapter.completeness.resolve_profile',return_value=(None,None,'profile','id','signature')), \
                    patch('adapter.completeness.read_context',side_effect=blocked):
                try:
                    reader.get(controller,2026,now=NOW)
                    self.assertTrue(entered.wait(1))
                    saved=reader.get(controller,2026,now=NOW)
                    self.assertEqual(saved['days'][0]['completeness_percent'],50)
                    self.assertTrue(saved['days'][0]['is_stale'])
                    release.set()
                    list(reader.entries.values())[0]['future'].result(timeout=2)
                    self.assertEqual(reader.get(controller,2026,now=NOW)['state'],'partial')
                    with patch('adapter.completeness.resolve_profile', side_effect=ValueError('blocked profile')):
                        self.assertEqual(reader.get(controller, 2026, now=NOW)['state'], 'error')
                finally:
                    release.set()
                    reader.pool.shutdown()

    def test_maintenance_prepares_current_year_without_writer_jobs(self):
        reader=CalendarReader()
        stop=threading.Event()
        submitted=threading.Event()
        controller=object()
        with patch.object(reader,'get',side_effect=lambda *args:submitted.set()) as get:
            thread=reader.start_maintenance(controller,stop)
            self.assertTrue(submitted.wait(1))
            stop.set()
            thread.join(timeout=1)
            self.assertFalse(thread.is_alive())
            get.assert_called_once_with(controller,datetime.now(ZONE).year)
        reader.pool.shutdown()

    def test_private_route_validates_before_submitting_work(self):
        from adapter.service import Controller
        controller = Controller(SimpleNamespace(schema='test'), {})
        with patch('adapter.completeness.REPORTS.get', return_value={'state':'pending'}) as reader:
            controller.dispatch('GET', '/device-completeness?year=2024', {})
            reader.assert_called_once_with(controller, 2024, refresh=False)
            reader.reset_mock()
            for path in ('?year=2024&year=2023', '?refresh=', '?sql=anything'):
                with self.assertRaises(ValueError):
                    controller.dispatch('GET', '/device-completeness'+path, {})
            reader.assert_not_called()

    def test_completed_cache_is_bounded_and_connection_changes_invalidate(self):
        calls = []
        def read(controller, year, publish, now=None):
            calls.append(year)
            return {'state':'ready','year':year}
        reader = CalendarReader(read)
        self.addCleanup(reader.pool.shutdown)
        controller = SimpleNamespace(store=SimpleNamespace(schema='isolated'), registry={})
        for year in (2026, 2025, 2024):
            reader.get(controller, year, now=NOW)
            list(reader.entries.values())[-1]['future'].result(timeout=2)
        self.assertLessEqual(len(reader.entries), 2)
        controller.registry = {'changed':'connection parameters stay private'}
        reader.get(controller, 2024, now=NOW)
        list(reader.entries.values())[-1]['future'].result(timeout=2)
        self.assertEqual(calls, [2026, 2025, 2024, 2024])

    def test_http_snapshots_are_fast_coalesced_and_separate_from_writer(self):
        entered, release = threading.Event(), threading.Event()
        calls = []

        def read(controller, year, publish, now=None):
            calls.append(year)
            publish({'state':'pending','year':year,'progress':{'checked_days':1}})
            entered.set()
            release.wait(5)
            return {'state':'ready','year':year}

        reader = CalendarReader(read)
        self.addCleanup(lambda: reader.pool.shutdown(wait=True))
        self.addCleanup(release.set)
        controller = SimpleNamespace(store=SimpleNamespace(schema='isolated'), registry={})
        started = time.monotonic()
        self.assertEqual(reader.get(controller, 2026, now=NOW)['state'], 'pending')
        self.assertTrue(entered.wait(1))
        self.assertEqual(reader.get(controller, 2026, now=NOW)['progress']['checked_days'], 1)
        reader.get(controller, 2025, now=NOW)
        self.assertEqual(reader.get(controller, 2024, now=NOW)['state'], 'busy')
        self.assertLess(time.monotonic()-started, 2)
        release.set()
        reader.pool.shutdown(wait=True)
        self.assertEqual(calls, [2026, 2025])
        self.assertEqual(reader.get(controller, 2026, now=NOW)['state'], 'ready')
        self.assertEqual(calls, [2026, 2025])

    def test_worker_failure_returns_error_without_exception_or_secret(self):
        def fail(*args, **kwargs):
            raise ValueError('secret DSN must not escape')
        reader = CalendarReader(fail)
        self.addCleanup(reader.pool.shutdown)
        controller = SimpleNamespace(store=SimpleNamespace(schema='test'), registry={})
        reader.get(controller, 2026, now=NOW)
        reader.pool.shutdown(wait=True)
        result = reader.get(controller, 2026, now=NOW)
        self.assertEqual(result['state'], 'error')
        self.assertNotIn('secret', json.dumps(result))


@unittest.skipUnless(os.environ.get('ADAPTER_TEST_ADMIN_DSN'), 'Isolated PostgreSQL required')
class SQLTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import adapter.tests.test_availability as fixtures
        fixtures.SourceReportTests.setUpClass.__func__(cls)

    def setUp(self):
        import adapter.tests.test_availability as fixtures
        fixtures.SourceReportTests.setUp(self)
        self.controller.store.schema = 'isolated_calendar'
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def postgres_cache(self, **options):
        import psycopg
        from adapter.completeness_postgres import PostgresDailyCache

        def drop():
            with psycopg.connect(self.dsn) as conn:
                conn.execute('DROP SCHEMA IF EXISTS adapter_calendar_cache CASCADE')

        drop()
        self.addCleanup(drop)
        cache = PostgresDailyCache(self.dsn, **options)
        cache.install()
        cache.install()
        return cache

    def test_postgres_cache_reuses_year_without_source_queries_after_reopen(self):
        from adapter.completeness_postgres import PostgresDailyCache

        cache = self.postgres_cache()
        with patch.dict(os.environ, self.environment):
            first = read_year(self.controller, 2026, lambda _: None, now=NOW, cache=cache)
            reopened = PostgresDailyCache(self.dsn)
            second = read_year(self.controller, 2026, lambda _: None, now=NOW, cache=reopened)
        self.assertEqual(second['progress']['queried_days'], 0)
        self.assertEqual(second['progress']['reused_days'], first['progress']['total_days'])
        self.assertEqual(first['days'], second['days'])

        cache.save_snapshot('profile', 2026, first)
        self.assertEqual(reopened.snapshot('profile', 2026), first)
        self.assertIsNone(reopened.snapshot('different-profile', 2026))

    def test_postgres_cache_keeps_newer_rows_and_protects_active_days_at_limit(self):
        cache = self.postgres_cache(max_entries=2)
        yesterday = DAY - timedelta(days=1)
        tomorrow = DAY + timedelta(days=1)
        cache.put('old', yesterday, [], NOW - timedelta(seconds=1))
        rows = [dict(sensor_name='Meter A', valid=2, records=3, last_valid=NOW)]
        cache.put('current', DAY, rows, NOW)
        cache.put('current', DAY, [], NOW - timedelta(minutes=1))
        cache.protect('current', [DAY, tomorrow])
        cache.put('current', tomorrow, [], NOW)
        self.assertEqual(cache.get_days('old', [yesterday]), {})
        self.assertEqual(cache.get_days('current', [DAY, tomorrow]), {DAY: (rows, NOW), tomorrow: ([], NOW)})

        blocked = tomorrow + timedelta(days=1)
        with self.assertRaises(ValueError):
            cache.put('current', blocked, [], NOW)
        self.assertEqual(cache.get_days('current', [blocked]), {})

    def test_electrical_only_dedup_phases_zeros_and_resume_from_disk(self):
        with patch.dict(os.environ, self.environment):
            cache = DailyCache(Path(self.temp.name) / 'stats.sqlite3')
            first = read_year(self.controller, 2026, lambda _: None, now=NOW, cache=cache)
            second = read_year(self.controller, 2026, lambda _: None, now=NOW,
                               cache=DailyCache(cache.path))
        self.assertEqual(first['total_meters'], 4)
        row = next(r for r in first['days'] if r['date'] == DAY.isoformat())
        self.assertEqual(row['evaluated_meters'], 4)
        self.assertAlmostEqual(row['completeness_percent'], 100/3)
        self.assertLessEqual(first['progress']['queried_days'], 396)
        self.assertEqual(second['progress']['queried_days'], 0)
        self.assertEqual(first['days'], second['days'])
        self.assertEqual(next(r for r in first['days'] if r['date']=='2026-01-01')['completeness_percent'], 0)

    def test_directory_change_invalidates_cached_scope(self):
        import psycopg
        from adapter.completeness import read_context
        with patch.dict(os.environ, self.environment):
            first = read_context(self.controller)[3]
            with psycopg.connect(self.dsn) as conn:
                conn.execute("INSERT INTO sensor_directory VALUES(8,'never-sent',1,NULL)")
            second = read_context(self.controller)[3]
        self.assertNotEqual(first, second)

    def test_existing_daily_cache_fingerprint_is_preserved(self):
        import hashlib
        import psycopg
        from adapter.completeness import read_context, ALGORITHM_VERSION
        from adapter.mapping import column_types
        from psycopg.rows import dict_row
        with patch.dict(os.environ,self.environment):
            settings,devices,_,context,_=read_context(self.controller)
            with psycopg.connect(self.dsn,row_factory=dict_row) as conn:
                types=column_types(conn,self.doc)
        original=hashlib.sha256(json.dumps([
            ALGORITHM_VERSION,self.controller.store.schema,str(self.profile['id']),self.profile['signature'],
            settings.profile,settings.source_dsn,self.dsn,types,devices,
        ],sort_keys=True,default=str).encode()).hexdigest()
        self.assertEqual(context,original)

    def test_old_data_changes_only_after_explicit_history_refresh(self):
        import psycopg
        selected='2026-11-01'
        with patch.dict(os.environ,self.environment):
            cache=DailyCache(Path(self.temp.name)/'history.sqlite3')
            first=read_year(self.controller,2026,lambda _:None,now=NOW,cache=cache)
            with psycopg.connect(self.dsn) as conn:
                conn.execute("UPDATE readings SET pt=0 WHERE sensor_name='a' AND ts::date='2026-11-01'")
            regular=read_year(self.controller,2026,lambda _:None,now=NOW,cache=cache)
            forced=read_year(self.controller,2026,lambda _:None,now=NOW,cache=cache,force_history=True)
        row=lambda report:next(d for d in report['days'] if d['date']==selected)
        self.assertEqual(row(first)['completeness_percent'],75)
        self.assertEqual(row(regular)['completeness_percent'],75)
        self.assertEqual(row(forced)['completeness_percent'],50)
        self.assertEqual(regular['progress']['queried_days'],0)
        self.assertGreater(first['progress']['range_verified_days'],0)
        self.assertLess(first['progress']['queried_days'],40)

    def test_empty_source_is_verified_by_bounds_without_daily_scans(self):
        import psycopg
        with psycopg.connect(self.dsn) as conn:
            conn.execute('TRUNCATE readings')
        with patch.dict(os.environ,self.environment):
            result=read_year(self.controller,2026,lambda _:None,now=NOW,
                             cache=DailyCache(Path(self.temp.name)/'empty-source.sqlite3'))
        self.assertEqual(result['progress']['queried_days'],0)
        self.assertEqual(result['progress']['range_verified_days'],result['progress']['total_days'])
        self.assertEqual(result['days'][0]['completeness_percent'],0)

    def test_naive_source_bounds_and_moscow_midnight_use_source_timezone(self):
        import psycopg
        from adapter.mapping import validate_profile
        from adapter.runner import fingerprint
        from adapter.service import build_settings
        with psycopg.connect(self.dsn) as conn:
            conn.execute("ALTER TABLE readings ALTER COLUMN ts TYPE timestamp USING ts AT TIME ZONE 'UTC'")
            conn.execute("INSERT INTO readings(ts,sensor_name,pt) VALUES('2026-11-03 22:00','b',10)")
        self.profile['document']=validate_profile({**self.doc,'source_timezone':'UTC'})
        with patch.dict(os.environ,self.environment):
            self.profile['signature']=fingerprint(build_settings(self.profile['document'],{'paradigm':self.dsn}))
            report=read_year(self.controller,2026,lambda _:None,now=NOW,
                             cache=DailyCache(Path(self.temp.name)/'naive.sqlite3'))
        row=next(d for d in report['days'] if d['date']==DAY.isoformat())
        self.assertAlmostEqual(row['completeness_percent'],125/3)
        self.assertGreater(report['progress']['range_verified_days'],0)

    def test_empty_electrical_directory_does_not_scan_raw_tables(self):
        import psycopg
        with psycopg.connect(self.dsn) as conn:
            conn.execute('DELETE FROM sensor_directory WHERE device_listid=1')
        with patch.dict(os.environ, self.environment), patch('adapter.completeness.column_types') as schema:
            result = read_year(self.controller, 2026, lambda _: None, now=NOW,
                               cache=DailyCache(Path(self.temp.name) / 'empty.sqlite3'))
        schema.assert_not_called()
        self.assertEqual(result['state'], 'ready')
        self.assertEqual(result['total_meters'], 0)
        self.assertEqual(result['progress']['queried_days'], 0)

    def test_budget_exhaustion_does_not_invent_empty_days(self):
        with patch.dict(os.environ, self.environment):
            result = read_year(self.controller, 2026, lambda _: None, now=NOW,
                               cache=DailyCache(Path(self.temp.name) / 'stats.sqlite3'), budget=0)
        self.assertEqual(result['state'], 'partial')
        self.assertEqual(result['progress']['queried_days'], 0)
        self.assertTrue(all(r['completeness_percent'] is None for r in result['days']))
        with patch.dict(os.environ, self.environment):
            stopped = read_year(self.controller, 2026, lambda _: None, now=NOW,
                                cache=DailyCache(Path(self.temp.name) / 'stopped.sqlite3'),
                                stop_requested=lambda: True)
        self.assertEqual(stopped['progress']['queried_days'], 0)

    def test_failed_sql_is_read_only_and_never_becomes_verified_zero(self):
        import psycopg
        from psycopg import sql
        from adapter.completeness import read_context
        with patch.dict(os.environ, self.environment):
            context = list(read_context(self.controller))
            context[2] = sql.SQL('DELETE FROM readings WHERE ts >= %(start)s AND ts < %(end)s RETURNING *')
            with patch('adapter.completeness.read_context', return_value=context), \
                    patch('adapter.completeness.source_bounds',side_effect=psycopg.OperationalError('bounds unavailable')), \
                    self.assertLogs('adapter.completeness'):
                result = read_year(self.controller, 2026, lambda _: None,
                                   now=datetime(2026, 1, 2, tzinfo=ZONE),
                                   cache=DailyCache(Path(self.temp.name) / 'stats.sqlite3'))
        self.assertIsNone(result['days'][0]['completeness_percent'])
        self.assertEqual(result['days'][0]['limitations'], {'source_unavailable':4})
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM readings').fetchone()[0], 279)


@unittest.skipUnless(os.environ.get('ADAPTER_TEST_ADMIN_DSN'), 'Isolated PostgreSQL required')
class WriterIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import adapter.tests.test_adapter as fixtures
        fixtures.IntegrationTests.setUpClass.__func__(cls)

    def setUp(self):
        import adapter.tests.test_adapter as fixtures
        fixtures.IntegrationTests.setUp(self)

    def controller(self):
        from adapter.service import Controller
        return Controller(self.store, {'paradigm':self.source_dsn})

    def test_scheduled_writer_finishes_while_calendar_reader_is_blocked(self):
        import adapter.tests.test_adapter as fixtures
        entered, release = threading.Event(), threading.Event()
        def blocked(controller, year, publish, now=None):
            entered.set()
            release.wait(10)
            return {'state':'ready','year':year}
        reader = CalendarReader(blocked)
        self.addCleanup(reader.pool.shutdown)
        self.addCleanup(release.set)
        reader.get(self.controller(), 2026, now=NOW)
        self.assertTrue(entered.wait(1))
        fixtures.IntegrationTests.test_worker_writes_two_successive_moscow_days_once(self)
        self.assertFalse(release.is_set())

