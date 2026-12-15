import os
import unittest
from decimal import Decimal
from datetime import datetime, timezone

from bson import Decimal128, ObjectId
from adapter.sources.records import expand, identifier, number, projections, timestamp
from adapter.sources.mongo import MongoDB
from adapter.sources.directory import assemble, room_labels
from adapter.sources.postgres import PostgreSQL
from adapter.tests.test_mongo_source import ENTRY
from adapter.tests.test_source_profiles import example
from adapter.tests import source_baseline


class RecordTests(unittest.TestCase):
    def test_labels_and_links(self):
        rooms = {k: dict(number='101', building=b) for k, b in [('a','A'), ('b','B'), ('c','B')]}
        rooms['d'] = dict(number='101 · A')
        labels = room_labels(rooms)
        self.assertEqual(len(set(labels.values())), 4)
        self.assertEqual(labels['d'], '101 · A')
        self.assertEqual(labels['b'], '101 · B [b]')
        data = dict(devices=[dict(id='D', name='Meter', type='power', room='0', feeder='F')],
                    rooms=[dict(id='0', number='Panel'), dict(id='1', number='101')],
                    feeders=[dict(id='F', name='Line')], breakers=[dict(id='B', name='Switch', feeder='F')],
                    links=[dict(breaker='B', room='1')]*2)
        profile = dict(datasets={k:k for k in data}, device_types={'power':'electricity'})
        d = assemble(profile, data.__getitem__)['devices'][0]
        self.assertEqual((d['kind'],d['room'],len(d['links']),d['links'][0]['room']),
                         ('electricity','Panel',1,'101'))
        data['links'].append(dict(breaker='B', room='404'))
        with self.assertRaises(ValueError):
            assemble(profile, data.__getitem__)
    def test_types(self):
        for value, fmt in [(1, 'seconds'), (1000, 'milliseconds'), ('1970-01-01T03:00:01', 'iso'),
                           (datetime.fromtimestamp(1, timezone.utc), 'date')]:
            self.assertEqual(timestamp(value, fmt, 'Europe/Moscow').timestamp(), 1)
        self.assertEqual(number(Decimal128('1.234')), Decimal('1.234'))
        oid = ObjectId()
        seen = {}
        self.assertEqual(identifier(oid, seen), str(oid))
        with self.assertRaises(ValueError):
            identifier(str(oid), seen)
        with self.assertRaises(ValueError):
            number('1')

    def test_arrays(self):
        spec = example()['datasets']['electricity']
        self.assertEqual(list(expand({'readings': []}, spec)), [])
        for bad in (None, {}, [5]):
            with self.assertRaises(ValueError):
                list(expand({'readings': bad}, spec))

    @unittest.skipUnless(os.getenv('TEST_MONGO') == '1', 'Requires isolated sources')
    def test_equal_records(self):
        source_baseline.main()
        from adapter.tests import test_adapter
        pg = PostgreSQL(test_adapter.IntegrationTests.source_dsn)
        mongo = MongoDB(ENTRY, tls=False)
        results = []
        directories = []
        for mode, source in [('postgresql', pg), ('documents', mongo), ('packets', mongo)]:
            with projections(source) as read:
                directories.append(assemble(example(mode), read))
                results.append(sorted(read(example(mode)['datasets']['electricity']), key=lambda r: r['ts']))
        self.assertEqual(directories[0], directories[1])
        self.assertEqual(directories[0], directories[2])
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], results[2])
