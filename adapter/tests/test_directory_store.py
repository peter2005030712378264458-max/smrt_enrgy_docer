import os
import unittest
from unittest.mock import patch

from adapter.tests import test_adapter
from adapter.store import Store
from adapter.sources.directory import digest
from contextlib import contextmanager


@unittest.skipUnless(os.getenv('ADAPTER_TEST_ADMIN_DSN'), 'Isolated PostgreSQL required')
class DirectoryStoreTests(unittest.TestCase):
    def test_atomic_publication(self):
        test_adapter.IntegrationTests().setUp()
        store = test_adapter.IntegrationTests.store
        store.install_directory()
        for key in ('one', 'two'):
            store.query("""INSERT INTO profiles(id,document) VALUES (%s,'{"datasets":{"devices":{}}}')""", (key,))
            preview = store.enqueue(key, 'preview')
            store.event(preview['id'], dict(event='schema', directory_signature=digest({'key':key})))
            store.complete_preview(preview, None)
        read = 'SELECT payload FROM published_directory'
        self.assertIsNone(store.query(read, one=True))
        store.activate('one', {'key':'one'})
        original = store.connection

        @contextmanager
        def interrupt():
            with original() as writer, original() as reader:
                yield writer
                self.assertEqual(writer.execute(read).fetchone()['payload']['key'], 'two')
                self.assertEqual(reader.execute(read).fetchone()['payload']['key'], 'one')
                raise RuntimeError('cancel')

        with patch.object(store, 'connection', interrupt), self.assertRaises(RuntimeError):
            store.activate('two', {'key':'two'})
        self.assertEqual(store.query(read, one=True)['payload']['key'], 'one')
        with self.assertRaises(ValueError):
            store.activate('two', {'key':'changed'})
        for key in ('two', 'two', 'one'):
            store.activate(key, {'key':key})
            self.assertEqual(store.query(read, one=True)['payload']['key'], key)

    @classmethod
    def setUpClass(cls):
        test_adapter.IntegrationTests.setUpClass()

    def test_isolated_directory_upgrade(self):
        store = test_adapter.IntegrationTests.store
        with store.connection() as conn:
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='fixture_reader'").fetchone():
                conn.execute('CREATE ROLE fixture_reader NOLOGIN')
        for schema in ('fixture_one', 'fixture_two'):
            with patch.dict(os.environ, ENERGY_ADAPTER_CONTROL_SCHEMA=schema):
                other = Store(store.dsn)
                other.install()
                other.query("INSERT INTO profiles(id,document,active) VALUES (%s,'{}',true) ON CONFLICT DO NOTHING", (schema,))
                from adapter.__main__ import main
                with patch.dict(os.environ, ENERGY_ADAPTER_CONTROL_DSN=store.dsn,
                                ENERGY_DIRECTORY_READER_ROLE='fixture_reader'):
                    self.assertEqual(main(['init-directory']), 0)
                other.query("INSERT INTO directory_versions(profile_id,signature,payload) VALUES (%s,'test','{}')", (schema,))
                other.install_directory('fixture_reader')
                with other.connection() as conn:
                    conn.execute('SET LOCAL ROLE fixture_reader')
                    self.assertEqual(conn.execute('SELECT profile_id FROM published_directory').fetchone()['profile_id'], schema)
                    self.assertFalse(conn.execute("SELECT has_table_privilege('directory_versions','UPDATE') AS ok").fetchone()['ok'])
