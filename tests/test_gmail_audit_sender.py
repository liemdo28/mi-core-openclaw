import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.gmail_audit_sender import response, send_self_test


class GmailAuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name).resolve()
        self.sender = 'audit@example.invalid'
        self.read_address = self.sender
        self.profile_address = self.sender
        self.mail = Mock()
        self.mail.addresses.side_effect = lambda addresses, required: addresses
        self.mail.prepare.side_effect = self.prepare
        self.mail.send.side_effect = self.send
        google = SimpleNamespace(metadata=self.metadata, access_token=lambda saved: 'fake-token',
                                 credentials=lambda *args: {})
        inbox = SimpleNamespace(request=lambda *args: {'emailAddress': self.profile_address})
        modules = patch.dict('sys.modules', {'gmail_local': self.mail, 'google_accounts': google,
                                             'gmail_inbox': inbox})
        modules.start()
        self.addCleanup(modules.stop)

    def metadata(self, root, account, service):
        address = self.sender if service == 'gmail' else self.read_address
        return {'sender': address}, address.encode()

    def prepare(self, message, root, resolve, approve, current, account):
        self.message = message
        approve('gmail_prepare', {'account': account, 'message': message})
        current()
        return {'path': 'mail-drafts/test.json'}

    def send(self, draft, root, resolve, approve, current, account):
        approve('gmail_send', {'account': account, 'from': self.sender, 'message': self.message})
        current()
        return {'status': 'ACCEPTED_BY_GMAIL', 'message_id': 'fake-message-id'}

    def test_sends_one_fixed_self_test_and_saves_receipt(self):
        receipt = send_self_test(self.state, self.state, 'fixture', 'trial-001')
        self.assertEqual(self.message['to'], [self.sender])
        self.assertEqual(self.message['cc'] + self.message['bcc'] + self.message['attachments'], [])
        self.assertEqual(receipt['status'], 'ACCEPTED_BY_GMAIL')
        self.assertFalse(receipt['delivery_verified'])
        saved = json.loads((self.state / 'trial-001' / 'receipt.json').read_bytes())
        self.assertEqual(receipt, saved)
        with self.assertRaises(PermissionError):
            send_self_test(self.state, self.state, 'fixture', 'trial-001')
        self.mail.send.assert_called_once()

    def test_ambiguous_send_stays_reserved(self):
        self.mail.send.side_effect = OSError('response was lost')
        with self.assertRaises(OSError):
            send_self_test(self.state, self.state, 'fixture', 'trial-001')
        with self.assertRaises(PermissionError):
            send_self_test(self.state, self.state, 'fixture', 'trial-001')
        self.mail.send.assert_called_once()

    def test_mismatched_mailbox_is_rejected_before_draft(self):
        self.profile_address = 'wrong@example.invalid'
        with self.assertRaises(PermissionError):
            send_self_test(self.state, self.state, 'fixture', 'trial-001')
        self.mail.prepare.assert_not_called()

    def test_unapproved_run_and_arbitrary_recipient_are_refused(self):
        request = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                   'params': {'name': 'mi_gmail_audit_send', 'arguments': {'run_id': 'trial-002'}}}
        with patch.dict(os.environ, {'MI_GMAIL_APPROVED_RUN_ID': 'trial-001'}):
            self.assertTrue(response(request)['isError'])
            request['params']['arguments'] = {'run_id': 'trial-001', 'to': 'wrong@example.invalid'}
            self.assertTrue(response(request)['isError'])
        self.mail.prepare.assert_not_called()
