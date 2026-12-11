"""Offline MCP wire regressions. No private adapters, accounts or network."""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

from src import bridge, mcp_protocol as protocol


ROOT = Path(__file__).resolve().parents[1]


def request(method, params=None, ident=1):
    message = {'jsonrpc': '2.0', 'id': ident, 'method': method}
    if params is not None:
        message['params'] = params
    return message


def initialize(version=protocol.PROTOCOL_VERSION):
    return request('initialize', {
        'protocolVersion': version, 'capabilities': {},
        'clientInfo': {'name': 'synthetic-test-client', 'version': '1'},
    })


def initialized():
    return {'jsonrpc': '2.0', 'method': 'notifications/initialized'}


def wire(messages):
    return ''.join(json.dumps(message, ensure_ascii=False) + '\n' for message in messages).encode('utf-8')


class ProtocolBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.session = protocol.Session(bridge.response)

    def ready(self):
        self.assertIn('result', self.session.handle(initialize()))
        self.assertIsNone(self.session.handle(initialized()))

    def test_version_negotiation_and_safe_build_identity(self):
        for version in (protocol.PROTOCOL_VERSION, '2099-01-01', '2026-07-28', '2024-11-05'):
            with self.subTest(version=version):
                result = protocol.Session(bridge.response).handle(initialize(version))['result']
                self.assertEqual(result['protocolVersion'], protocol.PROTOCOL_VERSION)
                self.assertEqual(result['serverInfo']['name'], 'mi-javis')
                self.assertEqual(result['serverInfo']['version'], '1.2.0')
                self.assertRegex(result['serverInfo']['_meta']['mi/sourceDigestAtStart'], r'^[a-f0-9]{64}$')
                self.assertEqual(result['capabilities'], {'tools': {}})

    def test_initialize_requires_real_client_fields(self):
        cases = ({}, {'protocolVersion': protocol.PROTOCOL_VERSION},
                 {'protocolVersion': None, 'clientInfo': {}, 'capabilities': {}},
                 {'protocolVersion': protocol.PROTOCOL_VERSION, 'clientInfo': {}, 'capabilities': {}},
                 {'protocolVersion': protocol.PROTOCOL_VERSION, 'clientInfo': {'name': 'x', 'version': '1'}, 'capabilities': []})
        for params in cases:
            with self.subTest(params=params):
                result = self.session.handle(request('initialize', params))
                self.assertEqual(result['error']['code'], -32602)
                self.assertEqual(self.session.phase, 'new')

    def test_tools_require_completed_handshake_but_ping_does_not(self):
        self.assertEqual(self.session.handle(request('ping'))['result'], {})
        self.assertEqual(self.session.handle(request('tools/list'))['error']['code'], -32000)
        self.session.handle(initialize())
        self.assertEqual(self.session.handle(request('tools/list'))['error']['code'], -32000)
        self.session.handle(initialized())
        self.assertIn('tools', self.session.handle(request('tools/list'))['result'])

    def test_early_initialized_notification_cannot_skip_initialize(self):
        self.assertIsNone(self.session.handle(initialized()))
        self.assertEqual(self.session.phase, 'new')
        self.assertEqual(self.session.handle(request('tools/list'))['error']['code'], -32000)

    def test_reinitialization_is_rejected_without_resetting_session(self):
        self.ready()
        self.assertEqual(self.session.handle(initialize())['error']['code'], -32600)
        self.assertEqual(self.session.phase, 'ready')

    def test_malformed_envelopes_and_invalid_ids(self):
        cases = (None, [], {}, {'method': 'ping', 'id': 1},
                 {'jsonrpc': '1.0', 'method': 'ping', 'id': 1},
                 {'jsonrpc': '2.0', 'method': [], 'id': 1},
                 {'jsonrpc': '2.0', 'method': 'ping', 'id': 1, 'result': {}},
                 *(request('ping', ident=ident) for ident in (None, True, False, 1.0, [], {})))
        for message in cases:
            with self.subTest(message=message):
                reply = self.session.handle(message)
                self.assertEqual(reply['error']['code'], -32600)

    def test_valid_string_and_integer_ids_are_preserved(self):
        for ident in (0, -42, 'synthetic-id'):
            with self.subTest(ident=ident):
                self.assertEqual(self.session.handle(request('ping', ident=ident))['id'], ident)

    def test_invalid_mcp_params_use_invalid_params(self):
        for params in (None, [], False, 0, '', {'_meta': []}):
            with self.subTest(params=params):
                message = request('ping')
                message['params'] = params
                self.assertEqual(self.session.handle(message)['error']['code'], -32602)

    def test_unknown_method_and_bad_tool_envelopes_are_protocol_errors(self):
        self.ready()
        self.assertEqual(self.session.handle(request('unknown'))['error']['code'], -32601)
        cases = ({}, {'name': []}, {'name': 'missing'},
                 {'name': 'mi_runtime_info', 'arguments': {} , 'task': {}},
                 *({'name': 'mi_runtime_info', 'arguments': value} for value in (None, [], False, 0, '')))
        for params in cases:
            with self.subTest(params=params):
                reply = self.session.handle(request('tools/call', params))
                self.assertEqual(reply['error']['code'], -32602)
                self.assertNotIn('result', reply)

    def test_unknown_list_cursor_does_not_silently_repeat_page(self):
        self.ready()
        reply = self.session.handle(request('tools/list', {'cursor': 'unknown'}))
        self.assertEqual(reply['error']['code'], -32602)

    def test_notifications_never_reply_or_execute_request_methods(self):
        self.ready()
        with mock.patch.object(bridge, 'runtime_info') as runtime:
            messages = [
                {'jsonrpc': '2.0', 'method': 'notifications/unknown'},
                {'jsonrpc': '2.0', 'method': 'ping', 'params': False},
                {'jsonrpc': '2.0', 'method': 'tools/call', 'params': {'name': 'mi_runtime_info'}},
                {'jsonrpc': '2.0', 'method': 'initialize', 'params': {}},
            ]
            for message in messages:
                self.assertIsNone(self.session.handle(message))
            self.assertIsNone(bridge.response(messages[2]))
            runtime.assert_not_called()

    def test_schema_failures_are_tool_errors_and_never_reach_adapters(self):
        self.ready()
        cases = (
            ('mi_connection_status', {'unexpected': True}),
            ('mi_verify_connection', {}),
            ('mi_verify_connection', {'provider': True}),
            ('mi_run_workflow_fixture', {'id': 'not-a-fixture'}),
            ('mi_run_workflow_fixture', {'id': 'a' * 32, 'parameters': {str(i): 'x' for i in range(6)}}),
            ('mi_run_workflow_fixture', {'id': 'a' * 32, 'parameters': {'name': 'x' * 501}}),
            ('mi_run_workflow_fixture', {'id': 'a' * 32, 'parameters': {'name': True}}),
            ('mi_read_connected_account', {'provider': 'drive', 'account': 'synthetic', 'query': ''}),
            ('mi_search_history', {'query': 'x' * 201, 'category': 'memory'}),
        )
        with mock.patch.object(bridge, 'saved_connections') as saved, \
                mock.patch.object(bridge, 'verify_connections') as verify, \
                mock.patch.object(bridge, 'fixtures') as fixtures, \
                mock.patch.object(bridge, 'read_connection') as read, \
                mock.patch.object(bridge, 'historical_search') as history:
            for name, values in cases:
                with self.subTest(name=name, values=values):
                    result = self.session.handle(request('tools/call', {'name': name, 'arguments': values}))
                    self.assertTrue(result['result']['isError'])
                    self.assertNotIn('error', result)
            for target in (saved, verify, fixtures, read, history):
                target.assert_not_called()

    def test_successful_tool_preserves_result_and_boolean_status(self):
        self.ready()
        with mock.patch.object(bridge, 'verify_connections', return_value=[{'status': 'SYNTHETIC'}]) as verify:
            result = self.session.handle(request('tools/call', {'name': 'mi_verify_connection', 'arguments': {'provider': 'drive'}}))['result']
        verify.assert_called_once_with('drive')
        self.assertIs(result['isError'], False)
        self.assertEqual(json.loads(result['content'][0]['text']), [{'status': 'SYNTHETIC'}])

    def test_execution_errors_are_tool_results_without_private_exception_text(self):
        self.ready()
        sentinel = 'private-path-secret-token-synthetic'
        for exception in (PermissionError(sentinel), ValueError(sentinel), RuntimeError(sentinel), FileNotFoundError(sentinel)):
            with self.subTest(exception=type(exception).__name__), mock.patch.object(bridge, 'saved_connections', side_effect=exception):
                result = self.session.handle(request('tools/call', {'name': 'mi_connection_status'}))
                self.assertTrue(result['result']['isError'])
                self.assertNotIn(sentinel, json.dumps(result))

    def test_runtime_tool_works_without_private_runtime_or_loading_adapters(self):
        self.ready()
        with mock.patch.object(bridge, 'load_legacy', side_effect=AssertionError('must remain offline')):
            reply = self.session.handle(request('tools/call', {'name': 'mi_runtime_info'}))['result']
        self.assertFalse(reply['isError'])
        info = json.loads(reply['content'][0]['text'])
        self.assertFalse(info['capabilities']['external_writes'])
        self.assertFalse(info['capabilities']['scheduled_execution'])
        self.assertEqual(info['verification']['live_connections'], 'NOT_RUN')

    def test_failed_adapter_initialization_reports_required_restart_without_details(self):
        self.ready()
        with mock.patch.object(bridge, 'saved_connections', side_effect=bridge.LegacyRestartRequired('private-sentinel')):
            result = self.session.handle(request('tools/call', {'name': 'mi_connection_status'}))['result']
        self.assertTrue(result['isError'])
        self.assertIn('Restart this bridge process', result['content'][0]['text'])
        self.assertNotIn('private-sentinel', json.dumps(result))

    def test_internal_handler_failure_uses_internal_error(self):
        session = protocol.Session(mock.Mock(side_effect=RuntimeError('private-sentinel')))
        reply = session.handle(request('ping'))
        self.assertEqual(reply['error']['code'], -32603)
        self.assertNotIn('private-sentinel', json.dumps(reply))


