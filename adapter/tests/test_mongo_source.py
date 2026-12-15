import os
import tempfile
from pathlib import Path
from cryptography.fernet import Fernet
from time import monotonic
import unittest
from unittest.mock import patch, Mock

from pymongo.errors import OperationFailure

from adapter.sources.mongo import MongoDB, describe
from adapter.service import Controller, connections


ENTRY = dict(host='mongo', port=27017, user='reader', password='read-only', database='customer')


class SnapshotTests(unittest.TestCase):
    def test_mixed_types_and_sparse_fields(self):
        info = describe([{'a': [{'x': 1}, {'x': 'private-value'}]}, {'a': []}])
        self.assertNotIn('private-value', str(info))
        column = info['columns'][1]
        self.assertEqual((column['name'], column['type'], column['missing']), ('a[].x', 'int | str', 1))

    @patch.object(MongoDB, 'probe')
    def test_encrypted_registry(self, probe):
        body = dict(ENTRY, alias='documents', kind='mongodb')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'registry'
            key = Path(tmp) / 'key'
            key.write_bytes(Fernet.generate_key())
            with patch.dict(os.environ, {'ENERGY_ADAPTER_CONNECTIONS_FILE': str(path),
                    'ENERGY_ADAPTER_CONNECTION_KEY_FILE': str(key),
                    'ENERGY_ADAPTER_CONNECTIONS': '{}', 'ENERGY_AGG_SOURCE_DSN': '',
                    'ENERGY_ADAPTER_ALLOWED_ENDPOINTS': 'mongo:27017'}):
                store = Mock()
                controller = Controller(store, {})
                for override in ({'host': 'other'}, {'port': 1}, {'tls': False}, {'uri': 'bad'}):
                    with self.assertRaises(ValueError):
                        controller.dispatch('POST', '/connections', dict(body, **override))
                probe.assert_not_called()
                result = controller.dispatch('POST', '/connections', body)
                self.assertEqual(result, {'alias': 'documents', 'status': 'saved'})
                self.assertNotIn(body['password'].encode(), path.read_bytes())
                restored = Controller(store, connections())
                self.assertEqual(restored.dispatch('GET', '/connections', {}), ['documents'])
                self.assertEqual(restored.registry['documents']['password'], body['password'])
                with self.assertRaises(ValueError):
                    restored.dispatch('POST', '/connections', body)
                store.query.assert_not_called()
                store.enqueue.assert_not_called()

    @patch('adapter.sources.mongo.MongoClient')
    def test_requires_snapshot(self, factory):
        client = factory.return_value.__enter__.return_value
        db = client.__getitem__.return_value
        db.client.admin.command.return_value = {'maxWireVersion': 21}
        with self.assertRaisesRegex(ValueError, 'снимками'):
            MongoDB(ENTRY).probe()
        self.assertTrue(factory.call_args.kwargs['tls'])
        db.client.admin.command.return_value.update(setName='fixture')
        db.list_collection_names.return_value = ['samples']
        db.__getitem__.return_value.find_one.side_effect = OperationFailure('sensitive', 246)
        with self.assertRaisesRegex(ValueError, 'Ошибка чтения') as error:
            MongoDB(ENTRY).probe()
        self.assertNotIn('sensitive', str(error.exception))

    @unittest.skipUnless(os.getenv('TEST_MONGO') == '1', 'Requires isolated MongoDB')
    def test_probe_and_tls_fail_closed(self):
        MongoDB(ENTRY, tls=False).probe()
        reader = MongoDB(ENTRY, tls=False)
        self.assertIn({'name': 'packets'}, reader.objects())
        self.assertIn('readings[].values.a', [c['name'] for c in reader.inspect('packets')['columns']])
        start = monotonic()
        for source in (MongoDB(ENTRY, timeout_ms=800),
                       MongoDB(dict(ENTRY, port=27018), tls=False, timeout_ms=800)):
            with self.assertRaises(ValueError):
                source.probe()
        self.assertLess(monotonic() - start, 8)
