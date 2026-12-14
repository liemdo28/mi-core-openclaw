import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from src.asana_audit_writer import AuditWriter, UncertainWrite, response
from src.mcp_protocol import Session


class FakeAsana:
    def __init__(self, create_committed=True, update_committed=False):
        self.create_committed = create_committed
        self.update_committed = update_committed
        self.principal = '864'
        self.items = []
        self.calls = []

    def __call__(self, method, route, *, data=None, params=None):
        self.calls.append(method)
        if route == '/users/me':
            return {'data': {'gid': self.principal}}
        if method == 'POST':
            if self.create_committed:
                self.items.append({**data, 'gid': '413', 'permalink_url': 'https://example.invalid/413',
                                   'projects': [{'gid': '512'}], 'assignee': None})
            raise UncertainWrite('lost response')
        if method == 'PUT':
            if self.update_committed or self.calls.count('PUT') > 1:
                self.items[0].update(data)
            if self.calls.count('PUT') == 1:
                raise UncertainWrite('lost response')
        return {'data': self.items if route.startswith('/projects/') else self.items[0]}


class AuditWriterTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / 'receipts.sqlite'
        self.due = '2026-12-14T09:00:00+07:00'
        self.new_due = '2026-12-14T10:00:00+07:00'

    def test_create_reconciles_lost_response_and_reuses_id(self):
        api = FakeAsana()
        writer = AuditWriter(api, self.db, '512')
        created = writer.run('create', 'test-731', self.due)
        replay = writer.run('create', 'test-731', self.due)
        updated = writer.run('update', 'test-731', self.new_due)
        self.assertEqual(created['gid'], replay['gid'])
        self.assertEqual(created['gid'], updated['gid'])
        self.assertEqual(updated['due_at'], '2026-12-14T03:00:00.000Z')
        self.assertEqual(api.calls.count('POST'), 1)
        self.assertEqual(api.calls.count('PUT'), 2)
        self.assertEqual(api.calls[api.calls.index('PUT') + 1], 'GET')

    def test_unresolved_create_never_sends_second_post(self):
        api = FakeAsana(create_committed=False)
        for _ in range(2):
            with self.assertRaises(UncertainWrite):
                AuditWriter(api, self.db, '512').run('create', 'test-731', self.due)
        self.assertEqual(api.calls.count('POST'), 1)

    def test_committed_update_does_not_retry(self):
        api = FakeAsana(update_committed=True)
        writer = AuditWriter(api, self.db, '512')
        writer.run('create', 'test-731', self.due)
        writer.run('update', 'test-731', self.new_due)
        self.assertEqual(api.calls.count('PUT'), 1)

    def test_rejects_missing_project_and_naive_deadline(self):
        api = FakeAsana()
        with self.assertRaises(PermissionError):
            AuditWriter(api, self.db, '')
        with self.assertRaises(ValueError):
            AuditWriter(api, self.db, '512').run('create', 'test-731', '2026-12-14T09:00:00')
        self.assertEqual(api.calls, [])

    def test_existing_match_is_never_adopted_for_a_new_run(self):
        api = FakeAsana()
        api.items.append({'name': 'MI-AUDIT-TASK-test-731', 'gid': '413'})
        writer = AuditWriter(api, self.db, '512')
        for _ in range(2):
            with self.assertRaises(UncertainWrite):
                writer.run('create', 'test-731', self.due)
        self.assertNotIn('POST', api.calls)

    def test_multihomed_task_cannot_be_updated(self):
        api = FakeAsana()
        writer = AuditWriter(api, self.db, '512')
        writer.run('create', 'test-731', self.due)
        api.items[0]['projects'].append({'gid': '513'})
        with self.assertRaises(PermissionError):
            writer.run('update', 'test-731', self.new_due)
        self.assertNotIn('PUT', api.calls)

    def test_another_authenticated_account_cannot_reuse_receipt(self):
        api = FakeAsana()
        writer = AuditWriter(api, self.db, '512')
        writer.run('create', 'test-731', self.due)
        api.principal = '865'
        with self.assertRaises(PermissionError):
            writer.run('update', 'test-731', self.new_due)
        self.assertNotIn('PUT', api.calls)

    def test_read_returns_same_task_after_create_and_update_without_writing(self):
        api = FakeAsana(update_committed=True)
        writer = AuditWriter(api, self.db, '512')
        created = writer.run('create', 'test-731', self.due)
        first_read = writer.run('read', 'test-731')
        updated = writer.run('update', 'test-731', self.new_due)
        final_read = writer.run('read', 'test-731')
        self.assertEqual({created['gid'], first_read['gid'], updated['gid'], final_read['gid']}, {'413'})
        self.assertEqual(first_read['due_at'], created['due_at'])
        self.assertEqual(final_read['due_at'], updated['due_at'])
        self.assertEqual(final_read['stage'], 'read')
        self.assertEqual(api.calls.count('POST'), 1)
        self.assertEqual(api.calls.count('PUT'), 1)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertIn('"stage": "updated"', db.execute('SELECT receipt FROM audit').fetchone()[0])

    def test_legacy_unbound_receipt_requires_new_run_and_is_preserved(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('CREATE TABLE audit(run TEXT PRIMARY KEY, project TEXT NOT NULL, gid TEXT, receipt TEXT)')
            db.execute('INSERT INTO audit VALUES (?, ?, ?, ?)', ('old-731', '512', '410', '{}'))
        api = FakeAsana()
        writer = AuditWriter(api, self.db, '512')
        with self.assertRaises(PermissionError):
            writer.run('update', 'old-731', self.new_due)
        self.assertNotIn('PUT', api.calls)
        writer.run('create', 'new-731', self.due)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT gid,principal FROM audit WHERE run=?', ('old-731',)).fetchone(),
                             ('410', None))

    def test_writer_uses_shared_handshake_and_schema(self):
        session = Session(response)
        call = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                'params': {'name': 'mi_asana_audit_task', 'arguments': {'operation': 'create',
                           'run_id': 'test-731', 'due_at': self.due, 'extra': 'unexpected'}}}
        self.assertEqual(session.handle(call)['error']['code'], -32000)
        started = session.handle({'jsonrpc': '2.0', 'id': 2, 'method': 'initialize',
                                  'params': {'protocolVersion': '2025-11-25', 'capabilities': {},
                                             'clientInfo': {'name': 'test', 'version': '1'}}})
        self.assertEqual(started['result']['serverInfo']['version'], '0.3.0')
        session.handle({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        with patch.dict(os.environ, {'MI_ASANA_APPROVED_RUN_ID': 'test-731'}):
            with patch('src.asana_audit_writer.configured_writer') as build:
                self.assertTrue(session.handle(call)['result']['isError'])
                build.assert_not_called()