class InputSchemaTests(unittest.TestCase):
    def test_type_checks_do_not_confuse_booleans_with_numbers(self):
        for schema, values in (({'type': 'integer'}, [True, False, '1', 1.5]),
                               ({'type': 'number'}, [True, False, '1']),
                               ({'type': 'boolean'}, [0, 1, 'true'])):
            for value in values:
                with self.subTest(schema=schema, value=value), self.assertRaises(protocol.InputValidationError):
                    protocol.validate_input(value, schema)
        protocol.validate_input(1.0, {'type': 'integer'})
        protocol.validate_input(10 ** 1000, {'type': 'integer'})

    def test_enum_and_const_use_json_equality(self):
        for schema in ({'enum': [1]}, {'const': {'value': 1}}):
            with self.assertRaises(protocol.InputValidationError):
                protocol.validate_input(True if 'enum' in schema else {'value': True}, schema)
        protocol.validate_input(1.0, {'enum': [1]})

    def test_object_additional_properties_and_size_bounds(self):
        schema = {'type': 'object', 'minProperties': 1, 'maxProperties': 2,
                  'additionalProperties': {'type': 'string', 'minLength': 1, 'maxLength': 2}}
        protocol.validate_input({'a': 'ok'}, schema)
        for value in ({}, {'a': '', 'b': 'ok'}, {'a': 1}, {'a': 'x', 'b': 'x', 'c': 'x'}):
            with self.subTest(value=value), self.assertRaises(protocol.InputValidationError):
                protocol.validate_input(value, schema)

    def test_numeric_and_array_bounds(self):
        schema = {'type': 'array', 'minItems': 1, 'maxItems': 2,
                  'items': {'type': 'number', 'minimum': 0, 'maximum': 10}}
        protocol.validate_input([0, 10], schema)
        for value in ([], [11], [-1], [0, 1, 2], [True]):
            with self.subTest(value=value), self.assertRaises(protocol.InputValidationError):
                protocol.validate_input(value, schema)
        for value in (0, 10):
            with self.assertRaises(protocol.InputValidationError):
                protocol.validate_input(value, {'type': 'number', 'exclusiveMinimum': 0, 'exclusiveMaximum': 10})

    def test_unknown_schema_constraints_fail_closed_even_in_absent_property(self):
        with self.assertRaises(protocol.UnsupportedSchemaError):
            protocol.validate_input({}, {'type': 'object', 'properties': {'optional': {'$ref': 'https://example.invalid/schema'}}})


