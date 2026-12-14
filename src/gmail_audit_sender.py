"""One operator-approved Gmail self-send for a synthetic acceptance run."""
import json
import os
from pathlib import Path
import re
import sys

if __package__:
    from . import mcp_protocol
else:
    import mcp_protocol


RUN = re.compile(r'[a-z0-9][a-z0-9-]{2,39}')
TOOL = {
    'name': 'mi_gmail_audit_send',
    'description': 'Send one synthetic test email from and to the same approved Gmail account.',
    'inputSchema': {
        'type': 'object', 'additionalProperties': False, 'required': ['run_id'],
        'properties': {'run_id': {'type': 'string', 'pattern': RUN.pattern}},
    },
}


def send_self_test(root, state, account, run_id):
    import gmail_inbox
    import gmail_local as mail
    import google_accounts as google

    if not RUN.fullmatch(run_id):
        raise ValueError('Invalid audit run ID')
    send_account, send_metadata = google.metadata(root, account, 'gmail')
    read_account, read_metadata = google.metadata(root, account, 'gmailread')
    sender = mail.addresses([send_account['sender']], True)[0]
    if sender.casefold() != read_account['sender'].casefold():
        raise PermissionError('Gmail Send and Gmail Read must use the same mailbox')
    read_token = google.access_token(google.credentials(root, account, 'gmailread', read_metadata))
    profile = gmail_inbox.request('/profile', read_token)
    if profile['emailAddress'].casefold() != sender.casefold():
        raise PermissionError('The authenticated Gmail Read mailbox differs from the approved sender')

    run_directory = state / run_id
    # An exclusive, durable reservation prevents duplicate sends across MCP processes.
    # A failed or ambiguous run stays reserved for manual reconciliation.
    try:
        run_directory.mkdir()
    except FileExistsError as exc:
        raise PermissionError('This run already has a send reservation') from exc

    def resolve_draft(relative):
        path = (run_directory / relative).resolve()
        if path.parent != run_directory / 'mail-drafts' or path.suffix != '.json':
            raise PermissionError('Only the audit draft may be accessed')
        return path

    def assert_current():
        if (google.metadata(root, account, 'gmail')[1] != send_metadata
                or google.metadata(root, account, 'gmailread')[1] != read_metadata):
            raise PermissionError('A Gmail account changed during the audit')

    subject = 'MI-GMAIL-SEND-AUDIT-' + run_id
    message = {
        'to': [sender], 'cc': [], 'bcc': [], 'subject': subject,
        'body': 'Synthetic Gmail Send acceptance test for Mi Javis. No action is required.',
        'attachments': [],
    }

    def approve(action, details):
        if (action not in ('gmail_prepare', 'gmail_send') or details['account'] != account
                or details['message'] != message or details.get('from', sender) != sender):
            raise PermissionError('Message differs from the approved self-send')

    draft = mail.prepare(message, root, resolve_draft, approve, assert_current, account)
    result = mail.send(draft['path'], root, resolve_draft, approve, assert_current, account)
    if result.get('status') != 'ACCEPTED_BY_GMAIL':
        raise RuntimeError('Gmail did not confirm acceptance')
    receipt = {
        'run_id': run_id, 'subject': subject, 'status': result['status'],
        'message_id': result['message_id'], 'delivery_verified': False,
    }
    pending = run_directory / 'receipt.pending'
    pending.write_text(json.dumps(receipt), encoding='utf-8')
    pending.replace(run_directory / 'receipt.json')
    return receipt


def configured_send(run_id):
    if run_id != os.environ.get('MI_GMAIL_APPROVED_RUN_ID'):
        raise PermissionError('This audit run is not approved')
    root = Path(os.environ['MI_LEGACY_ROOT']).resolve(strict=True)
    state = Path(os.environ['MI_GMAIL_AUDIT_STATE']).resolve(strict=True)
    if not state.is_dir():
        raise ValueError('Audit state directory is required')
    sys.path.insert(0, str(root / 'scripts'))
    try:
        return send_self_test(root, state, os.environ['MI_GMAIL_AUDIT_ACCOUNT'], run_id)
    finally:
        sys.path.pop(0)


def response(request):
    method, params = mcp_protocol.validate_request(request)
    if method == 'initialize':
        return {'protocolVersion': mcp_protocol.validate_initialize(params),
                'serverInfo': {'name': 'mi-gmail-audit', 'version': '0.1.0'},
                'capabilities': {'tools': {}}}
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
        receipt = configured_send(arguments['run_id'])
    except (PermissionError, ValueError, RuntimeError, OSError, KeyError, TypeError) as error:
        return mcp_protocol.tool_error(type(error).__name__ + ': check the audit reservation before retrying')
    return {'content': [{'type': 'text', 'text': json.dumps(receipt)}]}


if __name__ == '__main__':
    mcp_protocol.serve(response)
