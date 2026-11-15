"""One data-problem report per user/Moscow date, using the existing unique constraint."""
from zoneinfo import ZoneInfo
from django.db import transaction
from .models import DailyConsumptionReport,NotificationPreference
from .curve import rule_key

DATA_KEY='data-unavailable-v1'


def record_data_problem(preference_id,result,now):
    from .curve_service import frozen
    from .service import deliver_report
    if result.get('closed_hours',0)==0 or result.get('checked_hours',0)>0:
        return
    with transaction.atomic():
        preference=NotificationPreference.objects.select_for_update().select_related('user').get(pk=preference_id)
        rule=result['rule']
        signature=rule_key(rule,preference.threshold_percent)
        if (not preference.effective_enabled or not preference.user.is_active or
                rule.get('data_mode')!='available' or
                rule_key(preference.baseline_config,preference.threshold_percent)!=signature):
            return
        today=now.astimezone(ZoneInfo('Europe/Moscow')).date()
        report,created=DailyConsumptionReport.objects.get_or_create(user=preference.user,
            day=today,configuration_key=DATA_KEY,
            defaults={'status':'data_unavailable','threshold_percent':preference.threshold_percent})
        if report.email_status in ('sent','sending','unknown'):
            return
        report.explanation=result.get('data_problem') or result.get('explanation') or 'Нет пригодных данных для сравнения'
        report.baseline_snapshot=frozen({**result,'configuration_key':signature})
        report.email_status='pending' if report.email_status=='not_required' else report.email_status
        report.save()
    deliver_report(report.pk)
