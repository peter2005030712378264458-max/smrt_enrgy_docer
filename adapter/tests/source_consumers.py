"""Compare live Django and FastAPI responses on three disposable source layouts."""
from datetime import datetime, date, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import psycopg
from pymongo import MongoClient

from adapter.completeness import read_year
from adapter.completeness_cache import DailyCache
from adapter.notification_data import read_day, ZONE
from adapter.service import Controller, build_settings, process_job
from adapter.tests.check_analytics_features import SERVICE_URL, wait_for_analytics
from adapter.tests.test_adapter import IntegrationTests
from adapter.tests.test_energy_consumers import configure_django
from adapter.tests.test_source_profiles import example


def seed():
    first = datetime(2026,1,1,tzinfo=ZONE)
    readings = [dict(time=first+timedelta(hours=h), values=dict(a=h*1000,b=0,c=0)) for h in range(48)]
    with psycopg.connect(IntegrationTests.source_dsn) as pg, MongoClient(
            'mongodb://fixture:test-only@mongo:27017/admin?directConnection=true') as client:
        db = client.customer
        pg.execute("""CREATE SCHEMA IF NOT EXISTS site;
            CREATE TABLE IF NOT EXISTS site.compare_samples(observed timestamptz,code text,a numeric,b numeric,c numeric);
            TRUNCATE site.compare_samples;
            CREATE OR REPLACE VIEW site.compare_devices(code,kind) AS
                VALUES ('A','electricity'),('B','electricity')""")
        for name in ('compare_samples','compare_devices','compare_packets'):
            db[name].delete_many({})
        for name in ('A','B'):
            device = dict(code=name)
            db.compare_devices.insert_one(dict(device=device,kind='electricity'))
            db.compare_samples.insert_many([dict(device=device,**r) for r in readings])
            db.compare_packets.insert_one(dict(device=device, readings=readings))
            with pg.cursor() as cur:
                cur.executemany('INSERT INTO site.compare_samples VALUES (%s,%s,%s,0,0)',
                                [(r['time'],name,r['values']['a']) for r in readings])


def prepare(mode):
    document = example(mode)
    sets = document['datasets']
    for name in ('rooms','links'):
        del sets[name]
    for spec in sets.values():
        spec['object'] = ('site.' if mode=='postgresql' else '') + 'compare_' + spec['object'].split('.')[-1]
    entry = IntegrationTests.source_dsn if mode=='postgresql' else dict(
        kind='mongodb',host='mongo',port=27017,user='reader',password='read-only',database='customer')
    controller = Controller(IntegrationTests.store, {'customer':entry})
    saved = controller.dispatch('POST','/profiles',document)
    return controller, saved


def check(mode):
    from rest_framework.test import APIClient
    from apps.notifications.preview import preview_curve
    controller, saved = prepare(mode)
    pid = saved['id']
    params = {'profile_id':pid, 'from':'2026-01-01', 'to':'2026-01-03'}
    preview = controller.dispatch('POST','/jobs',params)
    process_job(controller, controller.store.claim())
    controller.dispatch('POST',f'/profiles/{pid}/activate',{})
    controller.dispatch('POST','/jobs',dict(params, kind='apply',preview_id=preview['id'],replace_confirmed=True))
    job = controller.store.claim()
    process_job(controller,job)
    controller.store.query("UPDATE jobs SET status='succeeded' WHERE id=%s",(job['id'],))
    client = APIClient()
    client.force_authenticate(user=SimpleNamespace(is_authenticated=True))
    root = '/api/consumption/'
    chart = client.get(root+'dashboard/timeseries/',{'from':'2026-01-01T00:00:00+03:00',
        'to':'2026-01-01T23:59:59+03:00','granularity':'hour','metric':'active_power_w_avg'}).json()['points']
    assert float(chart[1]['value']) == 2, chart[1]
    z = client.get(root+'analytics/period-comparison/',dict(period1_from='2026-01-01',
        period1_to='2026-01-01',period2_from='2026-01-02',period2_to='2026-01-02',data_name='A')).json()
    assert z.get('z_statistic',0)<0 and z['periods'][0]['total_energy_kwh']==276,z
    corr = client.post(root+'analytics/correlation-matrix/',dict(month='2026-01',
        meter_ids=['A','B'],method='pearson'),format='json').json()
    assert corr['cells'][0][1]['coefficient'] > .9999,corr
    now = datetime(2026,1,3,tzinfo=ZONE)
    with tempfile.TemporaryDirectory() as tmp:
        year = read_year(controller,2026,lambda *_:None, now=now,cache=DailyCache(Path(tmp)/'daily.db'))
    days = [(d['state'],d['completeness_percent']) for d in year['days']]
    settings = build_settings(saved['document'], controller.registry)
    rows = [r for day in (date(2026,1,1),date(2026,1,2)) for r in read_day(settings,('A',),day,now)]
    with patch('apps.notifications.quality_data.request_adapter', return_value=({'state':'ready','rows':rows},200)):
        curve = preview_curve(date(2026,1,2),dict(mode='daily',data_mode='available',
            meters=['A'],day_group='all'),Decimal(20),now)
    assert len(rows)==48 and Decimal(rows[-1]['available_kwh'])==47
    return chart,z,corr,days,curve


def main():
    if os.getenv('TEST_MONGO') != '1' or os.getenv('ADAPTER_TEST_ADMIN_DSN','').split()[:2] != ['host=db','dbname=postgres']:
        raise SystemExit('Use only the disposable sources Compose profile')
    IntegrationTests.setUpClass()
    IntegrationTests().setUp()
    IntegrationTests.store.install_directory()
    os.environ.update(SSL_CERT_FILE='/trust/mongo.crt', ENERGY_AGG_TARGET_DSN=IntegrationTests.target_dsn,
        ENERGY_METADATA_MODE='published', DJANGO_ALLOWED_HOSTS='testserver',ANALYTICS_SERVICE_URL=SERVICE_URL,
        ANALYTICS_SERVICE_TOKEN='fixture-only', ANALYTICS_INTERNAL_TOKEN='fixture-only',
        ANALYTICS_POSTGRES_DB='test_adapter_target', ANALYTICS_POSTGRES_HOST='db', ANALYTICS_POSTGRES_PORT='5432',
        ANALYTICS_POSTGRES_USER='postgres', ANALYTICS_POSTGRES_PASSWORD='adapter-test-only')
    configure_django()
    seed()
    server = subprocess.Popen([sys.executable,'-m','uvicorn','app.main:app','--port','18301',
                               '--log-level','warning'], cwd='/app/analytics')
    try:
        wait_for_analytics(server)
        expected = check('postgresql')
        for mode in ('documents','packets'):
            actual = check(mode)
            for name,a,b in zip(('chart','z','corr','calendar','notifications'),expected,actual):
                assert a==b, name
        print('PostgreSQL and both MongoDB layouts: chart, Z, correlation, calendar, notifications match')
    finally:
        server.terminate()
        server.wait(timeout=8)


if __name__ == '__main__':
    main()