class StdioTests(unittest.TestCase):
    def run_stream(self, content):
        output = io.StringIO()
        protocol.serve(bridge.response, io.BytesIO(content), output)
        return [json.loads(line) for line in output.getvalue().splitlines()]

    def test_malformed_json_recovery_and_nonstandard_numbers(self):
        for frame in (b'{bad json', b'\xff', b'{"jsonrpc":"2.0","id":1,"id":2,"method":"ping"}',
                      b'{"x":NaN}', b'{"x":Infinity}', b'{"x":1e400}'):
            with self.subTest(frame=frame):
                replies = self.run_stream(frame + b'\n' + wire([request('ping', ident=9)]))
                self.assertEqual(replies[0]['error']['code'], -32700)
                self.assertIsNone(replies[0]['id'])
                self.assertEqual(replies[1], {'jsonrpc': '2.0', 'id': 9, 'result': {}})

    def test_oversized_frame_is_bounded_and_does_not_consume_next_message(self):
        frame = b' ' * (protocol.MAX_INPUT_BYTES * 3) + b'\n'
        replies = self.run_stream(frame + wire([request('ping', ident=9)]))
        self.assertEqual(len(replies), 2)
        self.assertEqual(replies[0]['error']['code'], -32600)
        self.assertEqual(replies[1]['id'], 9)

    def test_nesting_limit_rejects_deep_input_without_counting_string_braces(self):
        deep = b'[' * (protocol.MAX_JSON_DEPTH + 1) + b'0' + b']' * (protocol.MAX_JSON_DEPTH + 1) + b'\n'
        replies = self.run_stream(deep + wire([request('ping', {'_meta': {'text': '[' * 1000}}, ident=9)]))
        self.assertEqual(replies[0]['error']['code'], -32600)
        self.assertEqual(replies[1]['result'], {})

    def test_actual_server_handshake_and_offline_runtime_info(self):
        transcript = wire([initialize(), initialized(), request('tools/list', ident=2),
                           request('tools/call', {'name': 'mi_runtime_info'}, ident=3)])
        environment = {key: value for key, value in os.environ.items() if not key.startswith('MI_')}
        process = subprocess.run([sys.executable, str(ROOT / 'src' / 'bridge.py'), 'serve'],
                                 input=transcript, capture_output=True, cwd=ROOT, env=environment, timeout=10)
        self.assertEqual(process.returncode, 0, process.stderr.decode('utf-8'))
        replies = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual([item['id'] for item in replies], [1, 2, 3])
        self.assertIn('mi_runtime_info', [item['name'] for item in replies[1]['result']['tools']])
        self.assertFalse(replies[2]['result']['isError'])
        self.assertEqual(process.stderr, b'')

    def test_python_native_and_child_stdout_do_not_corrupt_protocol(self):
        code = '''import os, subprocess, sys
from src import bridge
def noisy_connections():
    print('synthetic-python-noise', flush=True)
    os.write(1, b'synthetic-native-noise\\n')
    subprocess.run([sys.executable, '-c', "print('synthetic-child-noise')"], check=True)
    return [('drive', 'synthetic', None)]
bridge.saved_connections = noisy_connections
bridge.serve()
'''
        transcript = wire([initialize(), initialized(),
                           request('tools/call', {'name': 'mi_connection_status'}, ident=2),
                           request('ping', ident=3)])
        process = subprocess.run([sys.executable, '-c', code], input=transcript,
                                 capture_output=True, cwd=ROOT, timeout=10)
        self.assertEqual(process.returncode, 0, process.stderr.decode('utf-8'))
        replies = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual([item['id'] for item in replies], [1, 2, 3])
        self.assertEqual(json.loads(replies[1]['result']['content'][0]['text']), ['drive'])
        for marker in (b'synthetic-python-noise', b'synthetic-native-noise', b'synthetic-child-noise'):
            self.assertIn(marker, process.stderr)
            self.assertNotIn(marker, process.stdout)

    def test_subprocess_unicode_arguments_ids_and_results_round_trip(self):
        code = '''from src import bridge
bridge.historical_search = lambda values: {'query': values['query'], 'title': 'Bộ nhớ Mi 🍜'}
bridge.serve()
'''
        transcript = wire([initialize(), initialized(), request('tools/call', {
            'name': 'mi_search_history', 'arguments': {'query': 'cà phê', 'category': 'memory'},
        }, ident='kiểm-tra-Ức')])
        process = subprocess.run([sys.executable, '-c', code], input=transcript,
                                 capture_output=True, cwd=ROOT, timeout=10)
        self.assertEqual(process.returncode, 0, process.stderr.decode('utf-8'))
        replies = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual(replies[-1]['id'], 'kiểm-tra-Ức')
        self.assertEqual(json.loads(replies[-1]['result']['content'][0]['text']),
                         {'query': 'cà phê', 'title': 'Bộ nhớ Mi 🍜'})
        self.assertEqual(process.stderr, b'')


if __name__ == '__main__':
    unittest.main()
