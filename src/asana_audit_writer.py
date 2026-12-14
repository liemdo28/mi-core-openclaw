"""Scoped write adapter for one synthetic Asana audit task per run ID."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

if __package__:
    from . import mcp_protocol
else:
    import mcp_protocol


FIELDS = 'gid,name,notes,due_at,permalink_url,projects.gid,assignee.gid'
GID = re.compile(r'[0-9]{3,30}')
RUN = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]{2,39}')


class UncertainWrite(RuntimeError):
    pass


def instant(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError('Due time must be an ISO 8601 date-time')
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError('Due time requires an ISO 8601 offset')
    return parsed.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


class AsanaAPI:
    def __init__(self, legacy_root, account):
        import connected_services as services
        from gmail_local import NoRedirect

        folder = services.location(legacy_root, 'asana', account)
        meta = json.loads((folder / 'account.json').read_bytes())
        secret = json.loads(services.protect((folder / 'token.dpapi').read_bytes(), decrypt=True))
        if meta['connection_id'] != secret['connection_id'] or meta['provider'] != 'asana':
            raise PermissionError('Saved Asana account identity mismatch')
        self._token = secret['token']
        self._opener = build_opener(ProxyHandler({}), NoRedirect())

    def __call__(self, method, route, *, data=None, params=None):
        query = urlencode({'opt_fields': FIELDS, **(params or {})})
        request = Request('https://app.asana.com/api/1.0' + route + '?' + query,
                          data=None if data is None else json.dumps({'data': data}).encode(), method=method,
                          headers={'Authorization': 'Bearer ' + self._token, 'Content-Type': 'application/json'})
        try:
            with self._opener.open(request, timeout=20) as response:
                body = response.read(1_500_001)
                if len(body) > 1_500_000:
                    raise ValueError('Asana response exceeds limit')
                return json.loads(body)
        except HTTPError as exc:
            if method != 'GET' and (exc.code >= 500 or exc.code == 408):
                raise UncertainWrite(f'Asana write HTTP {exc.code}') from None
            raise RuntimeError(f'Asana HTTP {exc.code}') from None
        except (OSError, ValueError) as exc:
            if method != 'GET':
                raise UncertainWrite('Asana did not return a usable write response') from None
            raise RuntimeError('Asana read failed') from exc


class AuditWriter:
    def __init__(self, api, receipt_db, approved_project):
        if not isinstance(approved_project, str) or not GID.fullmatch(approved_project):
            raise PermissionError('A specifically approved test project GID is required')
        self.api = api
        self.receipt_db = receipt_db
        self.project = approved_project

    def _read(self, task, name):
        if not isinstance(task, str) or not GID.fullmatch(task):
            raise ValueError('Invalid task GID')
        item = self.api('GET', f'/tasks/{task}')['data']
        if (item['gid'] != task or item['name'] != name
                or {project['gid'] for project in item['projects']} != {self.project}):
            raise PermissionError('Task does not match the receipt and approved project')
        if 'assignee' not in item or item['assignee'] is not None:
            raise PermissionError('Audit task must be verified unassigned')
        return item

    def _principal(self):
        principal = self.api('GET', '/users/me', params={'opt_fields': 'gid'})['data'].get('gid')
        if not isinstance(principal, str) or not GID.fullmatch(principal):
            raise PermissionError('Asana account could not be verified')
        return principal

    def _find(self, name):
        matches, offset = [], None
        for _ in range(10):
            params = {'limit': 100, 'opt_fields': 'gid,name'}
            if offset:
                params['offset'] = offset
            page = self.api('GET', f'/projects/{self.project}/tasks', params=params)
            matches += [task['gid'] for task in page['data'] if task['name'] == name]
            next_page = page.get('next_page')
            if not next_page:
                break
            offset = next_page.get('offset')
            if not isinstance(offset, str) or not offset:
                raise UncertainWrite('Project returned an unusable pagination cursor')
        else:
            raise UncertainWrite('Project readback was incomplete')
        if len(matches) > 1:
            raise UncertainWrite('More than one matching task; operator reconciliation required')
        return matches[0] if matches else None

    def _receipt(self, run, stage, item):
        receipt = {key: item.get(key) for key in ('gid', 'permalink_url', 'name', 'due_at')}
        receipt.update(run_id=run, stage=stage, project_gid=self.project)
        return receipt

    def _record(self, db, run, stage, item):
        receipt = self._receipt(run, stage, item)
        db.execute('UPDATE audit SET gid=?, receipt=? WHERE run=?', (item['gid'], json.dumps(receipt), run))
        db.commit()
        return receipt

    def run(self, operation, run_id, due_at=None):
        if operation not in ('create', 'read', 'update') or not isinstance(run_id, str) or not RUN.fullmatch(run_id):
            raise ValueError('Invalid audit operation or run ID')
        if operation == 'read' and due_at is not None:
            raise ValueError('The read operation does not accept a due time')
        due = None if operation == 'read' else instant(due_at)
        name = 'MI-AUDIT-TASK-' + run_id
        notes = 'Synthetic Mi Javis acceptance test.'
        if operation == 'update':
            notes += ' Update verified on the same task.'
        wanted = {'notes': notes, 'due_at': due}
        with closing(sqlite3.connect(self.receipt_db, timeout=35)) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS audit('
                       'run TEXT PRIMARY KEY, project TEXT NOT NULL, principal TEXT, gid TEXT, receipt TEXT)')
            if not any(column[1] == 'principal' for column in db.execute('PRAGMA table_info(audit)')):
                db.execute('ALTER TABLE audit ADD COLUMN principal TEXT')
            principal = self._principal()
            row = db.execute('SELECT project,gid,receipt,principal FROM audit WHERE run=?', (run_id,)).fetchone()
            if row and (row[0] != self.project or row[3] != principal):
                raise PermissionError('Run ID is not bound to this project and authenticated Asana account')
            if operation == 'read':
                if not row or not row[1] or not row[2]:
                    raise ValueError('Read requires a reconciled task receipt')
                return self._receipt(run_id, 'read', self._read(row[1], name))
            if operation == 'create':
                if row is None:
                    if self._find(name):
                        raise UncertainWrite('Matching task already exists; operator reconciliation required')
                    db.execute('INSERT INTO audit(run,project,principal) VALUES(?,?,?)',
                               (run_id, self.project, principal))
                    db.commit()  # Durable reservation before any request might be sent.
                    db.execute('BEGIN IMMEDIATE')
                    try:
                        found = self.api('POST', '/tasks', data={'name': name, 'projects': [self.project], **wanted})['data']['gid']
                    except (UncertainWrite, KeyError, TypeError):
                        found = self._find(name)
                        if not found:
                            raise UncertainWrite('Creation unresolved after readback; automatic duplicate creation suppressed') from None
                else:
                    if row[2] and json.loads(row[2])['stage'] == 'updated':
                        raise ValueError('This run was already updated')
                    found = row[1] or self._find(name)
                    if not found:
                        raise UncertainWrite('Previous creation unresolved; no second POST')
                item = self._read(found, name)
                self._verify(item, wanted)
                return self._record(db, run_id, 'created', item)

            if not row or not row[1]:
                raise ValueError('Update requires a reconciled creation receipt')
            task = row[1]
            before = self._read(task, name)
            if not self._matches(before, wanted):
                try:
                    self.api('PUT', f'/tasks/{task}', data=wanted)
                except UncertainWrite:
                    seen = self._read(task, name)
                    if not self._matches(seen, wanted):
                        if any(seen.get(k) != before.get(k) for k in wanted):
                            raise UncertainWrite('Task changed concurrently; update not retried') from None
                        try:
                            self.api('PUT', f'/tasks/{task}', data=wanted)
                        except UncertainWrite:
                            pass  # The final GET below determines the outcome.
            item = self._read(task, name)
            self._verify(item, wanted)
            return self._record(db, run_id, 'updated', item)

    @staticmethod
    def _matches(item, wanted):
        return item.get('notes') == wanted['notes'] and bool(item.get('due_at')) and instant(item['due_at']) == wanted['due_at']

    def _verify(self, item, wanted):
        if not self._matches(item, wanted) or not item.get('permalink_url'):
            raise UncertainWrite('Task readback did not match requested fields')


TOOL = {
    'name': 'mi_asana_audit_task',
    'description': ('Create, read back, or update the single synthetic Asana task for an approved audit run. '
                    'Read uses the task ID already recorded for the run. Create and update require due_at.'),
    'inputSchema': {
        'type': 'object', 'additionalProperties': False,
        'required': ['operation', 'run_id'],
        'properties': {
            'operation': {'type': 'string', 'enum': ['create', 'read', 'update']},
            'run_id': {'type': 'string', 'pattern': RUN.pattern},
            'due_at': {'type': 'string', 'description': 'ISO 8601 date-time with an offset', 'maxLength': 40},
        },
    },
}


def configured_writer():
    project = os.environ.get('MI_ASANA_APPROVED_TEST_PROJECT', '')
    if not GID.fullmatch(project):
        raise PermissionError('An approved Asana test project is required')
    directory = Path(os.environ['MI_ASANA_AUDIT_STATE']).resolve(strict=True)
    if not directory.is_dir():
        raise ValueError('Audit state must be a private directory')
    legacy = Path(os.environ['MI_LEGACY_ROOT']).resolve(strict=True)
    sys.path.insert(0, str(legacy / 'scripts'))
    try:
        api = AsanaAPI(legacy, os.environ['MI_ASANA_AUDIT_ACCOUNT'])
    finally:
        sys.path.pop(0)
    return AuditWriter(api, directory / 'asana-task-receipts.sqlite', project)


def response(request):
    method, params = mcp_protocol.validate_request(request)
    if method == 'initialize':
        return {'protocolVersion': mcp_protocol.validate_initialize(params),
                'serverInfo': {'name': 'mi-asana-audit', 'version': '0.3.0'},
                'capabilities': {'tools': {}},
                'instructions': ('In OpenClaw Code Mode, search the catalog for mi_asana_audit_task and call the '
                                 'matching MCP handle. Use one approved run ID for create, read, update, and read. '
                                 'Compare task IDs and due times after each step. Supply due_at only for writes.')}
    if method in ('ping', 'tools/list'):
        if set(params) - {'_meta'}:
            raise mcp_protocol.JsonRpcError(-32602, 'Unexpected parameters')
        return {} if method == 'ping' else {'tools': [TOOL]}
    if method != 'tools/call':
        raise mcp_protocol.JsonRpcError(-32601, 'Method not found')
    if set(params) - {'name', 'arguments', '_meta'} or params.get('name') != TOOL['name']:
        raise mcp_protocol.JsonRpcError(-32602, 'Unknown tool or invalid tool call')
    try:
        arguments = params.get('arguments', {})
        mcp_protocol.validate_input(arguments, TOOL['inputSchema'])
        approved_run = os.environ.get('MI_ASANA_APPROVED_RUN_ID', '')
        if not RUN.fullmatch(approved_run) or arguments['run_id'] != approved_run:
            raise PermissionError('The operator must explicitly approve this audit run ID')
        if arguments['operation'] == 'read':
            if 'due_at' in arguments:
                raise ValueError('The read operation does not accept a due time')
        else:
            instant(arguments.get('due_at'))
        receipt = configured_writer().run(**arguments)
        return {'content': [{'type': 'text', 'text': json.dumps(receipt, ensure_ascii=False)}]}
    except (PermissionError, ValueError, TypeError, RuntimeError, OSError, KeyError, sqlite3.Error) as error:
        return mcp_protocol.tool_error(str(error) if isinstance(error, UncertainWrite) else type(error).__name__)


if __name__ == '__main__':
    mcp_protocol.serve(response)
