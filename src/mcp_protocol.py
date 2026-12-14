"""Small, synchronous MCP 2025-11-25 stdio boundary for this bridge.

Only initialize, ping, tools/list and tools/call are served. There is no HTTP,
JSON-RPC batching, server-initiated request, or MCP task implementation. The
input validator implements the vocabulary used by our own tool schemas, not a
general JSON Schema service; unsupported schema keywords fail closed.
"""

from contextlib import contextmanager, redirect_stdout
import json
import math
import os
import re
import sys


PROTOCOL_VERSION = '2025-11-25'
SUPPORTED_PROTOCOL_VERSIONS = (PROTOCOL_VERSION,)
MAX_INPUT_BYTES = 64 * 1024
MAX_JSON_DEPTH = 32


class JsonRpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class InputValidationError(ValueError):
    """A known tool's arguments fail its declared input schema."""


class UnsupportedSchemaError(ValueError):
    """A developer added a schema outside this validator's supported subset."""


def error_response(ident, code, message):
    return {'jsonrpc': '2.0', 'id': ident,
            'error': {'code': code, 'message': message}}


def valid_id(value):
    return type(value) in (str, int)


def validate_request(request):
    if (not isinstance(request, dict) or request.get('jsonrpc') != '2.0'
            or not isinstance(request.get('method'), str)
            or 'result' in request or 'error' in request
            or ('id' in request and not valid_id(request['id']))):
        raise JsonRpcError(-32600, 'Invalid Request')
    if not isinstance(request.get('params', {}), dict):
        raise JsonRpcError(-32602, 'MCP params must be an object')
    if '_meta' in request.get('params', {}) and not isinstance(request['params']['_meta'], dict):
        raise JsonRpcError(-32602, 'MCP _meta must be an object')
    return request['method'], request.get('params', {})


def validate_initialize(params):
    if not {'protocolVersion', 'capabilities', 'clientInfo'} <= params.keys():
        raise JsonRpcError(-32602, 'initialize requires protocolVersion, capabilities and clientInfo')
    if (not isinstance(params['protocolVersion'], str)
            or not 1 <= len(params['protocolVersion']) <= 64
            or not isinstance(params['capabilities'], dict)
            or not isinstance(params['clientInfo'], dict)):
        raise JsonRpcError(-32602, 'Invalid initialize parameters')
    client = params['clientInfo']
    if any(not isinstance(client.get(key), str) or not client[key] for key in ('name', 'version')):
        raise JsonRpcError(-32602, 'clientInfo requires name and version strings')
    requested = params['protocolVersion']
    return requested if requested in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION


_SCHEMA_KEYS = frozenset({
    'type', 'properties', 'required', 'additionalProperties', 'minProperties',
    'maxProperties', 'minLength', 'maxLength', 'pattern', 'enum', 'const',
    'minimum', 'maximum', 'exclusiveMinimum', 'exclusiveMaximum', 'items',
    'minItems', 'maxItems', 'description', 'title', 'default', '$schema',
})
_TYPES = frozenset({'object', 'array', 'string', 'boolean', 'integer', 'number', 'null'})


def check_schema(schema):
    """Reject unsupported constraints instead of silently ignoring them."""
    if type(schema) is bool:
        return
    if not isinstance(schema, dict) or set(schema) - _SCHEMA_KEYS:
        raise UnsupportedSchemaError('Unsupported input schema keyword')
    if schema.get('$schema', 'https://json-schema.org/draft/2020-12/schema') not in (
            'https://json-schema.org/draft/2020-12/schema',
            'https://json-schema.org/draft/2020-12/schema#'):
        raise UnsupportedSchemaError('Unsupported input schema dialect')
    expected = schema.get('type')
    types = expected if isinstance(expected, list) else [expected]
    if expected is not None and (not types or any(not isinstance(value, str) or value not in _TYPES for value in types)):
        raise UnsupportedSchemaError('Unsupported input schema type')
    properties = schema.get('properties', {})
    if not isinstance(properties, dict):
        raise UnsupportedSchemaError('Invalid schema properties')
    for child in properties.values():
        check_schema(child)
    for key in ('additionalProperties', 'items'):
        if key in schema:
            check_schema(schema[key])
    required = schema.get('required', [])
    if not isinstance(required, list) or any(not isinstance(key, str) for key in required):
        raise UnsupportedSchemaError('Invalid schema required fields')
    for key in ('minProperties', 'maxProperties', 'minLength', 'maxLength', 'minItems', 'maxItems'):
        if key in schema and (type(schema[key]) is not int or schema[key] < 0):
            raise UnsupportedSchemaError('Invalid schema length bound')
    for key in ('minimum', 'maximum', 'exclusiveMinimum', 'exclusiveMaximum'):
        if key in schema and (type(schema[key]) not in (int, float)
                              or (type(schema[key]) is float and not math.isfinite(schema[key]))):
            raise UnsupportedSchemaError('Invalid schema numeric bound')
    if 'enum' in schema and (not isinstance(schema['enum'], list) or not schema['enum']):
        raise UnsupportedSchemaError('Invalid schema enum')
    if 'pattern' in schema:
        try:
            re.compile(schema['pattern'])
        except (TypeError, re.error) as error:
            raise UnsupportedSchemaError('Unsupported schema pattern') from error


