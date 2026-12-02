"""Dev iteration 1225 (2026-10-23): the Admin assistant after an announcement proposal.

After a confirmed `propose_announcement`, the next administrator message
answered "The administrative assistant is unavailable." The round service
refused the request line before it read it: the line passed the service's
`REQUEST_LINE_LIMIT`, because the messages budget did not count the
instructions and the tool declarations. These tests send each round through
the real client, socket, handler, round service, and model profile request
validation, with a fake provider transport.
"""
import base64
import contextlib
import io
import json
import os
import shutil
import tempfile
import threading
from datetime import timedelta
from unittest import mock
from uuid import uuid4

from django.test import override_settings
from django.utils import timezone

from workspaces.admin_model_round import AdministrativeRoundService
from workspaces.service_rpc import REQUEST_LINE_LIMIT, Handler, Server, rpc
from workspaces.firecracker import ProviderDenied
from workspaces.model_endpoint_transport import select_endpoint_profile

from . import announcements
from .admin_assistant import _context, say
from .admin_command_service import confirm
from .admin_commands import AdminCommandError, Failure
from .admin_round_client import TOO_LONG, ServiceModelRound
from .models import AdminConversation, Announcement, ModelSelection
from .test_admin_commands import FakeAdminModelRound
from .test_admin_assistant import AdminAssistantFixture, call


class FakeTransport:
    """The provider's side: one text answer, and the payload it was sent."""

    def __init__(self):
        self.payloads = []

    async def settle(self):
        return True

    async def events(self, payload, credential):
        self.payloads.append(payload)
        yield {'type': 'response.output_text.delta', 'delta': 'Done.'}
        yield {'type': 'response.completed', 'response': {'usage': {'input_tokens': 10, 'output_tokens': 2}}}


def local(moment):
    return moment.astimezone(timezone.get_fixed_timezone(0)).strftime('%Y-%m-%dT%H:%M')


