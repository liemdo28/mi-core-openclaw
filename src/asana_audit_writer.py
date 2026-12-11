"""Scoped write adapter for one synthetic Asana audit task per run ID."""
from contextlib import closing
from datetime import datetime, timezone
import json
import re
import sqlite3
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener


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
        if item['gid'] != task or item['name'] != name or self.project not in {p['gid'] for p in item['projects']}:
            raise PermissionError('Task does not match the receipt and approved project')
        if item.get('assignee'):
            raise PermissionError('Audit task has an assignee')
        return item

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

    def _record(self, db, run, stage, item):
        receipt = {key: item.get(key) for key in ('gid', 'permalink_url', 'name', 'due_at')}
        receipt.update(run_id=run, stage=stage, project_gid=self.project)
        db.execute('UPDATE audit SET gid=?, receipt=? WHERE run=?', (item['gid'], json.dumps(receipt), run))
        db.commit()
        return receipt

    def run(self, operation, run_id, due_at):
        if operation not in ('create', 'update') or not isinstance(run_id, str) or not RUN.fullmatch(run_id):
            raise ValueError('Invalid audit operation or run ID')
        due = instant(due_at)
        name = 'MI-AUDIT-TASK-' + run_id
        notes = 'Synthetic Mi Javis acceptance test.'
        if operation == 'update':
            notes += ' Update verified on the same task.'
        wanted = {'notes': notes, 'due_at': due}
        with closing(sqlite3.connect(self.receipt_db, timeout=35)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS audit(run TEXT PRIMARY KEY, project TEXT NOT NULL, gid TEXT, receipt TEXT)')
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT project,gid,receipt FROM audit WHERE run=?', (run_id,)).fetchone()
            if row and row[0] != self.project:
                raise PermissionError('Run ID is already bound to another project')
            if operation == 'create':
                if row is None:
                    if self._find(name):
                        raise UncertainWrite('Matching task already exists; operator reconciliation required')
                    db.execute('INSERT INTO audit(run,project) VALUES(?,?)', (run_id, self.project))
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
    'description': 'Create or update a synthetic audit task in the single Asana test project approved by the operator.',
    'inputSchema': {
        'type': 'object', 'additionalProperties': False,
        'required': ['operation', 'run_id', 'due_at'],
        'properties': {
            'operation': {'type': 'string', 'enum': ['create', 'update']},
            'run_id': {'type': 'string', 'pattern': RUN.pattern},
            'due_at': {'type': 'string', 'format': 'date-time'},
        },
    },
}


def main():
    import os
    from pathlib import Path
    import sys

    sys.stdout.reconfigure(encoding='utf-8')
    writer = None
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except ValueError:
            continue
        if not isinstance(request, dict) or 'id' not in request:
            continue
        reply = {'jsonrpc': '2.0', 'id': request['id']}
        method = request.get('method')
        params = request.get('params', {})
        try:
            if method == 'initialize':
                result = {'protocolVersion': params.get('protocolVersion', '2025-11-25'),
                          'serverInfo': {'name': 'mi-asana-audit', 'version': '0.1.0'}, 'capabilities': {'tools': {}}}
            elif method == 'tools/list':
                result = {'tools': [TOOL]}
            elif method == 'ping':
                result = {}
            elif method == 'tools/call' and params.get('name') == TOOL['name']:
                arguments = params.get('arguments') or {}
                approved_run = os.environ.get('MI_ASANA_APPROVED_RUN_ID', '')
                if not isinstance(arguments, dict) or not RUN.fullmatch(approved_run) or arguments.get('run_id') != approved_run:
                    raise PermissionError('The operator must explicitly approve this audit run ID')
                if writer is None:
                    project = os.environ.get('MI_ASANA_APPROVED_TEST_PROJECT', '')
                    if not GID.fullmatch(project):
                        raise PermissionError('An approved Asana test project is required')
                    directory = Path(os.environ['MI_ASANA_AUDIT_STATE']).resolve(strict=True)
                    if not directory.is_dir():
                        raise ValueError('Audit state must be a private directory')
                    legacy = Path(os.environ['MI_LEGACY_ROOT']).resolve(strict=True)
                    sys.path.insert(0, str(legacy / 'scripts'))
                    writer = AuditWriter(AsanaAPI(legacy, os.environ['MI_ASANA_AUDIT_ACCOUNT']),
                                         directory / 'asana-task-receipts.sqlite', project)
                receipt = writer.run(**arguments)
                result = {'content': [{'type': 'text', 'text': json.dumps(receipt, ensure_ascii=False)}]}
            else:
                raise ValueError('Unsupported audit request')
            reply['result'] = result
        except (PermissionError, ValueError, TypeError, RuntimeError, OSError, KeyError, sqlite3.Error) as error:
            reply['result'] = {'isError': True, 'content': [{'type': 'text',
                               'text': str(error) if isinstance(error, UncertainWrite) else type(error).__name__}]}
        print(json.dumps(reply, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
