"""Isolate request dispatch cost with a fixed 5 ms directory read."""
from concurrent.futures import Future
from time import perf_counter, sleep
from unittest.mock import patch
from adapter.notification_data import Reader


def main():
    for compact in (False, True):
        reader = Reader()
        body = {'days': ['2026-10-10'], 'meters': ['A']}
        with patch('adapter.notification_data.profile_settings', return_value=(None, 'sig')), \
                patch('adapter.notification_data.electrical_meters',
                      side_effect=lambda *_: sleep(.005) or [{'sensor_name': 'A'}]) as directory, \
                patch.object(reader.pool, 'submit', return_value=Future()) as submit:
            start = perf_counter()
            result = reader.get(None, body)
            initial = perf_counter() - start
            samples = []
            for _ in range(30):
                start = perf_counter()
                response = reader.get(None, {'job_id': result['job_id']} if compact else body)
                samples.append((perf_counter() - start) * 1000)
                assert response == result
            print('compact', compact, 'first ms', initial * 1000, 'p50/p95', sorted(samples)[14],
                  sorted(samples)[28], 'directory', directory.call_count, 'jobs', submit.call_count)


if __name__ == '__main__':
    main()
