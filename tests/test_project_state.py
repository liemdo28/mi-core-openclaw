"""Shared state/approval guarantees, exercised through a synthetic project."""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from src import raw_job as project
from src import mcp_protocol


class ProjectStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # Windows temp roots may use a profile alias/junction. These state tests
        # use the real directory; linked-path rejection is tested separately.
        self.root = Path(self.temp.name).resolve()
        for key, value in {
            'STATE': self.root / 'state', 'EXPORT': self.root / 'export',
            'JOB': 'SYNTHETIC-PROJECT', 'NOTIFY': '', 'IS_PROD': False, 'FAKE': True,
        }.items():
            replacement = patch.object(project, key, value)
            replacement.start()
            self.addCleanup(replacement.stop)
        self.render = patch.object(project, 'render', return_value='synthetic.html').start()
        self.addCleanup(patch.stopall)
        self.announce = patch.object(project, 'announce', return_value='off').start()
        with project.tx() as connection:
            connection.execute(
                'INSERT INTO job(id,title,direction,facts,facts_sha,created) VALUES(?,?,?,?,?,?)',
                (project.JOB, 'Synthetic project', 'Synthetic direction', '{}', 'synthetic', 1),
            )

    def seed_post(self, status='awaiting_review', revision=2):
        with project.tx() as connection:
            connection.execute(
                'INSERT INTO posts(post,status,revision,due,updated) VALUES(?,?,?,?,?)',
                (1, status, revision, 0, 0),
            )
            if status != 'pending':
                connection.execute(
                    'INSERT INTO outputs(post,revision,period_key,day,status,qa_passed) VALUES(?,?,?,?,?,?)',
                    (1, revision, f'synthetic-{revision}', '2000-01-01', status, 1),
                )

    def post(self):
        with project.tx() as connection:
            return dict(connection.execute('SELECT * FROM posts WHERE post=1').fetchone())

    def test_stale_cross_channel_approval_or_rejection_cannot_change_new_revision(self):
        self.seed_post()
        for action in ('approve', 'reject'):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, 'Phiên bản đã thay đổi'):
                project.control(action, 1, text='Synthetic feedback', channel='telegram', expected_revision=1)
            self.assertEqual(self.post()['status'], 'awaiting_review')
            self.assertEqual(self.post()['revision'], 2)

    def test_missing_or_boolean_revision_is_not_silently_replaced_by_latest(self):
        self.seed_post()
        for revision in (None, True, False, 0, '2'):
            with self.subTest(revision=revision), self.assertRaises(ValueError):
                project.control('approve', 1, expected_revision=revision)
        self.assertEqual(self.post()['status'], 'awaiting_review')

    def test_matching_revision_can_be_approved_without_enabling_publication(self):
        self.seed_post()
        project.control('approve', 1, expected_revision=2)
        self.assertEqual(self.post()['status'], 'approved')
        with project.tx() as connection:
            self.assertEqual(connection.execute('SELECT publish_allowed FROM job').fetchone()[0], 0)
            record = connection.execute("SELECT detail FROM activity WHERE kind='approved'").fetchone()
            self.assertEqual(json.loads(record[0])['revision'], 2)

    def test_stale_retry_does_not_restart_new_failure(self):
        self.seed_post(status='failed', revision=2)
        with self.assertRaises(ValueError):
            project.control('retry', 1, expected_revision=1)
        self.assertEqual(self.post()['status'], 'failed')

    def test_boolean_post_is_not_interpreted_as_post_one(self):
        self.seed_post()
        with self.assertRaises(ValueError):
            project.control('approve', True, expected_revision=2)
        self.assertEqual(self.post()['status'], 'awaiting_review')

    def _replace_worker(self, fail=False):
        def produce(*args):
            with project.tx() as connection:
                connection.execute("UPDATE posts SET revision=2,status='approved',lease=NULL WHERE post=1")
                connection.execute("UPDATE outputs SET status='failed' WHERE post=1 AND revision=1")
                connection.execute(
                    'INSERT INTO outputs(post,revision,period_key,status,qa_passed) VALUES(?,?,?,?,?)',
                    (1, 2, 'replacement-2', 'approved', 1),
                )
            if fail:
                raise RuntimeError('synthetic old worker failure')
            return {'qa_passed': True, 'preview': 'synthetic-preview'}
        return produce

    def test_stale_worker_success_cannot_overwrite_replacement(self):
        self.seed_post(status='pending', revision=0)
        with patch.object(project, 'produce', side_effect=self._replace_worker()):
            result = project.tick(at=1_800_000_000)
        self.assertFalse(result['produced'])
        self.assertEqual((self.post()['status'], self.post()['revision']), ('approved', 2))
        self.announce.assert_not_called()

    def test_stale_worker_failure_cannot_fail_replacement(self):
        self.seed_post(status='pending', revision=0)
        with patch.object(project, 'produce', side_effect=self._replace_worker(fail=True)):
            result = project.tick(at=1_800_000_000)
        self.assertFalse(result['produced'])
        self.assertEqual((self.post()['status'], self.post()['revision']), ('approved', 2))
        self.announce.assert_not_called()

    def test_current_worker_commits_its_result(self):
        self.seed_post(status='pending', revision=0)
        with patch.object(project, 'produce', return_value={'qa_passed': True, 'preview': 'synthetic-preview'}):
            result = project.tick(at=1_800_000_000)
        self.assertTrue(result['produced'])
        self.assertEqual((self.post()['status'], self.post()['revision']), ('awaiting_review', 1))

    def test_invalid_mcp_arguments_never_reach_control(self):
        request = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
            'name': 'raw_control', 'arguments': {
                'action': 'approve', 'channel': 'telegram', 'post': True, 'expected_revision': 2,
            },
        }}
        with patch.object(project, 'control') as action:
            result = project.mcp_response(request)
        self.assertTrue(result['isError'])
        action.assert_not_called()

    def test_notification_does_not_change_state(self):
        request = {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {
            'name': 'raw_control', 'arguments': {'action': 'pause', 'channel': 'telegram'},
        }}
        with patch.object(project, 'control') as action:
            self.assertIsNone(project.mcp_response(request))
        action.assert_not_called()

    def test_project_stdio_handshake_never_opens_state_for_tool_listing(self):
        root = self.root / 'untouched-state'
        environment = dict(os.environ, RAW_STATE=str(root), RAW_EXPORT=str(self.root/'exports'), RAW_FAKE_PROVIDERS='1')
        messages = [
            {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
                'protocolVersion': '2099-01-01', 'capabilities': {},
                'clientInfo': {'name': 'synthetic', 'version': '1'},
            }},
            {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
        ]
        response = subprocess.run(
            [sys.executable, str(Path(project.__file__)), 'mcp'],
            input=''.join(json.dumps(item)+'\n' for item in messages),
            text=True, encoding='utf-8', capture_output=True, env=environment,
            timeout=10, check=True,
        )
        replies = [json.loads(line) for line in response.stdout.splitlines()]
        self.assertEqual(len(replies), 2)
        self.assertEqual(replies[0]['result']['protocolVersion'], mcp_protocol.PROTOCOL_VERSION)
        self.assertEqual(len(replies[1]['result']['tools']), 2)
        self.assertFalse(root.exists())


if __name__ == '__main__':
    unittest.main()