def _json_equal(left, right):
    # Python otherwise considers True == 1, contrary to JSON Schema equality.
    if type(left) is bool or type(right) is bool:
        return type(left) is type(right) and left == right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_json_equal(left[key], right[key]) for key in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right))
    if type(left) in (int, float) and type(right) in (int, float):
        return left == right
    return type(left) is type(right) and left == right


def _matches_type(value, expected):
    if expected == 'object':
        return isinstance(value, dict)
    if expected == 'array':
        return isinstance(value, list)
    if expected == 'string':
        return isinstance(value, str)
    if expected == 'boolean':
        return type(value) is bool
    if expected == 'null':
        return value is None
    if expected in ('integer', 'number'):
        return (type(value) in (int, float) and (type(value) is int or math.isfinite(value))
                and (expected == 'number' or value % 1 == 0))
    return False


def validate_input(value, schema, path='arguments', *, _checked=False):
    if not _checked:
        check_schema(schema)
    if schema is True:
        return
    if schema is False:
        raise InputValidationError(f'{path} is not accepted')
    expected = schema.get('type')
    types = expected if isinstance(expected, list) else [expected]
    if expected is not None and not any(_matches_type(value, kind) for kind in types):
        raise InputValidationError(f'{path} has an incorrect JSON type')
    if 'enum' in schema and not any(_json_equal(value, choice) for choice in schema['enum']):
        raise InputValidationError(f'{path} must use a declared enum value')
    if 'const' in schema and not _json_equal(value, schema['const']):
        raise InputValidationError(f'{path} must match the declared constant')
    if isinstance(value, dict):
        if not set(schema.get('required', [])) <= value.keys():
            raise InputValidationError(f'{path} is missing required properties')
        _length_bounds(value, schema, path, 'Properties')
        properties = schema.get('properties', {})
        for key, item in value.items():
            child = properties.get(key, schema.get('additionalProperties', True))
            # Do not reflect arbitrary account aliases or user keys in errors.
            child_path = f'{path}.{key}' if key in properties else f'{path}[property]'
            validate_input(item, child, child_path, _checked=True)
    elif isinstance(value, str):
        _length_bounds(value, schema, path, 'Length')
        if 'pattern' in schema and re.search(schema['pattern'], value) is None:
            raise InputValidationError(f'{path} does not match the required format')
    elif isinstance(value, list):
        _length_bounds(value, schema, path, 'Items')
        if 'items' in schema:
            for item in value:
                validate_input(item, schema['items'], f'{path}[item]', _checked=True)
    elif type(value) in (int, float):
        if type(value) is float and not math.isfinite(value):
            raise InputValidationError(f'{path} must be a finite number')
        comparisons = {'minimum': lambda n: value >= n, 'maximum': lambda n: value <= n,
                       'exclusiveMinimum': lambda n: value > n, 'exclusiveMaximum': lambda n: value < n}
        for key, comparison in comparisons.items():
            if key in schema and not comparison(schema[key]):
                raise InputValidationError(f'{path} is outside the declared numeric bounds')


def _length_bounds(value, schema, path, suffix):
    if len(value) < schema.get('min' + suffix, 0):
        raise InputValidationError(f'{path} is shorter than its declared minimum')
    if 'max' + suffix in schema and len(value) > schema['max' + suffix]:
        raise InputValidationError(f'{path} exceeds its declared maximum')


def tool_error(message):
    return {'content': [{'type': 'text', 'text': message}], 'isError': True}


def parse_message(line):
    """Strict UTF-8/JSON with a depth bound before the recursive JSON parser."""
    try:
        if isinstance(line, bytes):
            line = line.decode('utf-8', errors='strict')
        depth = 0
        in_string = escaped = False
        for char in line:
            if in_string:
                if escaped:
                    escaped = False
                elif char == '\\':
                    escaped = True
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char in '{[':
                depth += 1
                if depth > MAX_JSON_DEPTH:
                    raise JsonRpcError(-32600, 'JSON nesting limit exceeded')
            elif char in '}]':
                depth -= 1

        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('Duplicate JSON member')
                result[key] = value
            return result

        def finite_float(value):
            number = float(value)
            if not math.isfinite(number):
                raise ValueError('Non-finite JSON number')
            return number

        def reject_constant(value):
            raise ValueError('Non-standard JSON constant')

        return json.loads(line, object_pairs_hook=unique_object,
                          parse_float=finite_float, parse_constant=reject_constant)
    except (UnicodeError, ValueError, RecursionError) as error:
        raise JsonRpcError(-32700, 'Parse error') from error


