"""Read-only async adapter client. No inferred coverage from row counts."""
import hashlib
import json
from django.core.cache import cache
from datetime import datetime,time
from zoneinfo import ZoneInfo
from django.conf import settings
from django.db import connections
from psycopg import sql
from apps.aggregation.client import request_adapter
from .curve import history_bounds,same_group
from .hourly import hourly_table


class DataPending(Exception):
    pass


def meter_options():
    data,status=request_adapter('GET','notification-meters')
    if status!=200: raise ValueError(data.get('detail','Не удалось прочитать справочник'))
    return data['meters']


def _dates(day, rule):
    begin,end=history_bounds(day,rule)
    zone=ZoneInfo('Europe/Moscow')
    with connections[settings.ENERGY_ANALYTICS_DB_ALIAS].cursor() as cursor:
        cursor.execute(sql.SQL("SELECT DISTINCT (bucket_start AT TIME ZONE 'Europe/Moscow')::date FROM {} "
            "WHERE bucket_start >= %s AND bucket_start < %s ORDER BY 1 DESC").format(hourly_table()),
            [datetime.combine(begin,time.min,zone),datetime.combine(end,time.min,zone)])
        dates=[d for (d,) in cursor.fetchall() if same_group(d,day,rule['day_group'])]
    if rule['window_mode']=='last_n': dates=dates[:rule['history_days']]
    return sorted(set(dates + [day]))


def quality_hours(day, rule, now):
    hour = now.astimezone(ZoneInfo('Europe/Moscow')).strftime('%Y%m%d%H')
    identity = json.dumps([str(day), hour, rule], sort_keys=True, default=str)
    key = 'quality-pending-' + hashlib.sha256(identity.encode()).hexdigest()
    pending = cache.get(key)
    if pending:
        job_id, dates = pending
        data, status = request_adapter('POST', 'notification-data', {'job_id': job_id})
        if data.get('state') != 'pending':
            cache.delete(key)
        if data.get('state') == 'expired':
            pending = None
    if not pending:
        dates = _dates(day, rule)
        data, status = request_adapter('POST', 'notification-data',
                                       {'days': [str(d) for d in dates], 'meters': rule['meters']})
        if data.get('state') == 'pending' and data.get('job_id'):
            cache.set(key, (data['job_id'], dates), timeout=300)
    if data.get('state') in ('pending','busy'): raise DataPending(data.get('detail','Чтение данных…'))
    if status!=200 or data.get('state')!='ready':
        raise ValueError(data.get('detail','Источник недоступен'))
    from datetime import date
    from decimal import Decimal
    hours={d:{} for d in dates}
    for r in data['rows']:
        d=date.fromisoformat(r['day'])
        if d not in hours or r['meter'] not in rule['meters'] or type(r['hour']) is not int or not 0<=r['hour']<24:
            raise ValueError('Несогласованный ответ источника')
        values=hours[d].setdefault(r['hour'],{})
        if r['meter'] in values: raise ValueError('Повтор счётчика в ответе источника')
        values[r['meter']]={'energy':r['available_kwh'],'covered_seconds':Decimal(r['covered_seconds'])}
    return hours,data.get('as_of',now.isoformat())
