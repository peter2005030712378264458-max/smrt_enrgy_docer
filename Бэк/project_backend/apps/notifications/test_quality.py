from datetime import date,datetime,timedelta,timezone
from decimal import Decimal
import hashlib,json
from unittest.mock import patch
from django.test import SimpleTestCase,TestCase,override_settings
from django.contrib.auth import get_user_model
from django.core import mail
from rest_framework.test import APIClient
from .curve import normalize_rule,evaluate_curve,rule_key
from .models import NotificationPreference,DailyConsumptionReport
from .data_alerts import record_data_problem
from .quality_data import DataPending

DAY=date(2026,11,11)

def rule(**kw):
    return normalize_rule({'data_mode':'available','meters':[str(n) for n in range(10)],'day_group':'all',**kw})

def data(missing=(),seconds=3600):
    return {DAY-timedelta(days=d):{h:{str(n):{'energy':'10','covered_seconds':str(seconds)}
        for n in range(10) if d or str(n) not in missing} for h in range(24)} for d in (0,1,2)}


class QualityMathTests(SimpleTestCase):
    @patch('apps.notifications.quality_data._dates', return_value=[DAY])
    @patch('apps.notifications.quality_data.request_adapter')
    def test_pending_reuses_dates_and_recovers_after_restart(self, adapter, dates):
        from .quality_data import quality_hours
        now = datetime(2026, 11, 15, tzinfo=timezone.utc)
        adapter.return_value = ({'state': 'pending', 'job_id': 'job'}, 200)
        for _ in range(11):
            with self.assertRaises(DataPending):
                quality_hours(DAY, rule(), now)
        dates.assert_called_once()
        self.assertEqual(adapter.call_args.args[2], {'job_id': 'job'})
        adapter.side_effect = [({'state': 'expired'}, 200), ({'state': 'ready', 'rows': [], 'as_of': 'time'}, 200)]
        self.assertEqual(quality_hours(DAY, rule(), now), ({DAY: {}}, 'time'))
        self.assertEqual(dates.call_count, 2)


    def test_nine_compare_same_nine_and_eight_fail(self):
        r=evaluate_curve(DAY,data(['9']),rule(),30)
        self.assertEqual(r['status'],'normal')
        self.assertEqual(r['curve'][0]['actual_kwh'],90)
        self.assertEqual(r['curve'][0]['expected_kwh'],90)
        self.assertEqual(r['curve'][0]['excluded_meters'],['9'])
        self.assertEqual(evaluate_curve(DAY,data(['8','9']),rule(),30)['checked_hours'],0)

    def test_exact_time_boundary_real_zero_and_unknown(self):
        self.assertEqual(evaluate_curve(DAY,data(seconds=3240),rule(),30)['checked_hours'],24)
        self.assertEqual(evaluate_curve(DAY,data(seconds=3239),rule(),30)['checked_hours'],0)
        values=data(seconds=3240)
        for day in values:
            for hour in values[day]:
                for v in values[day][hour].values():v['energy']='0'
        self.assertEqual(evaluate_curve(DAY,values,rule(),30)['status'],'normal')
        values[DAY][0]['0']['energy']=None
        self.assertEqual(evaluate_curve(DAY,values,rule(),30)['curve'][0]['participating_meters'],[str(n) for n in range(1,10)])

    def test_historical_missing_member_rejects_example_not_shrink_subset(self):
        values=data(['9'])
        for d in (1,2):values[DAY-timedelta(days=d)][0].pop('8')
        result=evaluate_curve(DAY,values,rule(),30)
        self.assertIsNone(result['curve'][0]['expected_kwh'])
        self.assertEqual(result['checked_hours'],23)
        self.assertEqual(result['status'],'insufficient')

    def test_different_coverage_is_shown_not_rescaled_or_blocked(self):
        values=data()
        for h in values[DAY]:
            for v in values[DAY][h].values():v.update(energy='9',covered_seconds='3240')
        result=evaluate_curve(DAY,values,rule(),5)
        self.assertEqual(result['status'],'critical')
        p=result['curve'][0]
        self.assertEqual((p['actual_kwh'],p['expected_kwh']),(90,100))
        self.assertEqual(p['coverage_percent']['0'],90)
        self.assertEqual(p['reference_samples'][0]['coverage_percent']['0'],100)
        self.assertIn('пропусками',result['warning'])

    def test_zero_threshold_does_not_make_empty_subset_valid(self):
        self.assertEqual(evaluate_curve(DAY,{},rule(min_time_percent=0,min_meters_percent=0),30)['checked_hours'],0)

    def test_legacy_hash_unchanged_new_meter_order_canonical(self):
        old={k:v for k,v in normalize_rule({}).items() if k not in ('data_mode','meters','min_time_percent','min_meters_percent')}
        expected=hashlib.sha256(json.dumps({'rule':old,'threshold':'3E+1'},sort_keys=True).encode()).hexdigest()
        self.assertEqual(rule_key({},30),expected)
        self.assertEqual(rule_key(rule(meters=['B','A']),30),rule_key(rule(meters=['A','B']),30))

    def test_validation_and_unfinished_hours(self):
        for kw in ({'meters':[]},{'meters':['A','A']},{'min_time_percent':'NaN'},{'min_meters_percent':101}):
            with self.subTest(kw=kw),self.assertRaises(ValueError):rule(**kw)
        result=evaluate_curve(DAY,data(),rule(),30,0)
        self.assertEqual(result['checked_hours'],0)
        self.assertTrue(all(p['reason']=='Час ещё не завершён' for p in result['curve']))


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',EMAIL_HOST='smtp.test',DEFAULT_FROM_EMAIL='energy@example.invalid')
class DataAlertTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_user('quality@example.invalid','test-password')
        self.rule=rule(meters=['A'])
        self.pref=NotificationPreference.objects.create(user=self.user,rule_enabled=True,baseline_config=self.rule)
        self.result={'rule':self.rule,'day':str(DAY),'closed_hours':24,'checked_hours':0,'data_problem':'Недостаточно истории'}
        mail.outbox=[]

    def test_once_per_user_moscow_date_across_rule_changes(self):
        before=datetime(2026,11,11,20,59,tzinfo=timezone.utc)
        record_data_problem(self.pref.pk,self.result,before)
        self.pref.threshold_percent=40;self.pref.save()
        record_data_problem(self.pref.pk,self.result,before)
        self.assertEqual(len(mail.outbox),1)
        self.assertIn('Недостаточно истории',mail.outbox[0].body)
        self.assertNotIn('критическое отклонение',mail.outbox[0].body)
        after=datetime(2026,11,11,21,1,tzinfo=timezone.utc)
        record_data_problem(self.pref.pk,self.result,after)
        self.assertEqual(len(mail.outbox),2)
        self.assertEqual(set(DailyConsumptionReport.objects.values_list('day',flat=True)),{DAY,DAY+timedelta(days=1)})

    def test_partial_comparison_midnight_and_optout_do_not_mail(self):
        now=datetime(2026,11,12,tzinfo=timezone.utc)
        record_data_problem(self.pref.pk,{**self.result,'checked_hours':1},now)
        record_data_problem(self.pref.pk,{**self.result,'closed_hours':0},now)
        self.pref.rule_enabled=False;self.pref.save()
        record_data_problem(self.pref.pk,self.result,now)
        self.assertEqual(len(mail.outbox),0)
        self.assertFalse(DailyConsumptionReport.objects.exists())

    def test_ambiguous_submission_not_retried(self):
        now=datetime(2026,11,12,tzinfo=timezone.utc)
        with patch('django.core.mail.message.EmailMessage.send',side_effect=OSError('disconnect')):
            record_data_problem(self.pref.pk,self.result,now)
        self.assertEqual(DailyConsumptionReport.objects.get().email_status,'unknown')
        record_data_problem(self.pref.pk,self.result,now)
        self.assertEqual(len(mail.outbox),0)


class QualityApiTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_user('quality-api@example.invalid','test-password')
        self.client=APIClient();self.client.force_authenticate(self.user)

    @patch('apps.notifications.quality_data.meter_options',return_value=[{'sensor_name':'A','model':'Meter'}])
    @patch('apps.notifications.views.preview_curve',side_effect=DataPending('Reading'))
    def test_pending_preview_does_not_save_or_mail(self,preview,options):
        response=self.client.post('/api/notifications/preview/',{'day':str(DAY),'baseline':rule(meters=['A'])},format='json')
        self.assertEqual(response.status_code,202)
        self.assertEqual(response.data['state'],'pending')
        options.assert_not_called()
        self.assertFalse(NotificationPreference.objects.exists())
        self.assertFalse(DailyConsumptionReport.objects.exists())

    @patch('apps.notifications.quality_data.meter_options',return_value=[{'sensor_name':'A','model':'Meter'}])
    def test_saved_scope_and_unknown_non_electrical_names_rejected(self,options):
        response=self.client.patch('/api/notifications/settings/',{'enabled':False,'baseline':rule(meters=['A'])},format='json')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.data['baseline']['meters'],['A'])
        response=self.client.patch('/api/notifications/settings/',{'baseline':rule(meters=['Climate'])},format='json')
        self.assertEqual(response.status_code,400)
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get('/api/notifications/meters/').status_code,401)