class Session:
    def __init__(self, handler):
        self.handler = handler
        self.phase = 'new'

    def handle(self, request):
        ident = request.get('id') if isinstance(request, dict) and valid_id(request.get('id')) else None
        notification = (isinstance(request, dict) and 'id' not in request
                        and request.get('jsonrpc') == '2.0' and isinstance(request.get('method'), str)
                        and 'result' not in request and 'error' not in request)
        try:
            method, params = validate_request(request)
            if notification:
                if (method == 'notifications/initialized' and self.phase == 'initializing'
                        and not set(params) - {'_meta'}):
                    self.phase = 'ready'
                # A request method without an ID must never execute a tool.
                return None
            if method == 'initialize' and self.phase != 'new':
                raise JsonRpcError(-32600, 'Session already initialized')
            if method in ('tools/list', 'tools/call') and self.phase != 'ready':
                raise JsonRpcError(-32000, 'Complete the MCP initialization handshake first')
            result = self.handler(request)
            if method == 'initialize':
                self.phase = 'initializing'
            return {'jsonrpc': '2.0', 'id': ident, 'result': result}
        except JsonRpcError as error:
            return None if notification else error_response(ident, error.code, error.message)
        except Exception:
            # Adapter/config exception details may contain secrets or paths.
            return None if notification else error_response(ident, -32603, 'Internal error')


@contextmanager
def _windows_stdout(output_fd, error_fd):
    """Keep the Win32 process handle table in sync with CRT redirection."""
    if os.name != 'nt':
        yield
        return
    import ctypes
    from ctypes import wintypes
    import msvcrt

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetStdHandle.argtypes = (wintypes.DWORD,)
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.SetStdHandle.argtypes = (wintypes.DWORD, wintypes.HANDLE)
    kernel.SetStdHandle.restype = wintypes.BOOL
    standard_output = wintypes.DWORD(-11)
    original = kernel.GetStdHandle(standard_output)
    aliases_crt = original == msvcrt.get_osfhandle(output_fd)

    def set_handle(handle):
        if not kernel.SetStdHandle(standard_output, handle):
            raise ctypes.WinError(ctypes.get_last_error())

    set_handle(msvcrt.get_osfhandle(error_fd))
    try:
        yield
    finally:
        # dup2 closes the old CRT handle; use its restored replacement if the
        # original process-table entry was an alias of that handle.
        set_handle(msvcrt.get_osfhandle(output_fd) if aliases_crt else original)


@contextmanager
def protocol_stdout():
    """Keep Python prints and inherited OS stdout out of the wire stream.

    Trusted native code that caches a separate output handle can bypass this;
    this routing is not isolation or a sandbox for the private adapters.
    """
    output = sys.stdout
    try:
        output_fd = output.fileno()
        error_fd = sys.stderr.fileno()
    except (AttributeError, OSError, ValueError):
        with redirect_stdout(sys.stderr):
            yield output
        return
    output.flush()
    saved_fd = os.dup(output_fd)
    try:
        with os.fdopen(os.dup(saved_fd), 'w', encoding='utf-8', newline='\n', buffering=1) as protocol:
            with _windows_stdout(output_fd, error_fd):
                try:
                    os.dup2(error_fd, output_fd)
                    with redirect_stdout(sys.stderr):
                        yield protocol
                finally:
                    os.dup2(saved_fd, output_fd)
    finally:
        os.close(saved_fd)


def serve(handler, input_stream=None, output_stream=None):
    stream = input_stream if input_stream is not None else getattr(sys.stdin, 'buffer', sys.stdin)
    session = Session(handler)

    def run(output):
        while True:
            line = stream.readline(MAX_INPUT_BYTES + 1)
            if not line:
                return
            newline = b'\n' if isinstance(line, bytes) else '\n'
            try:
                length = len(line) if isinstance(line, bytes) else len(line.encode('utf-8'))
                if length > MAX_INPUT_BYTES:
                    # Discard one overlong frame in bounded chunks, then recover.
                    while line and not line.endswith(newline):
                        line = stream.readline(MAX_INPUT_BYTES + 1)
                    raise JsonRpcError(-32600, 'Request size limit exceeded')
                reply = session.handle(parse_message(line))
            except JsonRpcError as error:
                reply = error_response(None, error.code, error.message)
            if reply is not None:
                try:
                    encoded = json.dumps(reply, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
                except (ValueError, TypeError, RecursionError):
                    encoded = json.dumps(error_response(reply.get('id'), -32603, 'Internal error'))
                output.write(encoded + '\n')
                output.flush()

    if output_stream is None:
        with protocol_stdout() as output:
            run(output)
    else:
        with redirect_stdout(sys.stderr):
            run(output_stream)
