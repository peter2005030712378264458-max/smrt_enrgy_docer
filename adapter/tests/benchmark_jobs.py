"""Compare both jobs representations in disposable adapter test Compose."""
import json
from time import perf_counter

from adapter.service import serial
from adapter.tests.test_adapter import IntegrationTests


def main():
    IntegrationTests.setUpClass()
    fixture = IntegrationTests()
    fixture.setUp()
    controller = fixture.controller()
    controller.store.query("INSERT INTO profiles(id, document) VALUES ('p','{}')")
    controller.store.query("""INSERT INTO jobs(id,profile_id,kind,created_at,events)
        SELECT i::text,'p','preview',now()-i*interval '1 second',
               (SELECT jsonb_agg(jsonb_build_object('event','day','hourly_rows',4344,'index',n))
                FROM generate_series(1,800) n) FROM generate_series(1,50) i""")
    for path in ('/jobs', '/jobs?compact=1'):
        samples = []
        for _ in range(31):
            start = perf_counter()
            rows = controller.dispatch('GET', path, {})
            fetched = perf_counter()
            payload = json.dumps(rows, default=serial, ensure_ascii=False).encode()
            samples.append(((fetched-start)*1000, (perf_counter()-fetched)*1000))
        assert [row['id'] for row in rows] == list(map(str, range(1, 51)))
        print(path, len(payload), 'bytes, fetch and JSON p50/p95 ms',
              [(sorted(values)[14], sorted(values)[28]) for values in zip(*samples[1:])])


if __name__ == '__main__':
    main()
