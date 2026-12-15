"""One clean process per layout, on the disposable Compose network only."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

import psycopg

from adapter.sources import staging
from adapter.tests.source_consumers import (
    IntegrationTests, prepare, seed, read_year, DailyCache, ZONE, process_job,
)


def traffic():
    fields = Path('/proc/net/dev').read_text().split('eth0:')[1].split()
    return int(fields[0]) + int(fields[8])


def measure(operation):
    peak = 0
    original = staging.load

    def load(conn, *args, **kwargs):
        nonlocal peak
        result = original(conn, *args, **kwargs)
        size = conn.execute("SELECT pg_total_relation_size('pg_temp.source_readings') AS bytes").fetchone()
        peak = max(peak, size['bytes'])
        return result

    with patch.object(staging, 'load', load):
        before = traffic()
        start = perf_counter()
        result = operation()
        print(round(perf_counter()-start, 3), traffic()-before,
              resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, peak, flush=True)
        return result


def benchmark(mode):
    IntegrationTests.setUpClass()
    IntegrationTests().setUp()
    IntegrationTests.store.install_directory()
    os.environ.update(SSL_CERT_FILE='/trust/mongo.crt', ENERGY_AGG_TARGET_DSN=IntegrationTests.target_dsn)
    seed()
    controller, saved = prepare(mode)
    pid = saved['id']
    params = {'profile_id':pid, 'from':'2026-01-01', 'to':'2026-01-02'}
    preview = controller.dispatch('POST', '/jobs', params)
    process_job(controller, controller.store.claim())
    controller.dispatch('POST', f'/profiles/{pid}/activate', {})
    controller.dispatch('POST', '/jobs', dict(params, kind='apply', preview_id=preview['id'], replace_confirmed=True))
    job = controller.store.claim()
    measure(lambda: process_job(controller, job))
    with psycopg.connect(IntegrationTests.target_dsn) as conn:
        rows = conn.execute("""SELECT sensor_name,bucket_start,points_count,active_power_w_avg,
            energy_kwh,available_energy_kwh FROM student_schema.electricity_sensor_readings_hourly
            ORDER BY 1,2""").fetchall()
        assert len(rows) == 48 and rows[1][4] == 1
    with tempfile.TemporaryDirectory() as tmp:
        report = measure(lambda: read_year(controller, 2026, lambda *_:None,
            now=datetime(2027,1,2,tzinfo=ZONE), cache=DailyCache(Path(tmp)/'daily.db')))
    assert report['progress']['checked_days'] == 395, report['progress']
    days = [(d['state'], d['completeness_percent']) for d in report['days']]
    print(hashlib.sha256(json.dumps([rows, days], default=str).encode()).hexdigest())


if __name__ == '__main__':
    if os.getenv('TEST_MONGO') != '1' or os.getenv('ADAPTER_TEST_ADMIN_DSN','').split()[:2] != ['host=db','dbname=postgres']:
        raise SystemExit('Use only the disposable sources Compose profile')
    if len(sys.argv) > 1:
        benchmark(sys.argv[1])
    else:
        results = []
        for mode in ('postgresql', 'documents', 'packets'):
            print(mode, flush=True)
            data = subprocess.check_output([sys.executable, '-m', 'adapter.tests.benchmark_sources', mode], text=True)
            print(data, flush=True)
            results.append(data.splitlines()[-1])
        assert len(set(results)) == 1, results
