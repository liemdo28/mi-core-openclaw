import json
import unittest
from unittest.mock import Mock, patch

from src import bridge


class ReadPagingTests(unittest.TestCase):
    def setUp(self):
        self.asana = Mock()
        self.gmail = Mock()
        self.policy = Mock()
        self.policy.allowed.return_value = True
        overrides = {
            'ROOT': 'synthetic-root',
            'connected_services': self.asana,
            'gmail_inbox': self.gmail,
            'operator_access': self.policy,
            'saved_connections': Mock(return_value=[
                ('gmailread', 'synthetic', None), ('asana', 'synthetic', None),
            ]),
        }
        self.enterContext(patch.multiple(bridge, create=True, **overrides))

    def call(self, name, **args):
        return bridge.response({
            'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
            'params': {'name': name, 'arguments': {'account': 'synthetic', **args}},
        })

    def data(self, result):
        self.assertFalse(result['isError'], result)
        return json.loads(result['content'][0]['text'])['data']

    def test_gmail_passes_cursor_and_size_through_existing_grant(self):
        def search(args, root, approve):
            approve('gmail_search', {'account': args['account']})
            return {
                'messages': [{'thread_id': 'fixture123'}],
                'next_page_token': 'page-two' if args['page_token'] is None else None,
            }

        self.gmail.search.side_effect = search
        args = dict(provider='gmailread', query='in:inbox')
        first = self.data(self.call('mi_read_connected_account', **args))
        self.assertEqual(self.gmail.search.call_args.args[0]['limit'], 3)
        second = self.data(self.call('mi_read_connected_account', **args,
                                     page_size=5, page_token=first['next_page_token']))
        self.assertEqual(self.gmail.search.call_args.args[0]['page_token'], 'page-two')
        self.assertEqual(self.gmail.search.call_args.args[0]['limit'], 5)
        self.assertEqual(second['messages'][0]['source_url'],
                         'https://mail.google.com/mail/u/0/#all/fixture123')
        self.assertEqual(self.policy.allowed.call_count, 2)

    def test_asana_batches_pages_in_request_order_with_explicit_partial_failure(self):
        def read(args, root, approve):
            approve('service_read', {'account': args['account']})
            params = args['params']
            if params['project'] == '512':
                self.assertEqual(params['offset'], 'second')
                return {'data': {'data': [{'gid': '500'}], 'next_page': {'offset': 'third'}}}
            raise OSError('synthetic private response body')

        self.asana.read.side_effect = read
        result = self.data(self.call('mi_read_asana_scope', operation='project_tasks',
                                     projects=[{'project': '512', 'offset': 'second'},
                                               {'project': '613'}]))
        self.assertEqual(result['projects'][0]['next_offset'], 'third')
        self.assertEqual(result['projects'][0]['items'][0]['source_url'],
                         'https://app.asana.com/0/0/500')
        self.assertEqual(result['projects'][1], {'project': '613', 'partial': True, 'error': 'OSError'})
        self.assertTrue(result['partial'])
        self.assertEqual(self.policy.allowed.call_count, 2)

    def test_asana_assignment_is_derived_from_saved_principal(self):
        self.asana.read.side_effect = [
            {'data': {'data': {'gid': '231'}}},
            {'data': {'data': [], 'next_page': None}},
        ]
        result = self.data(self.call('mi_read_asana_scope', operation='assigned_tasks',
                                     workspace='512', offset='continuation'))
        args = self.asana.read.call_args.args[0]
        self.assertEqual(args['params'], {'assignee': '231', 'workspace': '512',
                                          'offset': 'continuation', 'limit': 10})
        self.assertFalse(result['partial'])

    def test_asana_task_returns_metadata_without_free_text_notes(self):
        self.asana.read.return_value = {'data': {'data': {
            'gid': '500', 'name': 'Fixture task', 'due_on': '2030-01-01',
            'notes': 'Private free text', 'projects': [{'name': 'Fixture'}],
        }}}
        result = self.data(self.call('mi_read_asana_scope', operation='task', task='500'))
        self.assertEqual(result['due_on'], '2030-01-01')
        self.assertNotIn('notes', result)

    def test_rejects_mismatched_operation_scope_and_duplicate_projects(self):
        for args in (
            {'operation': 'identity', 'workspace': '123'},
            {'operation': 'projects'},
            {'operation': 'project_tasks', 'projects': [{'project': '123'}, {'project': '123'}]},
        ):
            self.assertTrue(self.call('mi_read_asana_scope', **args)['isError'])
        self.asana.read.assert_not_called()