@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',EMAIL_HOST='smtp.test',DEFAULT_FROM_EMAIL='energy@example.invalid')
class QualityWorkerTests(DataAlertTests):
    def test_pending_is_not_a_data_outage(self):
        from .curve_service import run_curve_cycle
        self.pref.monitor_from=DAY;self.pref.save()
        now=datetime(2026,11,12,8,tzinfo=timezone.utc)
        with patch('apps.notifications.curve_service.preview_curve',side_effect=DataPending('reading')):
            run_curve_cycle(now)
        self.assertFalse(DailyConsumptionReport.objects.exists())
        self.assertEqual(len(mail.outbox),0)

    def test_source_failure_has_separate_data_message(self):
        from .curve_service import run_curve_cycle
        self.pref.monitor_from=DAY;self.pref.save()
        now=datetime(2026,11,12,8,tzinfo=timezone.utc)
        with patch('apps.notifications.curve_service.preview_curve',side_effect=ValueError('timeout')):
            run_curve_cycle(now)
        self.assertEqual(DailyConsumptionReport.objects.get().status,'data_unavailable')
        self.assertEqual(len(mail.outbox),1)


class QualityHistorySqlTests(TestCase):
    databases={'default','analytics'}

    @override_settings(ENERGY_HOURLY_TABLE='public.quality_test_hourly')
    @patch('apps.notifications.quality_data.request_adapter')
    def test_actual_sql_selects_candidates_without_using_counts_for_coverage(self,adapter):
        from django.db import connections
        from .quality_data import quality_hours
        with connections['analytics'].cursor() as c:
            c.execute('CREATE TABLE public.quality_test_hourly(bucket_start timestamptz)')
            for d in ('2026-11-08','2026-11-09','2026-11-10'):
                c.execute('INSERT INTO public.quality_test_hourly VALUES (%s)',[d+' 00:00+03'])
        adapter.return_value=({'state':'ready','rows':[{'day':str(DAY),'hour':0,'meter':'A',
            'covered_seconds':'3240','available_kwh':'0'}],'as_of':'2026-11-15T12:00:00+03:00'},200)
        values,_=quality_hours(DAY,rule(meters=['A'],history_days=2),datetime(2026,11,15,tzinfo=timezone.utc))
        self.assertEqual(adapter.call_args.args[2]['days'],['2026-11-09','2026-11-10','2026-11-11'])
        self.assertEqual(values[DAY][0]['A']['covered_seconds'],3240)
        self.assertEqual(values[DAY][0]['A']['energy'],'0')


from django.test import TransactionTestCase

@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',EMAIL_HOST='smtp.test',DEFAULT_FROM_EMAIL='energy@example.invalid')
class ConcurrentDataAlertTests(TransactionTestCase):
    def test_parallel_workers_cannot_send_two_messages_for_same_moscow_day(self):
        from concurrent.futures import ThreadPoolExecutor
        from django.db import close_old_connections
        import threading
        user=get_user_model().objects.create_user('parallel@example.invalid','test-password')
        config=rule(meters=['A'])
        pref=NotificationPreference.objects.create(user=user,rule_enabled=True,baseline_config=config)
        result={'rule':config,'day':str(DAY),'closed_hours':24,'checked_hours':0,'data_problem':'Нет истории'}
        mail.outbox=[]
        barrier=threading.Barrier(2)
        def run():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                record_data_problem(pref.pk,result,datetime(2026,11,12,tzinfo=timezone.utc))
            finally:close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(run) for _ in range(2)]
            for future in futures:future.result(timeout=20)
        self.assertEqual(DailyConsumptionReport.objects.count(),1)
        self.assertEqual(len(mail.outbox),1)