class RoundLineTests(AdminAssistantFixture):
    def setUp(self):
        super().setUp()
        self.transport = FakeTransport()
        self.lines = []
        uid = os.getuid()
        service = AdministrativeRoundService(
            allowed_uid=uid, custody=lambda request: base64.b64encode(b'synthetic-admin-key').decode(),
            audit=lambda request: 'event-1' if request['action'] == 'admin-reserve' else True,
            models=lambda selection: (select_endpoint_profile(selection['endpoint']), self.transport,
                                      selection['endpoint']['kind']))
        root = tempfile.mkdtemp(prefix='admin-round-')
        self.addCleanup(shutil.rmtree, root, True)
        server = Server(os.path.join(root, 'round.sock'), Handler)
        server.core = service
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        settings = override_settings(ADMIN_ROUND_SOCKET=server.server_address, ADMIN_ROUND_UID=uid)
        settings.enable()
        self.addCleanup(settings.disable)
        sent = rpc

        def measured(path, request, **options):
            from workspaces.service_rpc import canonical
            self.lines.append(len(canonical(request)) + 1)
            return sent(path, request, **options)
        patch = mock.patch('workspaces.service_rpc.rpc', side_effect=measured)
        patch.start()
        self.addCleanup(patch.stop)

    def select_openai(self):
        from .model_endpoints import register_model_endpoint
        endpoint = register_model_endpoint(self.admin, label='vllm', kind='openai', base_url='https://vllm.example.test',
                                           model='qwen3.8-flash-next', context_tokens=200000, max_output_tokens=4096)
        ModelSelection.objects.create(organization=self.company, revision=2, transport='endpoint', endpoint=endpoint,
                                      created_by=self.admin)

    def earlier_reads(self, conversation, size=44_000):
        """An earlier exchange as the conversation stores it: a question, read
        calls, their results, and an answer. Non-ASCII text is escaped on the line."""
        ids = [str(uuid4()) for _ in range(4)]
        row = {'name': 'Zoë Ångström', 'note': 'Café rota — 12:00–15:00'}
        content = json.dumps({'rows': [row] * (size // 4 // 70)}, ensure_ascii=False)
        conversation.messages = [
            {'role': 'user', 'content': 'Show me everything about the company.', 'at': timezone.now().isoformat()},
            {'role': 'assistant', 'tool_calls': [
                {'id': item, 'type': 'function', 'function': {'name': 'list_records', 'arguments': {'kind': 'members'}}}
                for item in ids]},
            *[{'role': 'tool', 'tool_call_id': item, 'name': 'list_records', 'content': content} for item in ids],
            {'role': 'assistant', 'content': 'Here is the company.', 'at': timezone.now().isoformat()},
            *conversation.messages]
        conversation.save()

    def scheduled(self):
        """A new active announcement; the edit, cancel, and end calls name it."""
        now = timezone.now().replace(second=0, microsecond=0)
        before = set(Announcement.objects.values_list('pk', flat=True))
        announcements.change(member=self.admin, action='schedule', reason='Planned event', values={
            'title': 'System maintenance', 'message': 'The system will go down tonight.', 'importance': 30,
            'starts_at': now - timedelta(minutes=5), 'ends_at': now + timedelta(hours=2), 'popup': True,
            'repeat_hours': 24})
        self.row = Announcement.objects.exclude(pk__in=before).get()

    def arguments(self, name):
        start = timezone.now() + timedelta(days=1)
        if name == 'propose_announcement':
            return {'title': 'System maintenance', 'message': 'The system will go down tonight at 12 PM for 3 hours.',
                    'importance': 'critical', 'popup': True, 'repeat': 'never', 'schedule': True,
                    'starts_at': local(start), 'ends_at': local(start + timedelta(hours=3)), 'time_zone': 'UTC',
                    'reason': 'Maintenance'}
        row = self.row
        values = {'announcement': str(row.pk), 'expected_revision': row.revision, 'reason': 'Maintenance'}
        if name == 'propose_announcement_edit':
            values.update(starts_at=local(timezone.now()), ends_at=local(start), time_zone='UTC')
        return values

    def turn_after(self, name, *, earlier=True):
        """The stored conversation of the failure, then a new message through the service."""
        if name != 'propose_announcement':
            self.scheduled()
        first = FakeAdminModelRound(replies=[
            {'text': '', 'tool_calls': [call(name, **self.arguments(name))]},
            {'text': 'Prepared a critical banner for everyone. Schedule: October 24, 2026, 12:00–3:00 AM Eastern.',
             'tool_calls': []}])
        result = say(self.principal, self.admin, first, 'Title: System maintenance')
        conversation = AdminConversation.objects.get(pk=result['conversation'])
        stored = [message for message in conversation.messages if message['role'] == 'tool']
        self.assertEqual([message['name'] for message in stored], [name])
        self.assertIn('"proposal"', stored[0]['content'])
        token = conversation.proposals[-1]['url'].rstrip('/').rsplit('/', 1)[-1]
        receipt, _ = confirm(self.principal, token)
        self.assertEqual(receipt['state'], 'applied')
        if earlier:
            self.earlier_reads(conversation)
        return say(self.principal, self.admin, ServiceModelRound(),
                   'can we change the schedule for that banner make it start now and end at midnight',
                   result['conversation'])


    def test_each_announcement_tool_in_history_then_a_new_turn(self):
        for name in ('propose_announcement', 'propose_announcement_edit', 'propose_announcement_cancel',
                     'propose_announcement_end'):
            for profile in ('anthropic', 'openai'):
                with self.subTest(tool=name, profile=profile):
                    AdminConversation.objects.all().delete()
                    if profile == 'openai' and not ModelSelection.objects.filter(revision=2).exists():
                        self.select_openai()
                    elif profile == 'anthropic' and ModelSelection.objects.filter(revision=2).exists():
                        ModelSelection.objects.filter(revision=2).delete()
                    result = self.turn_after(name, earlier=False)
                    self.assertEqual(result['messages'][-1]['text'], 'Done.')
                    sent = json.dumps(self.transport.payloads[-1])
                    self.assertIn(name, sent)


    def test_a_line_that_cannot_fit_is_refused_by_the_client_and_names_no_content(self):
        from .admin_round_client import issue_grant
        grant = issue_grant(self.principal, task='T' * 32, round_number=1)
        context = {'instructions': 'secret-instructions ' * 4000, 'messages': [], 'tools': []}
        with self.assertLogs('tenancy.admin_round_client', 'WARNING') as logs, \
                self.assertRaises(AdminCommandError) as caught:
            ServiceModelRound().round(grant, context)
        self.assertIs(caught.exception.code, Failure.UNAVAILABLE)
        self.assertEqual(caught.exception.detail, TOO_LONG)
        self.assertEqual(self.lines, [])
        self.assertNotIn('secret', ''.join(logs.output))

    def test_the_service_logs_a_closed_reason_for_a_line_too_large(self):
        from django.conf import settings
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(ProviderDenied):
            rpc(settings.ADMIN_ROUND_SOCKET, {'action': 'round', 'context': 'secret-' * 10_000})
        line = stderr.getvalue()
        self.assertIn('AdministrativeRoundService failed', line)
        self.assertIn(f'RequestTooLarge: request-too-large limit={REQUEST_LINE_LIMIT}', line)
        self.assertNotIn('secret', line)
