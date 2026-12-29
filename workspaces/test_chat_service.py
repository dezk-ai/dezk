"""HTTP behavior with explicit fake source/content and host adapters."""
import asyncio
import copy
import hashlib
import json
from itertools import product
import re
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from .chat_service import ChatCoordinator, ADMISSION_CAPABILITIES, member_record, mount_chat
from testing.controller_admission_test_support import ControllerAdmissionPostgreSQLFixture
from .dispatch_queue import WorkspaceAdmission
from .desktop_handoff_contract import handoff_claim_checked
from .firecracker import ProviderDenied

SCHEDULE = 'b6a2f0e4-2f4c-4d0e-9d0a-8c7b1e2f3a4b'
BOT = '0f6c2d8a-1b3e-4c5d-8e9f-a0b1c2d3e4f5'


# Note: the contract fakes of the typing warmup seam (ADR 0183) and the desktop handoff seam (ADR 0110);
# formerly in workspaces/typing_warmup_contract.py and workspaces/desktop_handoff_contract.py, which only this test used.
class FakeTypingWarmup:
    def __init__(self, state='queued'):
        self.state, self.calls = state, []

    def __call__(self, source):
        self.calls.append(source)
        return self.state


class FakeManualDesktopHandoff:
    """Records each checked claim and answers 'retired', 'absent' or 'pending'."""

    def __init__(self, outcome='retired'):
        self.outcome = outcome
        self.claims = []

    async def __call__(self, claim):
        self.claims.append(handoff_claim_checked(claim))
        return self.outcome


class StreamPolls:
    """Release each real stream poll explicitly, keeping its requested interval.

    Only the chat module's sleep is replaced; HTTP and worker threads stay real.
    This checks poll decisions, not wall-clock timing or token refill timing.
    """
    def __init__(self):
        self.waiting = asyncio.Queue()
        self.resume = None
        self.elapsed = 0.

    def __getattr__(self, name):
        return getattr(asyncio, name)

    async def sleep(self, seconds):
        resume = asyncio.get_running_loop().create_future()
        await self.waiting.put((seconds, resume))
        await resume

    async def ready(self):
        self.interval, self.resume = await asyncio.wait_for(self.waiting.get(), 2)

    def release(self):
        self.elapsed += self.interval
        self.resume.set_result(None)
        self.resume = None

    async def advance(self):
        self.release()
        await self.ready()


class ChatHTTPTests(ControllerAdmissionPostgreSQLFixture, IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fresh_controller_admission()
        # Keep the same connection setup for the existing paired timing check.
        if self._testMethodName != 'test_second_subject_same_tenant_and_cross_tenant_get_identical_not_found':
            self.reuse_controller_connections()
        # A stream handler cancelled at client close can still be inside a
        # threaded history read that touches the store's sqlite side files
        # while this directory is being removed; the leftovers are those files.
        self.directory = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'queue.db'
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.cookie, self.csrf, self.allowed = 'synthetic-cookie', 'x' * 32, True
        self.conversation = str(uuid4())
        self.messages, self.requests, self.stops = [], {}, []
        with closing(self.admission_queue(self.path, eligible=lambda *args: True,
                generation=lambda owner: 1, fenced=lambda proof: False)) as queue:
            self.desktop = queue.acquire(self.owner, 'desktop')
        self.bot_version = str(uuid4())
        self.coordinator = ChatCoordinator(self.path, self, self.content, bot_version=self.bot_version,
            statement_version=lambda owner: 7,
            generation=lambda owner: 1, fenced=lambda proof: False,
            cancel_active=lambda owner, run: self.stops.append(run),
            controller=self.controller_source(self.path))
        self.app = web.Application(client_max_size=65536)
        # Keep one real default-cadence revocation check. Other stream tests
        # exercise the same path with the supported shortest polling interval.
        default_poll_test = 'test_stream_rechecks_revocation_and_never_replays_after_access_ends'
        idle_poll = 3. if self._testMethodName == default_poll_test else .1
        self.warmup = FakeTypingWarmup()
        mount_chat(self.app, self.coordinator, 'https://chat.test', idle_poll_seconds=idle_poll,
                   typing_warmup=self.warmup)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def wait_for_history_reads(self, count):
        async def reached():
            while getattr(self, 'history_reads', 0) < count:
                await asyncio.sleep(.01)
        await asyncio.wait_for(reached(), 4)

    def login(self, owner):
        """Register a second real login with its own owner, cookie, and conversation."""
        cookie = 'cookie-' + str(uuid4())
        conversation = str(uuid4())
        if not hasattr(self, 'logins'):
            self.logins = {}
        self.logins[cookie] = {'owner': owner, 'csrf': 'y' * 32, 'conversation': conversation}
        return cookie, conversation

    def session(self, digest):
        for cookie, login in getattr(self, 'logins', {}).items():
            if digest == hashlib.sha256(cookie.encode()).hexdigest():
                return {'payload': {'owner': login['owner'], 'session_digest': digest,
                                    'permission_revision': 1, 'csrf': login['csrf']}}
        if not self.allowed or digest != hashlib.sha256(self.cookie.encode()).hexdigest():
            raise ProviderDenied('Unknown login.')
        return {'payload': {'owner': self.owner, 'session_digest': digest,
                           'permission_revision': 1, 'csrf': self.csrf}}

    def content(self, request):
        login = getattr(self, 'logins', {}).get(request['cookie'])
        if login is not None:
            # A real subject-owned store: only this login's conversation exists for it.
            if request['action'] in ('create', 'ensure'):
                return login['conversation']
            if request['action'] == 'changes':
                # The production readiness signature checks this login's
                # publication and never looks up the named conversation.
                return {'version': 0}
            if request['conversation'] != login['conversation']:
                raise ProviderDenied('Content access denied.')
            if request['action'] == 'history':
                return []
            if request['action'] == 'history_page':
                return {'turns': [], 'next_before': None}
            raise ProviderDenied('Content access denied.')
        if request['cookie'] != self.cookie or not self.allowed:
            raise ProviderDenied('Unknown login.')
        if request['action'] in ('create', 'ensure'):
            return self.conversation
        if request['action'] in ('bot_share', 'bot_unshare'):
            self.shares = getattr(self, 'shares', []) + [(request['action'], request['bot'], request['subject'])]
            return True
        if request['action'] == 'changes':
            if getattr(self, 'changes_denied', False):
                raise ProviderDenied('Bot controller operation denied.')
            # As in ConversationService, this is the caller's publication and
            # change-counter probe, not an object-existence lookup.
            return {'version': len(self.messages) + sum(len(m['chunks']) for m in self.messages)
                    + sum(m['outcome'] != 'incomplete' for m in self.messages)}
        if request['action'] == 'conversations':
            self.listed = getattr(self, 'listed', 0) + 1
            return [{'conversation': self.conversation, 'bot': None, 'turns': len(self.messages), 'updated': 1,
                     'title': 'Question'}]
        if request['action'] == 'active':
            return [{'conversation': self.conversation, 'bot': None}]
        if request['action'] == 'shown_versions':
            if request['conversation'] != self.conversation:
                raise ProviderDenied('Conversation not found.')
            return [{'id': str(uuid4()), 'name': 'plan.md', 'path': request['path'], 'message': str(uuid4())}]
        if request['action'] == 'conversation_files':
            if request['conversation'] != self.conversation:
                raise ProviderDenied('Conversation not found.')
            return getattr(self, 'conversation_files', {'files': [{'path': 'out/plan.md', 'op': 'write', 'at': 5.0}],
                                                        'truncated': False})
        if request['action'] == 'company_skills':
            return [{'name': 'notes', 'description': 'Company notes.', 'identifier': 'company:notes', 'source': 'company',
                     'trust_level': 'community', 'scan_verdict': 'safe', 'revision': 1}]
        if request['action'] == 'bot_skills':
            return list(getattr(self, 'selected_skills', []))
        if request['action'] == 'bot_skill_remove':
            self.selected_skills = []
            return True
        if request['action'] == 'bot_personal_skills':
            return list(getattr(self, 'personal_skills', []))
        if request['action'] == 'bot_personal_select':
            self.personal_skills = [{'name': request['name'], 'description': request['description'], 'selected': 1.0}]
            return self.personal_skills[0]
        if request['action'] in ('bot_personal_remove', 'personal_skill_forget'):
            removed = len(getattr(self, 'personal_skills', []))
            self.personal_skills = []
            return True if request['action'] == 'bot_personal_remove' else {'removed': removed}
        if request['action'] == 'attachment_wrap':
            # ADR 0141: the content service keeps the file's key; the fake keeps it for this login.
            self.attachment_keys = {**getattr(self, 'attachment_keys', {}), request['attachment']: request['key']}
            return True
        if request['action'] == 'attachment_key':
            if request['attachment'] not in getattr(self, 'attachment_keys', {}):
                raise ProviderDenied('Attachment not found.')
            return {'key': self.attachment_keys[request['attachment']]}
        if request['action'] in ('bots', 'assistant_calls', 'assistant_result', 'assistant_unavailable'):
            # ADR 0209 phase 2: the fake keeps what the edge forwarded.
            self.assistant_requests = getattr(self, 'assistant_requests', []) + [
                {key: value for key, value in request.items() if key != 'cookie'}]
            return [] if request['action'] == 'bots' else {'calls': []}
        if request['action'] == 'conversation_search':
            # As the content service: the signed-in owner's own conversations only.
            self.searches = getattr(self, 'searches', []) + [{key: value for key, value in request.items() if key != 'cookie'}]
            return {'results': [{'conversation': self.conversation, 'message': None, 'turn': None, 'part': 'title',
                                 'snippet': 'Budget review', 'match': [0, 6], 'title': 'Budget review', 'renamed': True,
                                 'at': 1, 'bot': None, 'bot_name': None}] if 'budget' in request['query'].casefold() else [],
                    'cursor': None}
        if request['action'] in ('note_read', 'note_append', 'note_save'):
            notes = self.__dict__.setdefault('host_notes', {})
            key = (request['scope'], request['bot'])
            current = notes.get(key, '')
            version = lambda text: hashlib.sha256(text.encode('utf-8')).hexdigest() if text else 'absent'
            if request['action'] == 'note_read':
                return {'scope': request['scope'], 'exists': bool(current), 'version': version(current),
                        'text': current, 'size': len(current.encode('utf-8')), 'limit': 16384}
            if request['action'] == 'note_append':
                from .workspace_files import NoteTextRefused, note_entry
                try:
                    entry = note_entry(request['text'], request['date']).strip()
                except NoteTextRefused as exc:
                    return {'error': exc.code, 'message': exc.message}
                updated = ((current.rstrip() + '\n\u00a7\n') if current.rstrip() else '') + entry + '\n'
                if len(updated) - 1 > 2200 or len(updated.encode('utf-8')) > 16384:
                    return {'error': 'too-large', 'message': 'This note is full.'}
                notes[key] = updated
                return {'scope': request['scope'], 'version': version(updated), 'size': len(updated.encode('utf-8')), 'limit': 16384}
            if len(request['text'].encode('utf-8')) > 16384:
                return {'error': 'too-large', 'message': 'Too large.'}
            if request['version'] != version(current):
                return {'error': 'changed', 'message': 'Changed.'}
            notes[key] = request['text']
            return {'scope': request['scope'], 'version': version(request['text']), 'size': len(request['text'].encode('utf-8')), 'limit': 16384}
        if request['conversation'] != self.conversation:
            raise ProviderDenied('Not found.')
        if request['action'] == 'submit':
            previous = self.requests.get(request['request'])
            if previous and previous['text'] != request['text']:
                raise ProviderDenied('Conflict.')
            if previous:
                return previous['message']
            turn = {'message': str(uuid4()), 'request': request['request'], 'text': request['text'], 'chunks': [], 'outcome': 'incomplete'}
            self.submitted_attachments, self.submitted_spoken = request.get('attachments'), request.get('spoken')
            self.messages.append(turn)
            self.requests[request['request']] = turn
            return turn['message']
        if request['action'] == 'cancel':
            next(row for row in self.messages if row['message'] == request['message'])['outcome'] = 'canceled'
            return True
        if request['action'] == 'steer':
            turn = next(row for row in self.messages if row['message'] == request['message'])
            if turn['outcome'] != 'incomplete':
                # What the edge gets across the service RPC: the fixed text and the closed code, never the
                # store's own text, which this fake once raised, so the test passed while staging answered 404.
                from .denials import diagnostic
                ended = ProviderDenied('Host service denied the operation.')
                ended.diagnostic = diagnostic('turn-ended')
                raise ended
            notes = turn.setdefault('steering', [])
            seq = len(notes)
            notes.append({'sequence': seq, 'text': request['text'],
                          **({'spoken': True} if request.get('spoken') else {})})
            return {'message': request['message'], 'sequence': seq}
        if request['action'] == 'skill_install_prepare':
            from .skill_install_contract import install_request_text
            return {'text': install_request_text(request['identifier'])}
        if request['action'] == 'turn_bot':
            return {'bot': BOT, 'bot_version': self.bot_version, 'name': 'Assistant'}
        if request['action'] == 'schedules':
            return [{'id': SCHEDULE, 'due': '2027-01-01T08:00:00Z', 'prompt': 'p', 'every_seconds': None,
                     'until': None, 'state': 'pending', 'fired_count': 0}]
        if request['action'] == 'skills':
            return list(getattr(self, 'attached', []))
        if request['action'] == 'bot_skill_select':
            found = next(item for item in getattr(self, 'attached', []) if item['name'] == request['name'])
            self.selected_skills = [found]
            return found
        if request['action'] == 'skill_attach':
            attached = getattr(self, 'attached', [])
            if any(item['name'] == request['bundle']['name'] for item in attached):
                return {'refused': 'That skill is already attached to this conversation.'}
            record = {k: v for k, v in request['bundle'].items() if k != 'files'}
            self.attached = attached + [record]
            return record
        if request['action'] == 'skill_detach':
            self.attached = [item for item in getattr(self, 'attached', []) if item['name'] != request['name']]
            return True
        if request['action'] == 'skill_personal_attach':
            attached = getattr(self, 'attached', [])
            if any(item['name'] == request['name'] for item in attached):
                return {'refused': 'That skill is already attached to this conversation.'}
            record = {'name': request['name'], 'description': request['description'], 'source': 'personal', 'attached': 1.0}
            self.attached = attached + [record]
            return record
        if request['action'] == 'skill_personal_detach':
            self.attached = [item for item in getattr(self, 'attached', []) if item['name'] != request['name']]
            return True
        if request['action'] == 'schedule_cancel':
            self.canceled_schedules = getattr(self, 'canceled_schedules', []) + [request['schedule']]
            return True
        if request['action'] in ('schedule_preview', 'schedule_edit'):
            self.schedule_edits = getattr(self, 'schedule_edits', []) + [
                {key: value for key, value in request.items() if key != 'cookie'}]
            return {'saved': True, 'routine': {'id': request['schedule'], 'prompt': request['spec']['prompt']}}
        if request['action'] == 'rename':
            # As the content service: only the owner's own current conversation.
            if request['conversation'] != self.conversation:
                raise ProviderDenied('Conversation not found.')
            self.renames = getattr(self, 'renames', []) + [request['title']]
            title = request['title'].strip()
            return {'title': title or 'Question', 'renamed': bool(title)}
        if request['action'] == 'feedback':
            turn = next((row for row in self.messages if row['message'] == request['message']), None)
            if turn is None or turn['outcome'] != 'completed':
                raise ProviderDenied('Answer feedback denied.')
            turn['feedback'] = {'rating': request['rating'], 'comment': request['comment']}
            return turn['feedback']
        if request['action'] == 'history_page':
            self.page_limits = getattr(self, 'page_limits', []) + [request['limit']]
            turns = [dict(row, cursor=n) for n, row in enumerate(json.loads(json.dumps(self.messages)), 1)
                     if request['before'] is None or n < request['before']]
            page = turns[-request['limit']:]
            return {'turns': page, 'next_before': page[0]['cursor'] if len(turns) > len(page) else None}
        self.history_reads = getattr(self, 'history_reads', 0) + 1
        return json.loads(json.dumps(self.messages))


    async def test_page_schema_ownership_and_current_authentication(self):
        request = {'conversation': self.conversation, 'before': None, 'limit': 2}
        self.assertEqual((await self.post('history_page', {**request, 'owner': self.owner})).status, 400)
        for window in ({'limit': True}, {'limit': 51}, {'before': 0}):
            self.assertEqual((await self.post('history_page', {**request, **window})).status, 404)
        for action, data in (('history_page', request), ('stream_page', {'conversation': self.conversation, 'limit': 2})):
            bodies = []
            for owner in ({**self.owner, 'subject': str(uuid4())}, {key: str(uuid4()) for key in self.owner}):
                cookie, _ = self.login(owner)
                for conversation in (self.conversation, str(uuid4())):
                    response = await self.post(action, {**data, 'conversation': conversation},
                        Cookie='sessionid=' + cookie, **{'X-CSRFToken': 'y' * 32})
                    self.assertEqual(response.status, 404)
                    bodies.append(await response.read())
            self.assertTrue(all(b == bodies[0] for b in bodies))
            self.assertEqual((await self.post(action, data, Origin='https://foreign.test')).status, 403)
            self.assertEqual((await self.post(action, data, **{'X-CSRFToken': 'wrong'})).status, 403)
        # A latest history_page emits X-Chat-Resume so stream_page can attach in 0 bytes;
        # older pages (before != None) never emit a resume token.
        page_resp = await self.post('history_page', {'conversation': self.conversation, 'before': None, 'limit': 2})
        self.assertEqual(page_resp.status, 200)
        page_resume = page_resp.headers.get('X-Chat-Resume', '')
        self.assertTrue(page_resume)
        older_resp = await self.post('history_page', {'conversation': self.conversation, 'before': 2, 'limit': 2})
        self.assertEqual(older_resp.status, 200)
        self.assertNotIn('X-Chat-Resume', older_resp.headers)
        reads = len(self.page_limits)
        response = await self.post('stream_page', {'conversation': self.conversation, 'limit': 2, 'since': page_resume})
        self.assertEqual(await response.content.readline(), b': current\n')
        self.assertEqual(len(self.page_limits), reads)
        response.close()
        # A reconnect that proves the last full read skips the next one.
        data = {'conversation': self.conversation, 'limit': 2}
        response = await self.post('stream_page', data)
        self.assertTrue((await response.content.readline()).startswith(b'data: '))
        await response.content.readline()
        since = (await response.content.readline()).decode().removeprefix(': since ').strip()
        response.close()
        reads = len(self.page_limits)
        response = await self.post('stream_page', {**data, 'since': since})
        self.assertEqual(await response.content.readline(), b': current\n')
        self.assertEqual(len(self.page_limits), reads)
        response.close()
        # The token is the member's own: another login gets the same not-found.
        cookie, _ = self.login({**self.owner, 'subject': str(uuid4())})
        response = await self.post('stream_page', {**data, 'since': since}, Cookie='sessionid=' + cookie, **{'X-CSRFToken': 'y' * 32})
        self.assertEqual((response.status, await response.read()), (404, bodies[0]))
        self.assertEqual((await self.post('stream_page', {**data, 'since': 'x'})).status, 400)
        # A change since the token costs the full read again.
        await self.post('submit', {'conversation': self.conversation, 'request': str(uuid4()), 'text': 'more'})
        response = await self.post('stream_page', {**data, 'since': since})
        self.assertTrue((await response.content.readline()).startswith(b'data: '))
        response.close()
        self.allowed = False
        self.assertEqual((await self.post('history_page', request)).status, 403)


    async def test_context_reset_forwards_the_previous_conversation(self):
        """ADR 0122 (2026-10-02): the reset names the conversation it replaces;
        the content service decides whether its attachments carry over."""
        seen, forward = [], self.coordinator.gateway.content
        self.coordinator.gateway.content = lambda request: (seen.append(dict(request)), forward(request))[1]
        bot = str(uuid4())
        for body in ({}, {'bot': bot}, {'previous': self.conversation}, {'bot': bot, 'previous': self.conversation}):
            response = await self.post('create', body)
            self.assertEqual((response.status, await response.json()), (200, self.conversation))
        self.assertEqual([{k: v for k, v in request.items() if k != 'cookie'} for request in seen],
                         [{'action': 'create'}, {'action': 'create', 'bot': bot},
                          {'action': 'create', 'previous': self.conversation},
                          {'action': 'create', 'bot': bot, 'previous': self.conversation}])
        self.assertEqual((await self.post('create', {'previous': 'not-a-conversation'})).status, 404)
        self.assertEqual((await self.post('create', {'previous': self.conversation, 'from': bot})).status, 400)

    async def post(self, action, values, **headers):
        return await self.client.post('/chat/api/' + action, json=values, headers={
            'Origin': 'https://chat.test', 'Cookie': 'sessionid=' + self.cookie,
            'X-CSRFToken': self.csrf, **headers})

    async def test_typing_warmup_requires_private_login_and_queues_at_most_once(self):
        for values in ({'owner': self.owner}, {'text': 'private draft'}, {'conversation': self.conversation}):
            self.assertEqual((await self.post('warmup', values)).status, 400)
        for headers in ({'Origin': 'https://foreign.test'}, {'X-CSRFToken': 'wrong'}):
            self.assertEqual((await self.post('warmup', {}, **headers)).status, 403)
        self.allowed = False
        self.assertEqual((await self.post('warmup', {})).status, 403)
        self.assertEqual(self.warmup.calls, [])
        self.allowed = True
        response = await self.post('warmup', {})
        self.assertEqual((response.status, await response.json()), (200, {'state': 'queued'}))
        self.assertEqual(self.warmup.calls[0]['owner'], self.owner)
        self.assertEqual(self.messages, [])
        response = await self.post('warmup', {})
        self.assertEqual(await response.json(), {'state': 'skipped'})
        self.assertEqual(len(self.warmup.calls), 1)

    async def test_a_signed_event_needs_no_login_and_every_refusal_is_the_same(self):
        """ADR 0316 section 5: the edge bounds an event and passes its exact bytes on; the member's page makes the
        trigger, and the audit record never holds its text or its secret."""
        import base64
        import gzip
        seen, answer = [], {'status': 'accepted'}

        def content(request):
            seen.append(request)
            if isinstance(answer, Exception):
                raise answer
            return answer
        self.coordinator.gateway.content = content
        trigger, body = str(uuid4()), b'{ "type":"a", "x":"\xc3\xa9" }'
        signed = {'webhook-id': 'msg_1', 'webhook-timestamp': '1700000000', 'webhook-signature': 'v1,AAAA'}

        async def hook(data=body, to=trigger, headers=signed):
            response = await self.client.post(f'/chat/hooks/{to}', data=data, headers=headers)
            return response.status, await response.text()
        self.assertEqual(await hook(), (202, '{"accepted": true}'))
        self.assertEqual(seen, [{'action': 'event.receive', 'trigger': trigger, 'delivery': 'msg_1',
                                 'timestamp': '1700000000', 'signature': 'v1,AAAA',
                                 'body': base64.b64encode(body).decode()}])
        # A repeat has the same answer as the first. The unknown trigger, the bad signature and a missing or
        # overlong header have one answer.
        answer = {'status': 'duplicate'}
        self.assertEqual((await hook())[0], 202)
        answer = ProviderDenied('Event refused.')
        refused = await hook()
        self.assertEqual(refused[0], 404)
        self.assertEqual({await hook(to='unknown'), await hook(headers={}),
                          await hook(headers={**signed, 'webhook-signature': 'v' * 1025})}, {refused})
        for reply, status in (({'status': 'invalid'}, 400), ({'status': 'busy'}, 429), (OSError('down'), 503)):
            answer = reply
            self.assertEqual((await hook())[0], status)
        # A body over the bound, and a compressed one, never reach the content service.
        seen.clear()
        self.assertEqual((await hook(b'x' * (32 * 1024 + 1)))[0], 413)
        self.assertEqual((await hook(gzip.compress(body), headers={**signed, 'Content-Encoding': 'gzip'}))[0], 415)
        self.assertEqual((await self.client.get(f'/chat/hooks/{trigger}')).status, 405)
        self.assertEqual(seen, [])
        # Slow clients reading their bodies do not hold the 8 shared slots.
        answer = {'status': 'accepted'}
        gate = asyncio.Event()

        async def slow_body():
            await gate.wait()
            yield body

        slow_tasks = [asyncio.create_task(self.client.post(f'/chat/hooks/{trigger}', data=slow_body(), headers=signed))
                      for _ in range(8)]
        await asyncio.sleep(0.05)
        try:
            self.assertEqual((await hook())[0], 202)
        finally:
            gate.set()
            slow_responses = await asyncio.gather(*slow_tasks)
        self.assertEqual([response.status for response in slow_responses], [202] * 8)
        for response in slow_responses:
            response.close()
        # One address has a bounded rate.
        answer = {'status': 'accepted'}
        self.assertIn(429, [(await hook())[0] for _ in range(62)])
        # The member's own actions need the login, and the record names only identifiers.
        audit, seen[:] = Mock(), []
        self.coordinator.audit_sink = audit
        spec, answer = {'name': 'Builds', 'instruction': 'private text'}, {'id': trigger, 'secret': 'whsec_private'}
        response = await self.post('event_trigger_create', {'conversation': self.conversation, 'trigger': spec})
        self.assertEqual((response.status, await response.json()), (200, answer))
        for action, values in (('event_trigger_pause', {'paused': True}), ('event_trigger_delete', {})):
            answer = {'changed': True}
            values = {'conversation': self.conversation, 'event_trigger': trigger, **values}
            self.assertEqual((await self.post(action, values)).status, 200)
            self.assertEqual((await self.post(action, {**values, 'event_trigger': 'free text'})).status, 404)
            self.assertEqual((await self.post(action, values, Origin='https://foreign.test')).status, 403)
        self.assertEqual([(item['action'], item['trigger']) for item in seen], [
            ('event_trigger_create', spec), ('event_trigger_pause', trigger), ('event_trigger_delete', trigger)])
        self.assertNotIn('private', str(audit.mock_calls))
        self.assertEqual(audit.reserve.call_count, 3)

    async def test_a_room_file_uploads_in_parts_and_downloads_as_an_opaque_file(self):
        """ADR 0133, 2026-10-10: an owner's file reaches the content service in
        parts under one upload, and a member's download is read part by part."""
        import base64
        from .room_store import UPLOAD_CHUNK
        room, room_bot = str(uuid4()), str(uuid4())
        received, data = [], bytes(range(32, 128)) * ((UPLOAD_CHUNK // 96) + 11)  # CASA 5.2.1: a .csv is text.

        def content(request):
            if request['action'] == 'room_context_chunk':
                received.append((request['upload'], request['offset'], base64.b64decode(request['data'])))
                return {'received': request['offset']}
            if request['action'] == 'room_context_file':
                joined = b''.join(part for _, _, part in received)
                self.assertEqual((request['size'], request['sha256']), (len(joined), hashlib.sha256(joined).hexdigest()))
                self.assertEqual({upload for upload, _, _ in received}, {request['upload']})
                return {'name': request['name'], 'size': request['size'], 'version': 1}
            if request['action'] == 'room_file':
                part = request['part']
                return {'name': 'a<b>.html', 'type': 'text/html', 'size': len(data),
                        'sha256': hashlib.sha256(data).hexdigest(), 'parts': 2, 'part': part,
                        'data': base64.b64encode(data[part * 6000:] if part else data[:6000]).decode()}
            return self.content(request)
        self.coordinator.gateway.content = content
        headers = {'Origin': 'https://chat.test', 'Cookie': 'sessionid=' + self.cookie, 'X-CSRFToken': self.csrf}
        upload = await self.client.post('/chat/room-files', data=data, headers={
            **headers, 'X-Room': room, 'X-Room-Bot': room_bot, 'X-File-Name': 'rates%20q3.csv'})
        self.assertEqual(upload.status, 200)
        self.assertEqual((await upload.json())['name'], 'rates q3.csv')
        self.assertEqual([offset for _, offset, _ in received], [0, UPLOAD_CHUNK])
        self.assertEqual((await self.client.post('/chat/room-files', data=b'x', headers={
            **headers, 'Origin': 'https://elsewhere.test', 'X-Room': room, 'X-Room-Bot': room_bot,
            'X-File-Name': 'x'})).status, 403)
        response = await self.client.post('/chat/files', json={'room': room, 'name': 'a<b>.html'}, headers=headers)
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.read(), data)
        # Never served as a page of this origin.
        self.assertEqual(response.headers['Content-Type'], 'application/octet-stream')
        self.assertIn('sandbox', response.headers['Content-Security-Policy'])

    async def test_a_room_file_preview_names_its_post_and_a_refusal_answers_as_not_found(self):
        """ADR 0145 as amended by ADR 0178: a file chip's preview carries its post
        to the content service, which checks the post's audience; any refusal there
        is a not-found answer, and a request of another shape is refused at the edge."""
        import base64
        room, post, data = str(uuid4()), str(uuid4()), b'# Notes'
        seen = []

        def content(request):
            if request['action'] == 'room_file':
                seen.append({key: value for key, value in request.items() if key != 'cookie'})
                if request.get('post') != post:
                    raise ProviderDenied('Room file not found.')
                return {'name': 'notes.md', 'type': 'text/markdown', 'size': len(data),
                        'sha256': hashlib.sha256(data).hexdigest(), 'parts': 1, 'part': 0,
                        'data': base64.b64encode(data).decode()}
            return self.content(request)
        self.coordinator.gateway.content = content
        headers = {'Origin': 'https://chat.test', 'Cookie': 'sessionid=' + self.cookie, 'X-CSRFToken': self.csrf}
        response = await self.client.post('/chat/files', json={'room': room, 'name': 'notes.md', 'post': post},
                                          headers=headers)
        self.assertEqual((response.status, await response.read()), (200, data))
        self.assertEqual((response.headers['Content-Type'], response.headers['X-File-Type']),
                         ('application/octet-stream', 'text/markdown'))
        self.assertEqual(seen, [{'action': 'room_file', 'room': room, 'name': 'notes.md', 'part': 0, 'post': post}])
        other = await self.client.post('/chat/files', json={'room': room, 'name': 'notes.md', 'post': str(uuid4())},
                                       headers=headers)
        self.assertEqual(other.status, 404)
        bad = await self.client.post('/chat/files', json={'room': room, 'name': 'notes.md', 'post': 'not-a-post'},
                                     headers=headers)
        self.assertEqual(bad.status, 404)
        self.assertEqual(len(seen), 2)
        extra = await self.client.post('/chat/files', json={'room': room, 'name': 'notes.md', 'post': post,
                                                            'turn': str(uuid4())}, headers=headers)
        self.assertEqual(extra.status, 400)

    async def test_an_attached_file_is_stored_under_the_login_and_its_record_joins_the_message(self):
        """ADR 0141: the upload needs the login's CSRF and origin; the message
        carries only the member's own records."""
        from pathlib import Path
        from .chat_attachments import ATTACHMENT_LIMIT, AttachmentSpool
        spool = AttachmentSpool(Path(self.directory.name) / 'attachments')
        app = web.Application(client_max_size=65536)
        mount_chat(app, self.coordinator, 'https://chat.test', idle_poll_seconds=.1, attachments=spool)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        headers = {'Origin': 'https://chat.test', 'Cookie': 'sessionid=' + self.cookie, 'X-CSRFToken': self.csrf}
        upload = await client.post('/chat/attachments', data=b'%PDF-1.4 synthetic', headers={
            **headers, 'X-Attachment-Name': 'Q3%20plan.pdf'})
        self.assertEqual(upload.status, 200)
        record = await upload.json()
        self.assertEqual((record['name'], record['size']), ('Q3 plan.pdf', 18))
        self.assertEqual((await client.post('/chat/attachments', data=b'x', headers={
            **headers, 'X-CSRFToken': 'wrong', 'X-Attachment-Name': 'a.txt'})).status, 403)
        refused = await client.post('/chat/attachments', data=b'x', headers={**headers, 'X-Attachment-Name': '..'})
        self.assertEqual(refused.status, 400)
        # A known refusal reads in plain words; any other cause is never shown.
        self.assertEqual(await refused.text(), 'That file name can’t be used. Rename the file and try again.')
        # CASA 5.2.1: only the fixed list of types attaches; the extension, the declared type and the bytes agree.
        from .upload_types import EXTENSIONS, REFUSAL
        client_source = (Path(__file__).resolve().parents[1] / 'frontend/src/client.ts').read_text()
        accept = re.search(r"ATTACHMENT_ACCEPT = '([^']*)'", client_source).group(1)
        self.assertEqual(accept.split(','), ['.' + extension for extension in EXTENSIONS])
        for body, name, declared in ((b'MZ\x90\x00\x03\x00', 'setup.exe', 'application/x-msdownload'),
                                     (b'%PDF-1.4 synthetic', 'chart.png', 'image/png'),
                                     (b'\x7fELF\x02\x01\x01\x00', 'notes.txt', 'text/plain'),
                                     (b'%PDF-1.4 synthetic', 'plan.pdf', 'application/x-msdownload'),
                                     (b'PK\x03\x04 synthetic', 'budget.xls', 'application/vnd.ms-excel'),
                                     (b'\x00\x00\x01\x00\x01\x00', 'favicon.ico', 'image/x-icon'),
                                     (b'plain words', 'README', 'text/plain')):
            with self.subTest(name=name, declared=declared):
                wrong = await client.post('/chat/attachments', data=body, headers={
                    **headers, 'X-Attachment-Name': name, 'Content-Type': declared})
                self.assertEqual((wrong.status, await wrong.text()), (400, REFUSAL))
        from .chat_service import ATTACHMENT_REFUSED, upload_refusal
        with self.assertLogs('workspaces.chat_service', 'WARNING'):
            self.assertEqual(upload_refusal(OSError(13, 'Permission denied', '/var/spool/x'), ATTACHMENT_REFUSED),
                             ATTACHMENT_REFUSED)
        self.assertEqual((await client.post('/chat/attachments', data=b'x' * (ATTACHMENT_LIMIT + 1), headers={
            **headers, 'X-Attachment-Name': 'big.bin'})).status, 413)
        # The edge without a spool offers no upload.
        self.assertEqual((await self.client.post('/chat/attachments', data=b'x', headers={
            **headers, 'X-Attachment-Name': 'a.txt'})).status, 404)
        submitted = await client.post('/chat/api/submit', json={
            'conversation': self.conversation, 'request': str(uuid4()), 'text': 'Read the plan.',
            'attachments': [record['id']], 'spoken': True}, headers=headers)
        self.assertEqual(submitted.status, 200)
        turn = self.messages[-1]
        self.assertEqual(turn['text'], 'Read the plan.')
        self.assertEqual((self.submitted_attachments, self.submitted_spoken), ([record], True))
        # ADR 0305: the page marks a dictated message spoken, and only with true.
        for value in ('yes', False, None):
            self.assertEqual((await client.post('/chat/api/submit', json={
                'conversation': self.conversation, 'request': str(uuid4()), 'text': 'x', 'spoken': value},
                headers=headers)).status, 404, value)
        # The spool holds ciphertext under a key the content service keeps, and
        # the sent file now lives with its turn (ADR 0141).
        sealed = (spool.root / self.owner['subject'] / record['id']).read_bytes()
        self.assertNotIn(b'PDF', sealed)
        self.assertEqual(set(self.attachment_keys), {record['id']})
        meta = json.loads((spool.root / self.owner['subject'] / f"{record['id']}.json").read_text())
        self.assertIs(meta['sent'], True)
        # A foreign or unknown identifier is not found; so is another login's file.
        self.assertEqual((await client.post('/chat/api/submit', json={
            'conversation': self.conversation, 'request': str(uuid4()), 'text': 'x',
            'attachments': [str(uuid4())]}, headers=headers)).status, 404)
        other_cookie, other_conversation = self.login({**self.owner, 'subject': str(uuid4())})
        self.assertEqual((await client.post('/chat/api/submit', json={
            'conversation': other_conversation, 'request': str(uuid4()), 'text': 'x',
            'attachments': [record['id']]}, headers={**headers, 'Cookie': 'sessionid=' + other_cookie,
                                                      'X-CSRFToken': 'y' * 32})).status, 404)
        # One upload at a time per member; a second waits for the first to end.
        gate = asyncio.Event()
        async def held():
            yield b'first part '
            await gate.wait()
            yield b'second part'
        first = asyncio.ensure_future(client.post('/chat/attachments', data=held(), headers={
            **headers, 'X-Attachment-Name': 'held.txt'}))
        await asyncio.sleep(0.2)
        second = await client.post('/chat/attachments', data=b'x', headers={**headers, 'X-Attachment-Name': 'b.txt'})
        self.assertEqual(second.status, 429)
        self.assertIn('Another upload of yours is in progress', await second.text())
        gate.set()
        self.assertEqual((await first).status, 200)
        self.assertEqual((await client.post('/chat/attachments', data=b'x', headers={
            **headers, 'X-Attachment-Name': 'c.txt'})).status, 200)

    async def test_a_shown_or_attached_file_is_an_owner_only_sandboxed_download(self):
        """ADR 0145 tests 4, 8 and 9: the edge serves a file only to the login
        that owns it, as an opaque attachment under a sandbox policy."""
        from .chat_attachments import AttachmentSpool
        spool = AttachmentSpool(Path(self.directory.name) / 'attachments')
        app = web.Application(client_max_size=65536)
        sent, refusals = [], []
        async def speech(request, payload):
            sent.append(payload)
            return refusals.pop(0) if refusals else (200, 'audio/mpeg', b'ID3 audio')
        # Fake upstream OpenAI Realtime WebSocket server for `/chat/speech/stream`.
        upstream_seen, start_payloads, finish_calls, upstream_secrets = [], [], [], []
        async def fake_realtime_ws(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            async for msg in ws:
                if msg.type == web.WSMsgType.TEXT:
                    evt = json.loads(msg.data)
                    upstream_seen.append(evt)
                    if evt.get('type') == 'input_audio_buffer.append':
                        await ws.send_json({'type': 'input_audio_buffer.committed', 'item_id': 'item1'})
                        await ws.send_json({'type': 'conversation.item.input_audio_transcription.delta',
                                            'item_id': 'item1', 'delta': 'Open my '})
                    elif evt.get('type') == 'input_audio_buffer.commit':
                        await ws.send_json({'type': 'error', 'error': {'code': 'input_audio_buffer_commit_empty'}})
                        await ws.send_json({'type': 'conversation.item.input_audio_transcription.completed',
                                            'item_id': 'item1', 'transcript': 'Open my calendar.'})
                        await ws.send_json({'type': 'session.created', 'secret': 'ignored'})
                    elif evt.get('type') == 'input_audio_buffer.clear':
                        await ws.send_json({'type': 'input_audio_buffer.cleared'})
            return ws
        rt_app = web.Application()
        rt_app.router.add_get('/rt', fake_realtime_ws)
        rt_server = TestServer(rt_app)
        await rt_server.start_server()
        self.addAsyncCleanup(rt_server.close)
        rt_clients = []
        async def stream_start(request, csrf, payload):
            start_payloads.append(payload)
            return 200, {'client_secret': 'ek_ephemeral_test', 'expires_at': 1800000000, 'token': 'signed-tok'}
        async def stream_finish(request, csrf, payload):
            finish_calls.append(payload)
            return 200, {'ok': True}
        async def stream_connect(secret):
            upstream_secrets.append(secret)
            c = TestClient(rt_server)
            await c.start_server()
            rt_clients.append(c)
            return await c.ws_connect('/rt')
        async def close_rt_clients():
            for c in rt_clients:
                await c.close()
        self.addAsyncCleanup(close_rt_clients)
        mount_chat(app, self.coordinator, 'https://chat.test', idle_poll_seconds=.1, attachments=spool, speech=speech,
                   speech_stream={'start': stream_start, 'finish': stream_finish, 'connect': stream_connect})
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        headers = {'Origin': 'https://chat.test', 'Cookie': 'sessionid=' + self.cookie, 'X-CSRFToken': self.csrf}
        await self.check_speech_parts(client, headers, sent, refusals)
        # ADR 0305 streaming dictation WebSocket: rejects cross-origin and non-WS GET, relays binary PCM16 + commit fence.
        self.assertEqual((await client.get('/chat/speech/stream', headers={'Origin': 'https://chat.test',
                                                                           'Cookie': 'sessionid=' + self.cookie})).status, 400)
        self.assertEqual((await client.get('/chat/speech/stream', headers={'Origin': 'https://evil.test',
                                                                           'Cookie': 'sessionid=' + self.cookie})).status, 403)
        async with client.ws_connect('/chat/speech/stream', headers={'Origin': 'https://chat.test',
                                                                      'Cookie': 'sessionid=' + self.cookie}) as bws:
            self.assertEqual(await bws.receive_json(), {'type': 'ready'})
            await bws.send_bytes(b'\x01\x00' * 16)
            self.assertEqual(await bws.receive_json(), {'type': 'committed', 'item_id': 'item1'})
            self.assertEqual(await bws.receive_json(), {'type': 'delta', 'item_id': 'item1', 'text': 'Open my '})
            await bws.send_json({'type': 'commit'})
            self.assertEqual(await bws.receive_json(), {'type': 'completed', 'item_id': 'item1', 'text': 'Open my calendar.'})
            self.assertEqual(await bws.receive_json(), {'type': 'commit_synced'})
            await bws.close()
        self.assertEqual(upstream_secrets, ['ek_ephemeral_test'])
        self.assertEqual(start_payloads, [{'language': None}])
        self.assertEqual([e['type'] for e in upstream_seen],
                         ['input_audio_buffer.append', 'input_audio_buffer.commit', 'input_audio_buffer.clear'])
        for _ in range(20):
            if finish_calls:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(len(finish_calls), 1)
        self.assertEqual((finish_calls[0]['token'], finish_calls[0]['audio_bytes'], finish_calls[0]['text_chars'],
                          finish_calls[0]['outcome']), ('signed-tok', 32, len('Open my calendar.'), 'succeeded'))
        # ADR 0295: each delivery writes one read record before its bytes; a refused record sends none.
        delivered, refuse = [], []
        class Audit:
            def read(inner, value):
                if refuse:
                    raise ProviderDenied('Audit reservation unavailable.')
                delivered.append(value)
                return 'r1'
        self.coordinator.audit_sink = Audit()
        page = b'<!doctype html><script>alert(1)</script>'
        record = spool.store(self.owner['tenant'], self.owner['subject'], 'chart.png', page,
                             lambda record, key: self.coordinator.gateway.attachment_wrap(
                                 self.cookie, record['id'], key, record['size'], record['sha256']))
        response = await client.post('/chat/files', json={'attachment': record['id']}, headers=headers)
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.read(), page)
        # Note: the sink of the tree composes each record from the outcome fields.
        self.assertEqual(delivered, [member_record(self.owner, 'own_attachment', {'attachment': record['id']})])
        refuse.append(True)
        self.assertEqual((await client.post('/chat/files', json={'attachment': record['id']}, headers=headers)).status, 404)
        refuse.clear()
        # The bytes decide the type, and the answer is never a page of this origin.
        self.assertEqual(response.headers['X-File-Type'], 'text/html')
        self.assertEqual(response.headers['Content-Type'], 'application/octet-stream')
        self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
        self.assertTrue(response.headers['Content-Disposition'].startswith('attachment;'))
        self.assertIn('sandbox', response.headers['Content-Security-Policy'])
        # A direct navigation, a wrong CSRF, an unknown and another login's file are refused.
        self.assertEqual((await client.get('/chat/files')).status, 405)
        self.assertEqual((await client.post('/chat/files', json={'attachment': record['id']}, headers={
            **headers, 'X-CSRFToken': 'wrong'})).status, 403)
        self.assertEqual((await client.post('/chat/files', json={'attachment': str(uuid4())},
                                            headers=headers)).status, 404)
        other_cookie, _ = self.login({**self.owner, 'subject': str(uuid4())})
        self.assertEqual((await client.post('/chat/files', json={'attachment': record['id']}, headers={
            **headers, 'Cookie': 'sessionid=' + other_cookie, 'X-CSRFToken': 'y' * 32})).status, 404)
        # A shown file comes through the gateway's owner-checked reader.
        file, message = str(uuid4()), str(uuid4())
        reads = []
        def shown(cookie, conversation, message_id, file_id):
            reads.append((cookie, conversation, message_id, file_id))
            if file_id != file:
                raise ProviderDenied('Shown file not found.')
            return {'name': 'report.md', 'type': 'text/markdown'}, b'# Report'
        self.coordinator.gateway.shown_file = shown
        values = {'conversation': self.conversation, 'message': message, 'file': file}
        response = await client.post('/chat/files', json=values, headers=headers)
        self.assertEqual((response.status, await response.read()), (200, b'# Report'))
        self.assertEqual((response.headers['X-File-Type'], response.headers['X-File-Name']),
                         ('text/markdown', 'report.md'))
        self.assertEqual(reads, [(self.cookie, self.conversation, message, file)])
        self.assertEqual(delivered[-1], member_record(self.owner, 'shown_file', values))
        refuse.append(True)
        self.assertEqual((await client.post('/chat/files', json=values, headers=headers)).status, 404)
        self.assertEqual(len(reads), 1)
        refuse.clear()
        self.assertEqual((await client.post('/chat/files', json={**values, 'file': str(uuid4())},
                                            headers=headers)).status, 404)
        self.assertEqual((await client.post('/chat/files', json={**values, 'extra': 1},
                                            headers=headers)).status, 400)

    async def check_speech_parts(self, client, headers, sent, refusals):
        """ADR 0305 slice 2: Listen with the company voice. The edge reads the reply from the login's own
        conversation, makes its speech text and parts, and sends one part to the web application; the page names the
        reply and the part, never the text. A reply that is not the login's, not complete, or past its parts is not
        found, with nothing sent."""
        reply, running, streaming = str(uuid4()), str(uuid4()), str(uuid4())
        streaming_chunks = [
            'Sure, I checked your calendar and found three meetings scheduled for today. ',
            'First, you have a standup at nine.',
        ]
        def history(cookie, conversation):
            if cookie != self.cookie or conversation != self.conversation:
                raise ProviderDenied('Conversation not found.')
            return [{'message': reply, 'outcome': 'completed',
                     'chunks': ['Read https://example.com/a first. ', 'Then this sentence follows. ' * 20]},
                    {'message': running, 'outcome': 'incomplete', 'chunks': ['Working.']},
                    {'message': streaming, 'outcome': 'incomplete', 'chunks': list(streaming_chunks)}]
        self.coordinator.gateway.history = history
        values = {'conversation': self.conversation, 'message': reply, 'part': 0}
        response = await client.post('/chat/speech', json=values, headers=headers)
        self.assertEqual((response.status, response.headers['Content-Type'], response.headers['X-Speech-Parts'],
                          await response.read()), (200, 'audio/mpeg', '2', b'ID3 audio'))
        self.assertTrue(sent[-1]['text'].startswith('Read first. Then this sentence follows. Then this sentence'))
        self.assertEqual({key: sent[-1][key] for key in ('conversation', 'message', 'part')}, values)
        self.assertEqual((await client.post('/chat/speech', json={**values, 'part': 1}, headers=headers)).status, 200)
        # Optional member voice style override forwards to Django after shape validation.
        self.assertEqual((await client.post('/chat/speech', json={**values, 'voice': 'shimmer'}, headers=headers)).status, 200)
        self.assertEqual(sent[-1]['voice'], 'shimmer')
        # Fixed-phrase preview accepts {preview: true, voice?} and wake greeting accepts {greeting: true, voice?}.
        self.assertEqual((await client.post('/chat/speech', json={'preview': True, 'voice': 'shimmer'}, headers=headers)).status, 200)
        self.assertEqual(sent[-1], {'preview': True, 'voice': 'shimmer'})
        self.assertEqual((await client.post('/chat/speech', json={'greeting': True, 'voice': 'shimmer'}, headers=headers)).status, 200)
        self.assertEqual(sent[-1], {'greeting': True, 'voice': 'shimmer'})
        # Streaming read-aloud (`stream: true`) serves settled parts of a running reply from stored chunks only.
        stream_values = {'conversation': self.conversation, 'message': streaming, 'part': 0, 'stream': True}
        stream_resp = await client.post('/chat/speech', json=stream_values, headers=headers)
        self.assertEqual((stream_resp.status, stream_resp.headers['X-Speech-Parts'], stream_resp.headers['X-Speech-Final']),
                         (200, '1', '0'))
        self.assertEqual(sent[-1]['text'],
                         'Sure, I checked your calendar and found three meetings scheduled for today.')
        count = len(sent)
        other_cookie, other_conversation = self.login({**self.owner, 'subject': str(uuid4())})
        for body, extra, status in (({**values, 'part': 2}, {}, 404), ({**values, 'message': running}, {}, 404),
                                    ({**values, 'message': running, 'stream': True}, {}, 404),
                                    ({**stream_values, 'part': 1}, {}, 404),
                                    ({**values, 'stream': 'yes'}, {}, 400),
                                    ({**values, 'voice': 'bad voice!'}, {}, 400),
                                    ({'preview': False}, {}, 400),
                                    ({'preview': True, 'text': 'Say this.'}, {}, 400),
                                    ({'greeting': False}, {}, 400),
                                    ({'greeting': True, 'text': 'Say this.'}, {}, 400),
                                    ({**values, 'conversation': str(uuid4())}, {}, 404),
                                    ({**values, 'conversation': other_conversation},
                                     {'Cookie': 'sessionid=' + other_cookie, 'X-CSRFToken': 'y' * 32}, 404),
                                    ({**values, 'part': 'x'}, {}, 400), ({**values, 'text': 'Say this.'}, {}, 400),
                                    (values, {'X-CSRFToken': 'wrong'}, 403)):
            with self.subTest(body=body, extra=list(extra)):
                self.assertEqual((await client.post('/chat/speech', json=body, headers={**headers, **extra})).status, status)
        self.assertEqual(len(sent), count)
        # The web application's plain refusal passes, plus X-CSRF-Failure pass-through for browser recovery;
        # an answer that is neither audio nor an expected refusal becomes 502.
        refusals.extend([
            (429, 'application/json', b'{"error": "allowance"}'),
            (403, 'text/plain', b'This page is out of date.', {'X-CSRF-Failure': '1'}),
            (200, 'text/html', b'<p>'),
        ])
        refused = await client.post('/chat/speech', json=values, headers=headers)
        self.assertEqual((refused.status, await refused.json()), (429, {'error': 'allowance'}))
        csrf_refused = await client.post('/chat/speech', json=values, headers=headers)
        self.assertEqual((csrf_refused.status, csrf_refused.headers.get('X-CSRF-Failure')), (403, '1'))
        self.assertEqual((await client.post('/chat/speech', json=values, headers=headers)).status, 502)

    async def test_conversation_file_reads_are_closed_and_owner_scoped(self):
        """ADR 0178 file versions and the ADR 0189 conversation file list."""
        response = await self.post('shown_versions', {'conversation': self.conversation, 'path': 'out/plan.md'})
        self.assertEqual(response.status, 200)
        self.assertEqual([item['path'] for item in await response.json()], ['out/plan.md'])
        self.assertEqual((await self.post('shown_versions', {'conversation': str(uuid4()), 'path': 'a.md'})).status, 404)
        for path in ('/etc/passwd', '', 'x' * 600):
            with self.subTest(path=path):
                self.assertEqual((await self.post('shown_versions', {'conversation': self.conversation, 'path': path})).status, 404)
        self.assertEqual((await self.post('shown_versions', {'conversation': self.conversation})).status, 400)

        response = await self.post('conversation_files', {'conversation': self.conversation})
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.json(), {'files': [{'path': 'out/plan.md', 'op': 'write', 'at': 5.0}],
                                                 'truncated': False})
        self.assertEqual((await self.post('conversation_files', {'conversation': str(uuid4())})).status, 404)
        self.assertEqual((await self.post('conversation_files', {'conversation': 'not-an-id'})).status, 404)
        for body in ({}, {'conversation': self.conversation, 'subject': str(uuid4())},
                     {'conversation': self.conversation, 'path': 'a.md'}):
            with self.subTest(body=body):
                self.assertEqual((await self.post('conversation_files', body)).status, 400)
        # An answer outside the closed shape is refused at the gateway, not passed on.
        for bad in ({'files': [{'path': '.ssh/id', 'op': 'read', 'at': 1}], 'truncated': False},
                    {'files': [{'path': 'a.md', 'op': 'read', 'at': 1, 'text': 'x'}], 'truncated': False},
                    {'files': [], 'truncated': False, 'extra': 1}):
            with self.subTest(bad=bad):
                self.conversation_files = bad
                self.assertEqual((await self.post('conversation_files', {'conversation': self.conversation})).status, 404)

    async def test_run_usage_reads_the_logins_own_runs(self):
        """ADR 0178: the ledger is asked with the login's owner; the client names only runs."""
        reads = []
        run = str(uuid4())
        self.coordinator.run_usage_reader = lambda owner, runs: reads.append((owner, runs)) or {
            'schema': 1, 'runs': {run: {'rounds': 2, 'input_tokens': 10, 'output_tokens': 2, 'estimated_micro_usd': 40,
                                        'unpriced': False}}}
        response = await self.post('run_usage', {'runs': [run]})
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())['runs'][run]['rounds'], 2)
        self.assertEqual(reads, [(self.owner, [run])])
        # ADR 0178: only the closed fields reach the page; a key field never does.
        self.coordinator.run_usage_reader = lambda owner, runs: {'schema': 1, 'runs': {run: {
            'rounds': 1, 'input_tokens': 1, 'output_tokens': 1, 'estimated_micro_usd': 1, 'unpriced': False,
            'key_handle': 'secret-handle',
            'models': [{'model': 'm', 'label': 'Ours', 'revision': 2, 'effort': 'high', 'endpoint': 'e' * 64,
                        'key_ref': 'k'}, {'model': 'm', 'label': 'Ours', 'revision': 2, 'effort': 'turbo'}]}}}
        answer = await (await self.post('run_usage', {'runs': [run]})).json()
        # The effort passes; an unknown one drops its entry.
        self.assertEqual(answer['runs'][run], {'rounds': 1, 'input_tokens': 1, 'output_tokens': 1,
            'estimated_micro_usd': 1, 'unpriced': False,
            'models': [{'model': 'm', 'label': 'Ours', 'revision': 2, 'effort': 'high'}]})
        for body in ({'runs': ['x']}, {'runs': [str(uuid4())] * 101}, {'runs': run}):
            with self.subTest(body=body):
                self.assertEqual((await self.post('run_usage', body)).status, 404)
        self.assertEqual((await self.post('run_usage', {'runs': [run], 'tenant': self.owner['tenant']})).status, 400)
        self.assertEqual(len(reads), 1)
        # docs/editions.md decision 2g: without a reader the coordinator asks the content service with the login's cookie,
        # which checks the owner itself. A run of a model without a company price has no cost fields.
        asked, original_content = [], self.coordinator.content
        self.coordinator.content = lambda request: (asked.append(request) or {'schema': 1, 'runs': {run: {
            'rounds': 1, 'input_tokens': 9, 'output_tokens': 3, 'models': [
                {'model': 'm', 'label': 'm', 'revision': None, 'effort': None}]}}}
            if request['action'] == 'run_usage' else original_content(request))
        self.coordinator.run_usage_reader = None
        answer = await (await self.post('run_usage', {'runs': [run]})).json()
        self.assertEqual(answer['runs'][run], {'rounds': 1, 'input_tokens': 9, 'output_tokens': 3,
            'models': [{'model': 'm', 'label': 'm', 'revision': None, 'effort': None}]})
        self.assertEqual([(item['runs'], bool(item['cookie'])) for item in asked], [([run], True)])
        self.assertEqual(len(reads), 1)
        # ADR 0316 section 3: a background job shows the usage of all its attempts together. Each attempt is its own
        # run, and the queue counts them. A job with no attempt has none, and a usage read that fails still lists the
        # jobs. The page gets no turn identifier.
        from .dispatch_queue import attempt_run
        job, waiting, agent, turn = (str(uuid4()) for _ in range(4))
        runs = [attempt_run(turn, 1), attempt_run(turn, 2)]
        with closing(self.coordinator.queue(self.coordinator.identity(self.cookie))) as queue:
            queue.create_job(self.owner, job, agent=agent, origin_conversation=self.conversation, kind='background',
                             limits={'run_seconds': 1800, 'spend_micros': None, 'rounds': 50})
            queue.move_job(self.owner, job, 'queued', 'running')
            for _ in runs:
                queue.count_job_attempt(self.owner, job)
        listing = lambda: {'agent': agent, 'jobs': [{'id': job, 'turn': turn}, {'id': waiting, 'turn': None}]}
        self.coordinator.content = lambda request: listing() if request['action'] == 'jobs' else original_content(request)
        spent = {runs[0]: {'estimated_micro_usd': 40, 'unpriced': False}, runs[1]: {'estimated_micro_usd': 2, 'unpriced': True}}
        model = [{'model': 'm', 'label': 'Ours', 'revision': 2, 'effort': None}]

        def usage_of(answers):
            self.coordinator.run_usage_reader = lambda owner, asked: {'schema': 1, 'runs': {
                name: {**answers[name], 'models': model} for name in asked}}
        for answers, expected in (
                (spent, {'models': ['Ours'], 'estimated_micro_usd': 42, 'unpriced': True}),
                (dict.fromkeys(runs, {}), {'models': ['Ours'], 'estimated_micro_usd': None, 'unpriced': True}),
                ({}, None)):
            with self.subTest(answers=answers):
                usage_of(answers)
                if not answers:
                    self.coordinator.run_usage_reader = lambda owner, asked: (_ for _ in ()).throw(ProviderDenied('No.'))
                answer = await self.post('jobs', {'conversation': self.conversation})
                self.assertEqual((answer.status, await answer.json()), (200, [
                    {'id': job, 'usage': expected}, {'id': waiting, 'usage': None}]))
        # Amendment of 2026-12-28: a job, a goal's run and a turn that wait for their model provider say until when. The
        # queue knows the time, and a usage read that fails does not take it away.
        turn, now = str(uuid4()), time.time()
        with closing(self.allowed_queue()) as queue:
            queue.retire(self.owner, self.desktop['slot'])
            queue.enqueue(self.owner, turn, {
                'conversation': self.conversation, 'message': turn, 'bot_version': str(uuid4()), 'session_digest': 'a' * 64,
                'permission_revision': 1, 'statement_version': 1}, background=True, job=job)
            queue.acquire(self.owner, 'bot')
            self.assertTrue(queue.retire(self.owner, turn, resume=('provider-rate-limit', now, now + 300)))
        goals = {'goal': {'running': True, 'waits_until': None, 'agent': agent, 'job': job},
                 'history': [{'message': turn, 'outcome': 'incomplete'}]}
        self.coordinator.content = lambda request: (listing() if request['action'] == 'jobs'
                                                    else copy.deepcopy(goals.get(request['action'])) or original_content(request))
        self.assertEqual(await (await self.post('jobs', {'conversation': self.conversation})).json(), [
            {'id': job, 'usage': None, 'waits_until': now + 300}, {'id': waiting, 'usage': None}])
        self.assertEqual(await (await self.post('goal', {'conversation': self.conversation})).json(),
                         {'running': True, 'waits_until': now + 300})
        (shown,) = await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertEqual((shown['state'], shown['waiting'], shown['waits_until']), ('queued', 'provider', now + 300))
        goals['goal'] = {'running': False, 'waits_until': 5.0, 'agent': agent, 'job': None}
        self.assertEqual(await (await self.post('goal', {'conversation': self.conversation})).json(),
                         {'running': False, 'waits_until': 5.0})
        # A job, a goal's run and a routine's turn that wait for their member's answer show the question. The member's
        # answer goes to the content service first, then ends the wait once and wakes the host.
        goals['goal'], stored, woken = {'running': True, 'waits_until': None, 'agent': agent, 'job': job}, [], []
        questions, state = [{'question': 'Which folder?', 'choices': ['A', 'B'], 'multi_select': False}], {}

        closed = ProviderDenied('Background question closed.')
        closed.diagnostic = {'code': 'turn-ended', 'stage': 'turn'}

        def content(request):
            if request['action'] == 'question_answer':
                stored.append({name: value for name, value in request.items() if name != 'cookie'})
                if state.get('fails') is not None:
                    raise state['fails']
                if request.get('check_only'):
                    if state.get('stored_text') == request['text']:
                        return True
                    raise closed
                state['stored_text'] = request['text']
                return True
            asked = {'answered': True} if state.get('answered') else {
                'answered': False, 'number': 1, 'questions': questions}
            if request['action'] == 'jobs':
                return {'agent': agent, 'jobs': [{'id': job, 'turn': turn, 'question': asked}, {
                    'id': waiting, 'turn': None, 'question': None}]}
            if request['action'] == 'history':
                return [{'message': turn, 'outcome': 'incomplete', 'question': asked}]
            return copy.deepcopy(goals.get(request['action'])) or original_content(request)
        self.coordinator.content, self.coordinator.turn_queued = content, woken.append

        reply = {'conversation': self.conversation, 'turn': turn, 'question': 1, 'text': 'A'}
        jobs = lambda: self.post('jobs', {'conversation': self.conversation})
        # The job asked, and its worker has not ended yet: the page reads again soon.
        self.assertEqual((await (await jobs()).json())[0], {'id': job, 'usage': None, 'waits_until': now + 300, 'asks': True})
        self.assertEqual(await (await self.post('question_answer', reply)).json(), {'answered': False})
        self.assertEqual(stored, [{'action': 'question_answer', **reply, 'check_only': True}])
        stored.clear()
        with closing(self.allowed_queue()) as queue, patch.object(queue, 'wall', return_value=now + 301):
            slot = queue.acquire(self.owner, 'bot')['slot']
            self.assertTrue(queue.retire(self.owner, slot, resume=('member-answer', now + 301, now + 1301)))
        shown_question = {'number': 1, 'questions': questions, 'turn': turn}
        self.assertEqual((await (await jobs()).json())[0], {
            'id': job, 'usage': None, 'waits_until': now + 1301, 'paused': 1000.0, 'question': shown_question})
        self.assertEqual(await (await self.post('goal', {'conversation': self.conversation})).json(),
                         {'running': True, 'waits_until': now + 1301, 'asks': True})
        (shown,) = await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertEqual((shown['waiting'], shown['waits_until'], shown['question']), ('answer', now + 1301, shown_question))
        for wrong, status in (({'text': ' '}, 404), ({'text': 'x' * 9000}, 404), ({'question': 3}, 404),
                              ({'question': True}, 404), ({'turn': 'x'}, 404), ({'owner': self.owner}, 400)):
            with self.subTest(wrong=wrong):
                self.assertEqual((await self.post('question_answer', {**reply, **wrong})).status, status)
        self.assertEqual((stored, woken), ([], []))
        # The content service refuses a question that is closed: the answer is late. Another refusal is an error. In
        # neither case does the turn stop waiting.
        for state['fails'], status, body in ((closed, 200, {'answered': False}), (ProviderDenied('No.'), 404, None)):
            answer = await self.post('question_answer', reply)
            self.assertEqual((answer.status, await answer.json() if body else None), (status, body))
        state.pop('fails', None)
        # First answer ends the wait and wakes the host; repeating the identical answer succeeds idempotently without
        # waking again, while a different answer reports answered=False.
        other = {**reply, 'text': 'B'}
        self.assertEqual([await (await self.post('question_answer', body)).json() for body in (reply, reply, other)],
                         [{'answered': True}, {'answered': True}, {'answered': False}])
        self.assertEqual((stored, woken), (
            [{'action': 'question_answer', **reply}] * 3
            + [{'action': 'question_answer', **reply, 'check_only': True},
               {'action': 'question_answer', **other, 'check_only': True}],
            [self.owner]))
        self.assertNotIn('question', (await (await jobs()).json())[0])
        # An answer that was stored before a crash of this service ends the wait at the next read of the page.
        with closing(self.allowed_queue()) as queue:
            slot = queue.acquire(self.owner, 'bot')['slot']
            self.assertTrue(queue.retire(self.owner, slot, resume=('member-answer', time.time(), time.time() + 1000)))
        state['answered'] = True
        self.assertIsNone((await (await jobs()).json())[0]['question'])
        self.assertEqual(woken, [self.owner] * 2)
        with closing(self.allowed_queue()) as queue:
            self.assertFalse(queue.answer_awaited(self.owner, turn))

    async def test_admission_guard_binds_private_chat_to_the_authenticated_owner_and_peer(self):
        calls = []

        def guard(owner, capability):
            calls.append((capability, owner))
            return {'admitted': True}

        self.coordinator.guard = guard
        response = await self.post('submit', {
            'conversation': self.conversation,
            'request': str(uuid4()),
            'text': 'admitted question',
        })
        self.assertEqual(response.status, 200)
        self.assertEqual(calls, [('private_chat', self.owner)])

    async def test_the_edge_names_only_the_published_assistant_kinds_and_relays_answers(self):
        """ADR 0209 phase 2: the chat edge takes the assistant kinds from the published
        summary of the signed-in owner, never from the client; it forwards the
        page's answer and failure for the content service to check."""
        from .assistant_contract import company_key, sign_answer
        self.assertEqual((await self.post('bots', {})).status, 200)
        self.coordinator.assistant_reader = lambda tenant, subject: (
            'a' * 64, {'admin_assistant': {}} if (tenant, subject) == (self.owner['tenant'], self.owner['subject'])
            else None)
        self.assertEqual((await self.post('bots', {})).status, 200)
        self.assertEqual((await self.post('bots', {'assistants': ['admin_assistant']})).status, 400)
        self.assertEqual(self.assistant_requests[:2], [{'action': 'bots'},
                                                       {'action': 'bots', 'assistants': ['admin_assistant']}])
        self.coordinator.assistant_reader = lambda tenant, subject: (_ for _ in ()).throw(ProviderDenied('down'))
        self.assertEqual((await self.post('bots', {})).status, 200)
        self.assertEqual(self.assistant_requests[-1], {'action': 'bots'})
        self.assertEqual((await self.post('assistant_calls', {})).status, 200)
        answer = sign_answer(company_key('x', self.owner['tenant']), self.owner['tenant'], self.owner['subject'],
                             call=str(uuid4()), name='list_records', status='ok', content='{}')
        self.assertEqual((await self.post('assistant_result', {'answer': answer})).status, 200)
        self.assertEqual(self.assistant_requests[-1], {'action': 'assistant_result', 'answer': answer})
        self.assertNotEqual((await self.post('assistant_result', {'answer': {**answer, 'extra': 1}})).status, 200)
        self.assertEqual((await self.post('assistant_unavailable', {'call': answer['call']})).status, 200)
        self.assertNotEqual((await self.post('assistant_unavailable', {'call': 'not-a-call'})).status, 200)

    async def test_refused_admission_owner_is_not_provisioned(self):
        seen = []

        def guard(owner, capability):
            raise ProviderDenied('Profile admission denied.')

        self.coordinator.guard = guard
        self.coordinator.owner_seen = seen.append
        response = await self.post('bots', {})
        self.assertEqual(response.status, 404)
        self.assertEqual(seen, [])


    async def test_the_member_lists_their_own_conversations_with_the_cookie_only(self):
        """ADR 0106: the session owns the list and an older cursor grants nothing."""
        response = await self.post('conversations', {})
        self.assertEqual(response.status, 200)
        self.assertEqual([item['conversation'] for item in await response.json()], [self.conversation])
        self.assertEqual((await self.post('conversations', {'before': self.conversation})).status, 200)
        self.assertEqual((await self.post('conversations', {'bot': str(uuid4())})).status, 200)
        for body in ({'subject': str(uuid4())}, {'bot': str(uuid4()), 'subject': str(uuid4())}):
            with self.subTest(body=body):
                self.assertEqual((await self.post('conversations', body)).status, 400)
        self.assertEqual(self.listed, 3)
        self.assertEqual(await (await self.post('active', {})).json(),
                         [{'conversation': self.conversation, 'bot': None}])
        self.assertEqual((await self.post('active', {'subject': str(uuid4())})).status, 400)
        self.assertEqual(await (await self.post('ensure', {})).json(), self.conversation)
        self.assertEqual((await self.post('ensure', {'owner': self.owner})).status, 400)
        self.allowed = False
        self.assertEqual((await self.post('conversations', {})).status, 403)

    async def test_completed_answer_feedback_is_private_chat_and_closed(self):
        message = str(uuid4())
        self.messages.append({'message': message, 'request': str(uuid4()), 'text': 'Question',
                              'chunks': ['Answer'], 'outcome': 'completed'})
        calls = []

        def guard(owner, capability):
            calls.append((capability, owner['subject']))

        self.coordinator.guard = guard
        body = {'conversation': self.conversation, 'message': message,
                'rating': 'useful', 'comment': 'Saved me time.'}
        response = await self.post('feedback', body)
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.json(), {'rating': 'useful', 'comment': 'Saved me time.'})
        self.assertEqual(calls, [('private_chat', self.owner['subject'])])
        self.assertEqual(self.messages[0]['feedback'], {'rating': 'useful', 'comment': 'Saved me time.'})
        for invalid in ({**body, 'rating': 'other'}, {**body, 'comment': 'x' * 2049},
                        {**body, 'owner': self.owner}, {**body, 'message': str(uuid4())}):
            with self.subTest(invalid=invalid):
                self.assertIn((await self.post('feedback', invalid)).status, (400, 404))

    async def test_rename_is_private_chat_audited_and_answers_others_as_not_found(self):
        """ADR 0202 amendment of 2026-10-21: the owner's own conversation only; each
        rename has a record that names the conversation and never the title."""
        calls, audit = [], []

        def guard(owner, capability):
            calls.append((capability, owner['subject']))

        class Audit:
            def reserve(inner, value):
                audit.append((value, 'reserved'))
                return 'r1'

            def outcome(inner, value, request, outcome):
                audit.append((value, outcome))

        # Without the audit reservation no action runs, and no typing warm-up reaches the host.
        self.coordinator.audit_sink = Mock(**{'reserve.side_effect': ProviderDenied('Audit unavailable.')})
        for action, values in (('warmup', {}), ('rename', {'conversation': self.conversation, 'title': 'Plan'})):
            self.assertEqual((await self.post(action, values)).status, 404)
        self.assertEqual((self.warmup.calls, getattr(self, 'renames', [])), ([], []))
        self.coordinator.guard = guard
        self.coordinator.audit_sink = Audit()
        response = await self.post('rename', {'conversation': self.conversation, 'title': '  Budget review '})
        self.assertEqual((response.status, await response.json()), (200, {'title': 'Budget review', 'renamed': True}))
        self.assertEqual(calls, [('private_chat', self.owner['subject'])])
        self.assertEqual([outcome for _, outcome in audit], ['reserved', 'succeeded'])
        self.assertEqual(audit[0][0], member_record(
            self.owner, 'rename', {'conversation': self.conversation, 'title': '  Budget review '}))
        self.assertNotIn('Budget', json.dumps([value for value, _ in audit]))
        response = await self.post('rename', {'conversation': self.conversation, 'title': ''})
        self.assertEqual(await response.json(), {'title': 'Question', 'renamed': False})
        self.assertEqual(audit[-2][0], member_record(self.owner, 'rename', {'conversation': self.conversation, 'title': ''}))
        # Another conversation is not found, after its reservation, and is recorded as failed.
        self.assertEqual((await self.post('rename', {'conversation': str(uuid4()), 'title': 'Taken'})).status, 404)
        self.assertEqual(audit[-1][1], 'failed')
        # A title outside the limits, or a malformed body, is refused before any reservation.
        count = len(audit)
        for body in ({'conversation': self.conversation, 'title': 'x' * 121},
                     {'conversation': self.conversation, 'title': 'Two\nlines'},
                     {'conversation': self.conversation, 'title': 5},
                     {'conversation': 'not-an-id', 'title': 'Plan'}):
            with self.subTest(body=body):
                self.assertEqual((await self.post('rename', body)).status, 404)
        for body in ({'conversation': self.conversation}, {'conversation': self.conversation, 'title': 'Plan', 'owner': self.owner}):
            with self.subTest(body=body):
                self.assertEqual((await self.post('rename', body)).status, 400)
        self.assertEqual(len(audit), count)
        self.assertEqual(self.renames, ['  Budget review ', ''])
        # A second member's login cannot rename the first member's conversation.
        other = {**self.owner, 'subject': str(uuid4()), 'workspace': str(uuid4())}
        cookie, _ = self.login(other)
        response = await self.client.post('/chat/api/rename', json={'conversation': self.conversation, 'title': 'Mine'},
                                          headers={'Origin': 'https://chat.test', 'Cookie': 'sessionid=' + cookie,
                                                   'X-CSRFToken': 'y' * 32})
        self.assertEqual(response.status, 404)
        self.assertEqual(self.renames, ['  Budget review ', ''])
        # ADR 0316 section 3: so is the member's stop of a background job, and its record names the job.
        job, original_content = str(uuid4()), self.coordinator.gateway.content
        closed = ProviderDenied('Background question closed.')
        closed.diagnostic = {'code': 'turn-ended', 'stage': 'turn'}
        original_coord_content = self.coordinator.content
        self.coordinator.gateway.content = lambda request: (
            {'stopping': True} if request['action'] == 'job_stop' else original_content(request))
        self.coordinator.content = lambda request: (
            (_ for _ in ()).throw(closed) if request['action'] == 'question_answer' else original_coord_content(request))
        calls.clear()
        audit.clear()
        stop = {'conversation': self.conversation, 'job': job}
        self.assertEqual(await (await self.post('job_stop', stop)).json(), {'stopping': True})
        self.assertEqual((calls, audit), ([('private_chat', self.owner['subject'])], [
            (member_record(self.owner, 'job_stop', stop), outcome) for outcome in ('reserved', 'succeeded')]))
        # So is the member's answer to a question of background work. Its record names the turn and never has the text.
        answer = {'conversation': self.conversation, 'turn': str(uuid4()), 'question': 0, 'text': 'Private words'}
        self.assertEqual((await self.post('question_answer', {**answer, 'text': ''})).status, 404)
        calls.clear()
        audit.clear()
        self.assertEqual(await (await self.post('question_answer', answer)).json(), {'answered': False})
        self.assertEqual((calls, [outcome for _, outcome in audit]), (
            [('private_chat', self.owner['subject'])], ['reserved', 'refused']))
        self.assertEqual(audit[0][0]['fields'], {'conversation': self.conversation, 'turn': answer['turn']})

    async def test_conversation_search_is_private_chat_unaudited_and_closed(self):
        """ADR 0204: the owner's search is a private_chat read with a closed body. Like the
        owner's other reads of their own content, it has no audit record."""
        calls, audit = [], []

        def guard(owner, capability):
            calls.append((capability, owner['subject']))

        class Audit:
            def reserve(inner, value):
                audit.append(value)
                return 'r1'

            def outcome(inner, value, request, outcome):
                audit.append(outcome)

        self.coordinator.guard = guard
        self.coordinator.audit_sink = Audit()
        response = await self.post('conversation_search', {'query': 'budget'})
        self.assertEqual(response.status, 200)
        self.assertEqual([item['conversation'] for item in (await response.json())['results']], [self.conversation])
        self.assertEqual(calls, [('private_chat', self.owner['subject'])])
        cursor = f'{self.conversation}:4'
        response = await self.post('conversation_search', {'query': 'nothing here', 'cursor': cursor})
        self.assertEqual(await response.json(), {'results': [], 'cursor': None})
        self.assertEqual(self.searches, [{'action': 'conversation_search', 'query': 'budget'},
                                         {'action': 'conversation_search', 'query': 'nothing here', 'cursor': cursor}])
        self.assertEqual(audit, [])
        # Text or a cursor outside the limits is refused before the content service.
        for body in ({'query': 'x'}, {'query': 'x' * 201}, {'query': 'Bell\x07'}, {'query': 5},
                     {'query': 'budget', 'cursor': 'not-a-cursor'}, {'query': 'budget', 'cursor': 3}):
            with self.subTest(body=body):
                self.assertEqual((await self.post('conversation_search', body)).status, 404)
        for body in ({}, {'query': 'budget', 'owner': self.owner}, {'query': 'budget', 'limit': 50},
                     {'query': 'budget', 'subject': self.owner['subject']}):
            with self.subTest(body=body):
                self.assertEqual((await self.post('conversation_search', body)).status, 400)
        self.assertEqual(len(self.searches), 2)
        self.assertEqual(audit, [])

    async def test_a_new_turn_wakes_the_owners_host_once(self):
        # Idle hosts tick every two seconds; a Send wakes its host
        # at once, and a resend of the same turn does not.
        self.coordinator.turn_queued = Mock()
        message = str(uuid4())
        self.coordinator.enqueue(self.cookie, self.conversation, message)
        self.coordinator.turn_queued.assert_called_once_with(self.owner)
        self.coordinator.enqueue(self.cookie, self.conversation, message)
        self.coordinator.turn_queued.assert_called_once_with(self.owner)

    async def test_a_held_queue_tells_queued_turns_why_they_wait(self):
        # A drain that holds the queue (an extension's) gives each queued turn its fields; the page hears that,
        # and a turn the host later refused keeps its reason after the page closes it.
        payload = {'conversation': self.conversation, 'request': str(uuid4()), 'text': 'during the drain'}
        first = await (await self.post('submit', payload)).json()
        before = self.coordinator.changes(self.cookie, self.conversation)
        self.coordinator.queued_wait = lambda: {'waiting': 'example-hold', 'next': 'example'}
        self.assertNotEqual(self.coordinator.changes(self.cookie, self.conversation), before)
        history = await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertEqual((history[0]['state'], history[0]['waiting'], history[0]['next']),
                         ('queued', 'example-hold', 'example'))
        self.coordinator.queued_wait = lambda: None
        history = await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertNotIn('next', history[0])
        self.assertNotEqual(history[0]['waiting'], 'example-hold')
        from .denials import diagnostic
        with closing(self.coordinator.queue(self.session(hashlib.sha256(self.cookie.encode()).hexdigest())['payload'])) as queue:
            queue.record_failure(self.owner, first['run'], diagnostic('session-unavailable'))
        self.assertEqual((await self.post('cancel', {'run': first['run']})).status, 200)
        history = await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertEqual(history[0]['outcome'], 'canceled')
        self.assertEqual(history[0]['failure']['code'], 'session-unavailable')


    async def test_first_cancel_of_a_run_the_host_cannot_stop_yet_is_accepted(self):
        # GUI sweep 2026-10-11: the first Cancel answered 404 while the run was
        # not yet bound to the host slot; a second one succeeded.
        submitted = await (await self.post('submit', {
            'conversation': self.conversation, 'request': str(uuid4()), 'text': 'Long job'})).json()
        # Before a turn is admitted, steering reports steered=False so the client can submit normally.
        steer_queued = await self.post('steer', {
            'conversation': self.conversation, 'request': str(uuid4()), 'text': 'Focus on logs'})
        self.assertEqual((steer_queued.status, await steer_queued.json()), (200, {'steered': False}))
        with closing(self.admission_queue(self.path, eligible=lambda *args: True,
                generation=lambda owner: 1, fenced=lambda proof: True)) as queue:
            queue.retire(self.owner, self.desktop['slot'])
            queue.acquire(self.owner, 'bot')
        # While admitted, /chat/api/steer targets that active turn and preserves the spoken mark.
        bad_steer = await self.post('steer', {
            'conversation': self.conversation, 'request': str(uuid4()), 'text': 'bad', 'spoken': 'yes'})
        self.assertEqual(bad_steer.status, 404)
        steer_ok = await self.post('steer', {
            'conversation': self.conversation, 'request': str(uuid4()),
            'text': 'Check staging too', 'spoken': True})
        self.assertEqual((steer_ok.status, await steer_ok.json()),
                         (200, {'steered': True, 'message': submitted['run'], 'sequence': 0}))
        self.assertEqual(self.messages[0]['steering'],
                         [{'sequence': 0, 'text': 'Check staging too', 'spoken': True}])
        # If the turn ended right as the steer arrived, chat_service reports steered=False.
        self.messages[0]['outcome'] = 'completed'
        steer_race = await self.post('steer', {
            'conversation': self.conversation, 'request': str(uuid4()), 'text': 'Late note'})
        self.assertEqual((steer_race.status, await steer_race.json()), (200, {'steered': False}))
        self.messages[0]['outcome'] = 'incomplete'
        # An internal issue, ADR 0300: a turn queued behind its own conversation's running turn says that this agent
        # is still busy.
        history = await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertNotIn('waiting', history[0])
        queued = await (await self.post('submit', {
            'conversation': self.conversation, 'request': str(uuid4()), 'text': 'Next job'})).json()
        history = await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertEqual([turn.get('waiting') for turn in history if turn['run'] == queued['run']], ['agent'])
        def refuse(owner, run):
            raise ProviderDenied('Bot no longer owns the host slot.')
        self.coordinator.cancel_active = refuse
        response = await self.post('cancel', {'run': submitted['run']})
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.json(), {'state': 'canceling'})
        history = await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertEqual(history[0]['state'], 'canceling')
        # The run may still be running, so neither the turn's end
        # nor its outcome says canceled yet.
        self.assertNotIn('failure', history[0])
        self.assertEqual(history[0]['outcome'], 'incomplete')
        # Take control still learns that the stop failed.
        with self.assertRaisesRegex(ProviderDenied, 'host slot'):
            self.coordinator.take_control(self.cookie, self.owner, submitted['run'])
        # Once the host retires the run it has stopped, and the turn closes.
        with closing(self.admission_queue(self.path, eligible=lambda *args: True,
                generation=lambda owner: 1, fenced=lambda proof: True)) as queue:
            queue.retire(self.owner, submitted['run'])
        history = await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertEqual((history[0]['state'], history[0]['outcome'], history[0]['failure']['code']),
                         ('retired', 'canceled', 'canceled-by-member'))
        history = await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertEqual(history[0]['outcome'], 'canceled')

    async def test_an_administrator_stops_a_members_running_turn_with_an_audit_record(self):
        """ADR 0195 tests 1 to 7: the content service names the run for a login with the
        stop standing; the turn must be that member's in the administrator's own company;
        the audit sink reservation comes before the cancellation and the sink gets its outcome; the
        member sees a plain notice; a finished run is not stopped again."""
        submitted = await (await self.post('submit', {
            'conversation': self.conversation, 'request': str(uuid4()), 'text': 'Long job'})).json()
        run = submitted['run']
        queue_for = self.allowed_queue
        with closing(queue_for()) as queue:
            queue.retire(self.owner, self.desktop['slot'])
            queue.acquire(self.owner, 'bot')
        admin = {'tenant': self.owner['tenant'], 'subject': str(uuid4()), 'workspace': str(uuid4())}
        admin_cookie, _ = self.login(admin)
        log, standing, current = [], {'stop': False}, {'run': run}
        original_content = self.coordinator.content
        def content(request):
            if request['action'] == 'activity_stop_target':
                login = self.logins.get(request['cookie'])
                if login is None or not standing['stop']:
                    raise ProviderDenied('Activity stop denied.')
                if request['owner'] != self.owner['subject'] or request['since'] != 1_800_000_000:
                    raise ProviderDenied('Run not found.')
                return {'run': current['run'], 'conversation': self.conversation}
            return original_content(request)
        self.coordinator.content = content
        class Audit:
            fail = False
            def reserve(self, record):
                log.append(('reserve', dict(record)))
                if self.fail:
                    raise ProviderDenied('Audit reservation unavailable.')
                return 'request-1'
            def outcome(self, record, request, outcome):
                log.append(('outcome', record, request, outcome))
        audit = Audit()
        self.coordinator.audit_sink = audit
        stop = lambda: self.stops.append(run) or log.append(('stop',))
        self.coordinator.cancel_active = lambda owner, value: stop() if value == run else None
        async def post(cookie, values):
            return await self.client.post('/chat/api/activity_stop', json=values, headers={
                'Origin': 'https://chat.test', 'Cookie': 'sessionid=' + cookie, 'X-CSRFToken': 'y' * 32})
        body = {'owner': self.owner['subject'], 'bot': None, 'since': 1_800_000_000}
        def state():
            return self.turn_state(run)
        # Without the stop standing (an Activity viewer only): not found, nothing reserved or canceled.
        self.assertEqual((await post(admin_cookie, body)).status, 404)
        standing['stop'] = True
        # Another shape, another member or start, and a run id on the wire are refused.
        for values in ({**body, 'since': 1}, {**body, 'owner': str(uuid4())}, {**body, 'run': run}, {'owner': body['owner']}):
            with self.subTest(values=values):
                self.assertIn((await post(admin_cookie, values)).status, (400, 404))
        # An administrator of another company whose content service named this run anyway.
        foreign_cookie, _ = self.login({**admin, 'tenant': str(uuid4())})
        self.assertEqual((await post(foreign_cookie, body)).status, 404)
        self.assertEqual((log, self.stops, state()), ([], [], 'admitted'))
        # A failed audit reservation cancels nothing.
        audit.fail = True
        self.assertEqual((await post(admin_cookie, body)).status, 404)
        self.assertEqual((state(), self.stops), ('admitted', []))
        audit.fail = False
        log.clear()
        response = await post(admin_cookie, body)
        self.assertEqual((response.status, await response.json()), (200, {'state': 'stopped'}))
        record = member_record(admin, 'activity_stop',
                               {'member': self.owner['subject'], 'bot': None, 'run': run})
        self.assertEqual(log, [('reserve', record), ('stop',), ('outcome', record, 'request-1', 'succeeded')])
        with closing(queue_for()) as queue:
            self.assertEqual(queue.failure(self.owner, run)['code'], 'stopped-by-administrator')
            queue.retire(self.owner, run)
        # The member's conversation says, in plain words, that an administrator stopped it.
        history = await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertEqual((history[0]['outcome'], history[0]['failure']['code']), ('canceled', 'stopped-by-administrator'))
        self.assertIn('A company administrator stopped this reply.', history[0]['failure']['message'])
        self.assertNotIn(admin['subject'], json.dumps(history))
        # A run that already ended is not stopped again, and the record says so.
        log.clear()
        response = await post(admin_cookie, body)
        self.assertEqual((response.status, await response.json()), (200, {'state': 'finished'}))
        self.assertEqual(log[-1][-1], 'refused')
        self.assertEqual(self.stops, [run])
        # ADR 0316: a restart interrupted the next turn, and its second attempt runs under its own run, which the
        # content service names. The Stop, its record and the page still name the turn.
        submitted = await (await self.post('submit', {
            'conversation': self.conversation, 'request': str(uuid4()), 'text': 'Long job'})).json()
        resumed = submitted['run']
        with closing(queue_for()) as queue:
            self.assertTrue(queue.retire(self.owner, queue.acquire(self.owner, 'bot')['slot'],
                                         resume=('host-restart', 1_800_000_000.0)))
            current['run'] = queue.acquire(self.owner, 'bot')['slot']
        self.assertNotEqual(current['run'], resumed)
        self.coordinator.cancel_active = lambda owner, value: self.stops.append(value)
        log.clear()
        response = await post(admin_cookie, body)
        self.assertEqual((response.status, await response.json()), (200, {'state': 'stopped'}))
        record = member_record(admin, 'activity_stop', {'member': self.owner['subject'], 'bot': None, 'run': resumed})
        self.assertEqual((log[0], self.stops[-1]), (('reserve', record), resumed))
        with closing(queue_for()) as queue:
            self.assertEqual(queue.failure(self.owner, resumed)['code'], 'stopped-by-administrator')
        history = await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertEqual([(turn['run'], turn.get('resumed')) for turn in history], [(run, None), (resumed, True)])

    async def test_a_stop_that_fails_after_the_committed_cancellation_records_the_exact_outcome(self):
        """ADR 0195 and the audit rule: each Stop records the cancellation that it made.
        A failure before the queue commit is failed. After the commit, a host stop that
        fails answers stopping and records unknown; a host stop that returned records
        succeeded even if the queue confirmation then fails. A repeated Stop asks the
        host again and records unknown. A run that another Cancel already ended is
        refused."""
        from .denials import diagnostic
        queue_for = self.allowed_queue
        admin = {'tenant': self.owner['tenant'], 'subject': str(uuid4()), 'workspace': str(uuid4())}
        admin_cookie, _ = self.login(admin)
        current, outcomes, stops = {}, [], []
        original_content = self.coordinator.content
        def content(request):
            if request['action'] == 'activity_stop_target':
                return {'run': current['run'], 'conversation': self.conversation}
            return original_content(request)
        self.coordinator.content = content
        class Audit:
            def reserve(self, record):
                return 'request-1'
            def outcome(self, record, request, outcome):
                outcomes.append(outcome)
        self.coordinator.audit_sink = Audit()
        async def new_run(admit=True):
            current['run'] = await self.cancellation_turn(admit=admit)
            outcomes.clear()
            stops.clear()
        def state():
            return self.turn_state(current['run'])
        def pending_administrator_stop():
            return self.controller_execute(
                'SELECT administrator_cancellation_prior FROM controller_execution.turns WHERE store=%s AND id=%s',
                (self.controller_store, current['run'])).fetchone()[0] is not None
        def stop():
            return self.coordinator.activity_stop(admin_cookie, self.owner['subject'], None, 1_800_000_000)
        def host_error(owner, run):
            stops.append(run)
            raise RuntimeError('host connection lost')
        def host_stop(owner, run):
            stops.append(run)
        # 1. The host stop fails with an unexpected error after the commit: stopping, unknown.
        await new_run()
        self.coordinator.cancel_active = host_error
        self.assertEqual(stop(), {'state': 'stopping'})
        self.assertEqual((outcomes, state(), stops), (['unknown'], 'canceling', [current['run']]))
        # 2. The host refuses the stop: stopping, unknown, as before.
        await new_run()
        self.coordinator.cancel_active = lambda owner, run: (_ for _ in ()).throw(ProviderDenied('host refused'))
        self.assertEqual(stop(), {'state': 'stopping'})
        self.assertEqual((outcomes, state()), (['unknown'], 'canceling'))
        # 3. The host stopped the run, then its confirmation in the queue fails: the
        # stop took effect (succeeded), but the turn's end is not known, so stopping.
        # The cancellation stays pending, and the run's retirement settles it.
        await new_run()
        self.coordinator.cancel_active = host_stop
        with patch.object(WorkspaceAdmission, 'confirm_cancellation',
                          side_effect=RuntimeError('queue write failed')):
            self.assertEqual(stop(), {'state': 'stopping'})
        self.assertEqual((outcomes, stops, state(), pending_administrator_stop()),
                         (['succeeded'], [current['run']], 'canceling', True))
        # A retry asks the host again and settles the pending cancellation: the run
        # stopped, but the retry made no cancellation of its own, so its record is
        # unknown and only the first Stop records succeeded.
        outcomes.clear()
        self.assertEqual(stop(), {'state': 'stopped'})
        self.assertEqual((outcomes, pending_administrator_stop()), (['unknown'], False))
        with closing(queue_for()) as queue:
            queue.retire(self.owner, current['run'])
            self.assertEqual(queue.failure(self.owner, current['run'])['code'], 'stopped-by-administrator')
        # 4. The queue cancellation fails before its commit: failed, nothing changed.
        await new_run()
        with patch.object(WorkspaceAdmission, 'cancel', side_effect=RuntimeError('database locked')):
            with self.assertRaisesRegex(RuntimeError, 'database locked'):
                stop()
        self.assertEqual((outcomes, state(), stops), (['failed'], 'admitted', []))
        # 5. The queue cancellation commits, then the queue raises (for example while its
        # lock is released): the stop goes on to the host, and the record says so.
        outcomes.clear()
        self.coordinator.cancel_active = host_stop
        original_cancel = WorkspaceAdmission.cancel
        def committed_then_raises(queue, *args, **kwargs):
            original_cancel(queue, *args, **kwargs)
            raise OSError('lock release failed')
        with patch.object(WorkspaceAdmission, 'cancel', committed_then_raises):
            self.assertEqual(stop(), {'state': 'stopped'})
        self.assertEqual((outcomes, stops), (['succeeded'], [current['run']]))
        # 6. A queued run that never started: the committed cancellation stops it.
        await new_run(admit=False)
        self.assertEqual(state(), 'queued')
        self.assertEqual(stop(), {'state': 'stopped'})
        self.assertEqual((outcomes, state(), stops), (['succeeded'], 'canceled', []))
        # 7. A run that the member's own Cancel already ended: nothing changed, refused.
        await new_run(admit=False)
        with closing(queue_for()) as queue:
            queue.cancel(self.owner, current['run'], participant=True)
        self.assertEqual(stop(), {'state': 'finished'})
        self.assertEqual((outcomes, state(), stops), (['refused'], 'canceled', []))
        # 8. An admitted run that the member's own Cancel is stopping: this Stop asks the
        # host again, as a repeated Cancel does, answers stopping, and records unknown;
        # the member's Cancel stays the turn's end.
        await new_run()
        with closing(queue_for()) as queue:
            queue.cancel(self.owner, current['run'], participant=True)
        self.assertEqual(stop(), {'state': 'stopping'})
        self.assertEqual((outcomes, state(), stops, pending_administrator_stop()),
                         (['unknown'], 'canceling', [current['run']], False))
        with closing(queue_for()) as queue:
            queue.retire(self.owner, current['run'])
            self.assertEqual(queue.failure(self.owner, current['run'])['code'], 'canceled-by-member')
        # 9. A repeated Stop while the host still fails asks the host again; both are unknown.
        await new_run()
        self.coordinator.cancel_active = host_error
        self.assertEqual(stop(), {'state': 'stopping'})
        self.assertEqual(stop(), {'state': 'stopping'})
        self.assertEqual((outcomes, stops), (['unknown', 'unknown'], [current['run']] * 2))
        # 10. A retry after the host comes back stops the run, and the administrator's
        # stop is the turn's end; the retry made no cancellation, so it is unknown.
        outcomes.clear()
        self.coordinator.cancel_active = host_stop
        self.assertEqual(stop(), {'state': 'stopped'})
        self.assertEqual(outcomes, ['unknown'])
        with closing(queue_for()) as queue:
            queue.retire(self.owner, current['run'])
            self.assertEqual(queue.failure(self.owner, current['run'])['code'], 'stopped-by-administrator')
        # 11. An interrupt after this Stop canceled an admitted run, in the queue or at the
        # host, records unknown and is not swallowed.
        await new_run()
        def committed_then_interrupted(queue, *args, **kwargs):
            original_cancel(queue, *args, **kwargs)
            raise KeyboardInterrupt()
        with patch.object(WorkspaceAdmission, 'cancel', committed_then_interrupted):
            with self.assertRaises(KeyboardInterrupt):
                stop()
        self.assertEqual((outcomes, state()), (['unknown'], 'canceling'))
        await new_run()
        self.coordinator.cancel_active = lambda owner, run: (_ for _ in ()).throw(KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            stop()
        self.assertEqual((outcomes, state()), (['unknown'], 'canceling'))
        # 12a. The run retires between the host stop and the confirmation: the Stop that
        # made the cancellation still records succeeded.
        await new_run()
        def stop_and_retire(owner, run):
            stops.append(run)
            with closing(queue_for()) as queue:
                queue.retire(self.owner, run)
        self.coordinator.cancel_active = stop_and_retire
        self.assertEqual(stop(), {'state': 'stopped'})
        self.assertEqual(outcomes, ['succeeded'])
        with closing(queue_for()) as queue:
            self.assertEqual(queue.failure(self.owner, current['run'])['code'], 'stopped-by-administrator')
        # 12a2. The host reports its own end of the run, and the run retires, before the
        # confirmation: the host's report stays the turn's end, so the Stop that made
        # the cancellation answers stopping and still records succeeded.
        await new_run()
        def stop_report_and_retire(owner, run):
            stops.append(run)
            with closing(queue_for()) as queue:
                queue.record_failure(self.owner, run, diagnostic('turn-interrupted'))
                queue.retire(self.owner, run)
        self.coordinator.cancel_active = stop_report_and_retire
        self.assertEqual(stop(), {'state': 'stopping'})
        self.assertEqual(outcomes, ['succeeded'])
        with closing(queue_for()) as queue:
            self.assertEqual(queue.failure(self.owner, current['run'])['code'], 'turn-interrupted')
        # 12a3. A concurrent repeat settles the administrator's stop before the maker's
        # confirmation: the maker's confirmation reads the stored end, so stopped.
        await new_run()
        def stop_and_settle(owner, run):
            stops.append(run)
            with closing(queue_for()) as queue:
                self.assertEqual(queue.confirm_cancellation(self.owner, run), 'stopped-by-administrator')
        self.coordinator.cancel_active = stop_and_settle
        self.assertEqual(stop(), {'state': 'stopped'})
        self.assertEqual((outcomes, pending_administrator_stop()), (['succeeded'], False))
        # 12a4. The host reports its own end of the run, then the confirmation's
        # transaction fails: nothing was settled, the reply is stopping, and the run's
        # retirement keeps the host's report as the turn's end.
        await new_run()
        def stop_and_report(owner, run):
            stops.append(run)
            with closing(queue_for()) as queue:
                queue.record_failure(self.owner, run, diagnostic('turn-interrupted'))
        self.coordinator.cancel_active = stop_and_report
        with patch.object(WorkspaceAdmission, '_settle_member_cancellation',
                          side_effect=sqlite3.OperationalError('database is locked')):
            self.assertEqual(stop(), {'state': 'stopping'})
        self.assertEqual((outcomes, pending_administrator_stop()), (['succeeded'], True))
        with closing(queue_for()) as queue:
            queue.retire(self.owner, current['run'])
            self.assertEqual(queue.failure(self.owner, current['run'])['code'], 'turn-interrupted')
        # 12b. A host refusal on a repeated Stop may still have reached the run: unknown.
        await new_run()
        self.coordinator.cancel_active = lambda owner, run: (_ for _ in ()).throw(ProviderDenied('host refused'))
        stop()
        outcomes.clear()
        self.assertEqual(stop(), {'state': 'stopping'})
        self.assertEqual(outcomes, ['unknown'])
        # 12c. An interrupt at the host on a repeated Stop records unknown.
        outcomes.clear()
        self.coordinator.cancel_active = lambda owner, run: (_ for _ in ()).throw(KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            stop()
        self.assertEqual(outcomes, ['unknown'])
        # 12d. An interrupt in the confirmation after this Stop's host stop returned:
        # the stop took effect, so succeeded, and the interrupt reaches the caller.
        await new_run()
        self.coordinator.cancel_active = host_stop
        with patch.object(WorkspaceAdmission, 'confirm_cancellation', side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                stop()
        self.assertEqual((outcomes, pending_administrator_stop()), (['succeeded'], True))
        with closing(queue_for()) as queue:
            queue.retire(self.owner, current['run'])
            self.assertEqual(queue.failure(self.owner, current['run'])['code'], 'stopped-by-administrator')
        # 12e. An interrupt in the queue after a commit that changed nothing: refused,
        # for a run that had ended and for a repeat that never reached the host.
        outcomes.clear()
        self.assertEqual(state(), 'retired')
        with patch.object(WorkspaceAdmission, 'cancel', committed_then_interrupted):
            with self.assertRaises(KeyboardInterrupt):
                stop()
        self.assertEqual(outcomes, ['refused'])
        await new_run()
        stop()
        outcomes.clear()
        self.assertEqual(state(), 'canceling')
        with patch.object(WorkspaceAdmission, 'cancel', committed_then_interrupted):
            with self.assertRaises(KeyboardInterrupt):
                stop()
        self.assertEqual(outcomes, ['refused'])
        # 12e2. An interrupt in the queue after this Stop canceled a queued run: the
        # commit stopped it, so succeeded.
        await new_run(admit=False)
        with patch.object(WorkspaceAdmission, 'cancel', committed_then_interrupted):
            with self.assertRaises(KeyboardInterrupt):
                stop()
        self.assertEqual((outcomes, state()), (['succeeded'], 'canceled'))
        # 12f. A repeat after the Stop that made the cancellation already settled it: the
        # host stop returns, and the turn's end is the administrator's stop, so stopped;
        # the repeat made no cancellation, so unknown.
        await new_run()
        self.coordinator.cancel_active = host_stop
        self.assertEqual(stop(), {'state': 'stopped'})
        self.assertEqual((outcomes, pending_administrator_stop()), (['succeeded'], False))
        outcomes.clear()
        self.assertEqual(stop(), {'state': 'stopped'})
        self.assertEqual((outcomes, stops), (['unknown'], [current['run']] * 2))
        # 12g. A repeat whose confirmation finds a reason that the host recorded before the
        # stop: that reason stays the turn's end, so the repeat answers stopping.
        await new_run()
        with closing(queue_for()) as queue:
            queue.record_failure(self.owner, current['run'], diagnostic('turn-failed'))
        self.coordinator.cancel_active = host_error
        self.assertEqual(stop(), {'state': 'stopping'})
        self.coordinator.cancel_active = host_stop
        outcomes.clear()
        self.assertEqual(stop(), {'state': 'stopping'})
        self.assertEqual(outcomes, ['unknown'])
        with closing(queue_for()) as queue:
            self.assertEqual(queue.failure(self.owner, current['run'])['code'], 'turn-failed')
        # 12h. The Stop that made the cancellation, after the host recorded a reason first:
        # the stop took effect (succeeded), but the turn keeps the host's reason, so the
        # reply is stopping, not the administrator's stopped.
        await new_run()
        with closing(queue_for()) as queue:
            queue.record_failure(self.owner, current['run'], diagnostic('turn-failed'))
        self.coordinator.cancel_active = host_stop
        self.assertEqual(stop(), {'state': 'stopping'})
        self.assertEqual((outcomes, stops), (['succeeded'], [current['run']]))
        with closing(queue_for()) as queue:
            queue.retire(self.owner, current['run'])
            self.assertEqual(queue.failure(self.owner, current['run'])['code'], 'turn-failed')
        # 12i. The same for a queued run whose host recorded a reason before the Stop.
        await new_run(admit=False)
        with closing(queue_for()) as queue:
            queue.record_failure(self.owner, current['run'], diagnostic('session-unavailable'))
        self.assertEqual(stop(), {'state': 'stopping'})
        self.assertEqual((outcomes, state()), (['succeeded'], 'canceled'))
        with closing(queue_for()) as queue:
            self.assertEqual(queue.failure(self.owner, current['run'])['code'], 'session-unavailable')
        # 12. A failing audit outcome after a stop that took effect still answers stopped.
        await new_run()
        self.coordinator.cancel_active = host_stop
        failing = Audit()
        failing.outcome = lambda record, request, outcome: (_ for _ in ()).throw(OSError('audit socket'))
        self.coordinator.audit_sink = failing
        self.assertEqual(stop(), {'state': 'stopped'})
        self.assertEqual(state(), 'canceling')

    def allowed_queue(self):
        """Private test queue with explicit fake authority for cancellation fixtures."""
        return self.admission_queue(self.path, eligible=lambda *args: True,
                                  generation=lambda owner: 1, fenced=lambda proof: True)

    async def cancellation_turn(self, *, admit):
        """Submit a real turn and release the previous channel for the cancellation matrices."""
        submitted = await (await self.post('submit', {
            'conversation': self.conversation, 'request': str(uuid4()), 'text': 'Audit phase proof'})).json()
        run = submitted['run']
        with closing(self.allowed_queue()) as queue:
            for channel in queue.channels(self.owner).values():
                queue.retire(self.owner, channel['slot'])
            if admit:
                self.assertEqual(queue.acquire(self.owner, 'bot')['slot'], run)
        return run

    async def cancellation_audit_run(self, kind, *, admit=True):
        """Build a real admitted/queued turn and trusted login for audit regressions."""
        self.allowed = True
        run = await self.cancellation_turn(admit=admit)
        calls, hook = [], [lambda: None]
        class Audit:
            def reserve(self, record):
                calls.append(('reserve',))
                hook[0]()
                return 'request-1'
            def outcome(self, record, reservation, value):
                calls.append(('outcome', value))
        self.coordinator.audit_sink = Audit()
        self.stops.clear()
        self.coordinator.cancel_active = lambda owner, value: self.stops.append(value)
        if kind == 'activity':
            admin = {**self.owner, 'subject': str(uuid4()), 'workspace': str(uuid4())}
            cookie, _ = self.login(admin)
            original_content = self.coordinator.content
            def content(request):
                if request['action'] == 'activity_stop_target':
                    return {'run': run, 'conversation': self.conversation}
                return original_content(request)
            self.coordinator.content = content
            action = lambda: self.coordinator.activity_stop(cookie, self.owner['subject'], None, 1_800_000_000)
            expire = lambda: self.logins.pop(cookie)
        else:
            action = lambda: self.coordinator.take_control(self.cookie, self.owner, run)
            def expire():
                self.allowed = False
        def state():
            return self.turn_state(run)
        return run, action, calls, hook, expire, state


    async def test_partial_cancellation_callback_set_is_refused_after_identity_before_queue(self):
        # Every partial subset is an internal error; ordinary Cancel supplies no callbacks.
        names = ('attempting', 'committed', 'require')
        for present in product((False, True), repeat=3):
            if all(present) or not any(present):
                continue
            values = {name: (lambda *args: None) for name, supplied in zip(names, present, strict=True) if supplied}
            with self.subTest(callbacks=tuple(values)):
                run = await self.cancellation_turn(admit=True)
                with patch.object(self.coordinator, 'queue', side_effect=AssertionError('queue opened')):
                    with self.assertRaises(ProviderDenied) as bad_login:
                        self.coordinator.cancel('', run, **values)
                    self.assertEqual(str(bad_login.exception), 'Chat authentication required.')
                    with self.assertRaisesRegex(ProviderDenied, 'must be supplied together'):
                        self.coordinator.cancel(self.cookie, run, **values)
                self.assertEqual(self.turn_state(run), 'admitted')
                self.assertEqual(self.stops, [])


    async def test_outcome_write_failures_keep_original_caller_error_precedence(self):
        for kind in ('activity', 'take-control'):
            for failed_action in (False, True):
                with self.subTest(kind=kind, failed_action=failed_action):
                    _, action, calls, hook, expire, state = await self.cancellation_audit_run(kind)
                    if failed_action:
                        hook[0] = expire
                    def fail(record, reservation, outcome, *, _calls=calls):
                        _calls.append(('outcome', outcome))
                        raise OSError('audit write failed')
                    self.coordinator.audit_sink.outcome = fail
                    if kind == 'take-control':
                        with self.assertRaisesRegex(OSError, 'audit write failed'):
                            action()
                    elif failed_action:
                        with self.assertRaisesRegex(ProviderDenied, 'Unknown login'):
                            action()
                    else:
                        self.assertEqual(action(), {'state': 'stopped'})
                    self.assertEqual(calls, [('reserve',), ('outcome', 'failed' if failed_action else 'succeeded')])
                    self.assertEqual(state(), 'admitted' if failed_action else 'canceling')

    async def test_take_control_cancels_only_the_current_bot_and_waits_for_retirement(self):
        submitted = await (await self.post('submit', {
            'conversation': self.conversation, 'request': str(uuid4()),
            'text': 'Use the open browser'})).json()
        with closing(self.allowed_queue()) as queue:
            queue.retire(self.owner, self.desktop['slot'])
            bot = queue.acquire(self.owner, 'bot')
        self.assertEqual(bot['slot'], submitted['run'])
        self.assertEqual(self.coordinator.active_bot(self.cookie, self.owner),
                         {'run': submitted['run'], 'conversation': self.conversation})
        with self.assertRaisesRegex(ProviderDenied, 'owner conflicts'):
            self.coordinator.take_control(self.cookie,
                {**self.owner, 'subject': str(uuid4())}, submitted['run'])
        self.assertEqual(self.coordinator.take_control(self.cookie, self.owner,
                                                       submitted['run']), 'pending')
        self.assertEqual(self.stops, [submitted['run']])
        # The host stopped the run, so the member's cancellation is its end.
        with closing(self.allowed_queue()) as queue:
            self.assertEqual(queue.failure(self.owner, submitted['run'])['code'], 'canceled-by-member')
        with closing(self.allowed_queue()) as queue:
            queue.retire(self.owner, submitted['run'])
        self.assertIsNone(self.coordinator.active_bot(self.cookie, self.owner))
        self.assertEqual(self.coordinator.take_control(self.cookie, self.owner,
                                                       submitted['run']), 'ready')
        successor = await (await self.post('submit', {
            'conversation': self.conversation, 'request': str(uuid4()),
            'text': 'Another question'})).json()
        with closing(self.allowed_queue()) as queue:
            queue.acquire(self.owner, 'bot')
        self.assertEqual(self.coordinator.active_bot(self.cookie, self.owner),
                         {'run': successor['run'], 'conversation': self.conversation})
        self.assertEqual(self.coordinator.take_control(self.cookie, self.owner,
                                                       submitted['run']), 'absent')
        self.assertEqual(self.stops, [submitted['run']])

    async def test_a_send_with_the_desktop_open_does_not_hand_it_over(self):
        """ADR 0110 amendment 2026-10-02: every Send once retired the member's
        desktop, so the workspace rebooted and its browser restarted even for a
        turn that never used the screen (iteration 499). A Send from either
        login now leaves the desktop slot alone; the queue admits the turn
        beside it when ADR 0047 allows."""
        handoff = FakeManualDesktopHandoff('retired')
        edge = web.Application(client_max_size=65536)
        mount_chat(edge, self.coordinator, 'https://chat.test', manual_handoff=handoff)
        client = TestClient(TestServer(edge))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        second_cookie, _ = self.login(self.owner)
        content = self.coordinator.gateway.content
        self.coordinator.gateway.content = lambda request: content(
            {**request, 'cookie': self.cookie} if request['cookie'] == second_cookie else request)
        for cookie, csrf in ((self.cookie, self.csrf), (second_cookie, 'y' * 32)):
            headers = {'Origin': 'https://chat.test', 'Cookie': 'sessionid=' + cookie, 'X-CSRFToken': csrf}
            result = await (await client.post('/chat/api/submit', headers=headers, json={
                'conversation': self.conversation, 'request': str(uuid4()),
                'text': 'What is 2+2?'})).json()
            self.assertNotIn('handoff', result)
            self.assertIsNone(self.coordinator.manual_handoff_claim(cookie, result['run']))
        self.assertEqual(handoff.claims, [])
        with closing(self.coordinator.queue(self.coordinator.identity(self.cookie))) as queue:
            self.assertEqual(queue.channel(self.owner, 'desktop')['slot'], self.desktop['slot'])


    async def test_failure_survives_reopen_changes_stream_and_is_owner_scoped(self):
        from .denials import diagnostic
        result = await (await self.post('submit', {'conversation': self.conversation,
            'request': str(uuid4()), 'text': 'Question'})).json()
        before = self.coordinator.changes(self.cookie, self.conversation)
        source = self.coordinator.identity(self.cookie)
        with closing(self.coordinator.queue(source)) as queue:
            queue.record_failure(self.owner, result['run'], diagnostic('outcome-unconfirmed'))
            foreign = {**self.owner, 'tenant': str(uuid4())}
            self.assertIsNone(queue.failure(foreign, result['run']))
            for target in (result['run'], str(uuid4())):
                with self.assertRaisesRegex(ProviderDenied, 'Turn not found'):
                    queue.record_failure(foreign, target, diagnostic('turn-failed'))
        self.assertNotEqual(before, self.coordinator.changes(self.cookie, self.conversation))
        history = await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertEqual(history[0]['failure']['code'], 'outcome-unconfirmed')
        self.assertIn('before asking again', history[0]['failure']['message'])
        with closing(self.coordinator.queue(source)) as queue:
            self.assertEqual(queue.failure(self.owner, result['run']), diagnostic('outcome-unconfirmed'))
            self.assertEqual(self.turn_state(result['run']), 'queued')
        self.messages[0]['outcome'] = 'completed'
        history = await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertNotIn('failure', history[0])


    def turn_state(self, turn):
        return self.controller_execute('SELECT state FROM controller_execution.turns WHERE store=%s AND id=%s',
                                       (self.controller_store, turn)).fetchone()[0]

    def trace_queue_connections(self):
        """Record each queue records open and every operation it runs."""
        real, opened, statements = self.controller_admission_records, [], []
        def records(*args, **kwargs):
            value = real(*args, **kwargs)
            opened.append(str(self.path))
            operation = value.operation
            def traced(op, values=()):
                statements.append(op)
                return operation(op, values)
            value.operation = traced
            return value
        patcher = patch.object(self, 'controller_admission_records', side_effect=records)
        patcher.start()
        self.addCleanup(patcher.stop)
        return opened, statements

    async def test_idle_stream_ticks_reuse_one_queue_and_one_identity_lookup(self):
        """An idle tick does not reopen the queue or resolve the login twice.
        With a connected wake listener it reads nothing until a notice."""
        opened, statements = self.trace_queue_connections()
        # A history page reads the reused queue too, in 3 statements of one transaction.
        for _ in range(2):
            before, opens = len(statements), opened.count(str(self.path))
            await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertEqual(opened.count(str(self.path)), opens)
        self.assertLessEqual(len(statements) - before, 3, statements[before:])
        # The executor can run the next read on another thread; that read reuses the idle queue too.
        read = []
        other = threading.Thread(target=lambda: read.append(self.coordinator.changes(self.cookie, self.conversation)))
        other.start()
        other.join()
        self.assertEqual((len(read), opened.count(str(self.path))), (1, opens))
        response = await self.post('stream', {'conversation': self.conversation})
        self.assertEqual(await response.content.readline(), b'data: []\n')
        real_changes, real_session = self.coordinator.changes, self.session
        lookups, ticks = [], []
        def session(digest):
            lookups.append(digest)
            return real_session(digest)
        def changes(*args, **kwargs):
            start, looked = len(statements), len(lookups)
            try:
                return real_changes(*args, **kwargs)
            finally:
                ticks.append((len(statements) - start, looked, opened.count(str(self.path))))
        self.session = session
        self.coordinator.changes = changes
        reads = getattr(self, 'history_reads', 0)
        async def idle_ticks(count):
            while len(ticks) < count:
                await asyncio.sleep(.02)
        await asyncio.wait_for(idle_ticks(7), 4)
        self.allowed = False
        await asyncio.wait_for(response.read(), 4)
        self.assertEqual(getattr(self, 'history_reads', 0), reads)
        # No tick after the first opens the queue database again.
        self.assertEqual(len({opens for _, _, opens in ticks}), 1, ticks)
        per_tick = [count for count, _, _ in ticks[1:7]]
        self.assertEqual(len(set(per_tick)), 1, per_tick)
        # A fresh queue per tick ran 20 statements; the reused one runs 4 (2026-10-17).
        self.assertLessEqual(per_tick[0], 4, statements[-per_tick[0]:])
        # One login lookup per tick: the one authenticate made for that tick.
        self.assertEqual(
            [b - a for (_, a, _), (_, b, _) in zip(ticks[1:6], ticks[2:7], strict=True)], [1] * 5)
        import queue
        from types import SimpleNamespace
        from .stream_wake import CHANNEL, CONTROL, company_key, owner_key, topics
        notices, connections = queue.Queue(), []
        class Listening:
            def notifies(self, timeout):
                try:
                    notice = notices.get(timeout=timeout)
                except queue.Empty:
                    return
                if notice is None:
                    raise OSError('Listener lost.')
                yield notice
            def close(self):
                pass
        def listener():
            if connections:
                raise OSError('Database unavailable.')
            connections.append(Listening())
            return connections[-1]
        from .stream_wake import WakeListener
        for patched in (patch.object(WakeListener, 'timeout', .05), patch('workspaces.chat_service.WAKE_SPACING', .05)):
            patched.start()
            self.addCleanup(patched.stop)
        app = web.Application()
        hub = mount_chat(app, self.coordinator, 'https://chat.test', idle_poll_seconds=.1, wake_listener=listener)
        host_follow = hub.follow((owner_key(self.owner),))
        self.addCleanup(hub.leave, host_follow)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        async def until(condition):
            while not condition():
                await asyncio.sleep(.02)
        await asyncio.wait_for(until(lambda: hub.healthy), 4)
        self.assertEqual(len(connections), 1)
        self.assertTrue(host_follow.event.is_set())
        host_follow.take()
        self.allowed = True
        ticks.clear()
        response = await client.post('/chat/api/stream', json={'conversation': self.conversation},
            headers={'Origin': 'https://chat.test', 'Cookie': 'sessionid=' + self.cookie, 'X-CSRFToken': self.csrf})
        # The page learns that notices arrive, so its own polls can wait; the listener
        # has just connected, so a notice may have been lost before it, and every
        # control-plane topic reads, spread like a platform notice (ADR 0225).
        async def lines(stream, count):
            read = [await stream.content.readline() for _ in range(2 * count)]
            self.assertEqual(read[1::2], [b'\n'] * count)
            return [line.decode().rstrip('\n') for line in read[::2]]
        broadcast = [f': account {topic} platform' for topic in sorted(topics())]
        self.assertEqual(await lines(response, 2 + len(broadcast)), [': push', ': changed', *broadcast])
        self.assertEqual(await response.content.readline(), b'data: []\n')
        reads, looked = getattr(self, 'history_reads', 0), len(lookups)
        await asyncio.wait_for(until(lambda: len(lookups) >= looked + 3), 4)
        self.assertEqual(len(ticks), 1, 'Only the first tick reads the signature.')
        notices.put(SimpleNamespace(channel=CHANNEL, payload=owner_key({**self.owner, 'subject': str(uuid4())})))
        notices.put(SimpleNamespace(channel=CHANNEL, payload=owner_key(self.owner)))
        await asyncio.wait_for(until(lambda: len(ticks) == 2), 4)
        self.assertTrue(host_follow.event.is_set())
        self.assertEqual(len(connections), 1, 'Host and page share one listener.')
        host_follow.take()
        looked = len(lookups)
        await asyncio.wait_for(until(lambda: len(lookups) >= looked + 2), 4)
        self.assertEqual(len(ticks), 2, 'Another member\'s notice wakes nothing.')
        # ADR 0225: the publisher's heartbeat and a company notice reach the page.
        notices.put(SimpleNamespace(channel=CHANNEL, payload=CONTROL))
        notices.put(SimpleNamespace(channel=CHANNEL, payload=company_key(self.owner['tenant'], 'rooms')))
        # A stream that opens just after the notices, as after a dropped connection, reports them.
        await asyncio.sleep(.2)
        reopened = await client.post('/chat/api/stream', json={'conversation': self.conversation},
            headers={'Origin': 'https://chat.test', 'Cookie': 'sessionid=' + self.cookie, 'X-CSRFToken': self.csrf})
        self.assertEqual(await lines(reopened, 3 + len(broadcast)), [': push', ': push account', ': changed', *broadcast])
        reopened.close()
        reads = getattr(self, 'history_reads', 0)
        # A lost listener returns the stream to its signature poll.
        notices.put(None)
        await asyncio.wait_for(until(lambda: len(ticks) >= 4), 4)
        self.assertFalse(hub.healthy)
        self.assertTrue(host_follow.event.is_set())
        self.allowed = False
        rest = await asyncio.wait_for(response.read(), 4)
        self.assertEqual(getattr(self, 'history_reads', 0), reads)
        # The member's notice reaches the page once, and then the page's polls resume.
        self.assertEqual(rest.count(b': changed\n\n'), 1, rest)
        self.assertLess(rest.index(b': changed\n\n'), rest.index(b': poll\n\n'))
        self.assertLess(rest.index(b': push account\n\n: account rooms company\n\n'), rest.index(b': poll account\n\n'))

    async def test_statement_version_is_host_resolved_and_invalid_versions_do_not_queue(self):
        observed = []
        self.coordinator.statement_version = lambda owner: observed.append(owner) or 0
        response = await self.post('submit', {
            'conversation': self.conversation,
            'request': str(uuid4()),
            'text': 'Question.',
        })
        self.assertEqual(response.status, 404)
        self.assertEqual(observed, [self.owner])
        self.assertEqual(self.controller_execute('SELECT count(*) FROM controller_execution.turns WHERE store=%s',
                                                 (self.controller_store,)).fetchone()[0], 0)

    async def test_missing_identity_csrf_origin_foreign_objects_and_owner_fields_deny(self):
        # Each refusal logs its reason, the host service and action that refused a
        # login, and a tag that follows one login; never the cookie, its digest or a token.
        from .chat_service import login_tag
        tag = login_tag(self.cookie)
        self.assertRegex(tag, r'^ login=[0-9a-f]{8}$')
        self.assertNotIn(tag[7:], hashlib.sha256(self.cookie.encode()).hexdigest())
        host = ProviderDenied('Host service denied the operation.')
        host.rpc_service, host.rpc_action, host.rpc_phase, host.rpc_error_class = 'node.sock', 'node.resolve', 'response', 'ProviderDenied'
        host.diagnostic, host.retryable = {'code': 'operation-denied', 'stage': 'host'}, False
        for headers, denial, reason in (
                ({'Origin': 'https://foreign.test'}, None, "origin origin='https://foreign.test'"),
                ({'X-CSRFToken': ''}, None, 'csrf-missing' + tag), ({'X-CSRFToken': 'z' * 32}, None, 'csrf-mismatch' + tag),
                ({'Cookie': ''}, None, "login error=ProviderDenied: 'Chat authentication required.' retry=False"),
                ({}, host, "login error=ProviderDenied: 'Host service denied the operation.' service=node.sock "
                           'action=node.resolve phase=response class=ProviderDenied code=operation-denied retry=False' + tag)):
            with (self.subTest(reason=reason), self.assertLogs('workspaces.chat_service', 'WARNING') as logs,
                  patch.object(self, 'session', side_effect=denial) if denial else closing(Mock())):
                self.assertEqual((await self.post('create', {}, **headers)).status, 403)
            self.assertEqual(logs.output, ['WARNING:workspaces.chat_service:Chat refused: path=/chat/api/create '
                                           f'status=403 reason={reason}'])
            self.assertNotIn(self.cookie, logs.output[0])
            self.assertNotIn(self.csrf, logs.output[0])
        self.assertEqual((await self.post('create', {'owner': self.owner})).status, 400)
        for action, body in [('history', {'conversation': str(uuid4())}), ('stream', {'conversation': str(uuid4())}),
                             ('cancel', {'run': str(uuid4())})]:
            self.assertEqual((await self.post(action, body)).status, 404)
        self.assertEqual((await self.post('submit', {'conversation': self.conversation,
            'request': str(uuid4()), 'text': 'x' * 16385})).status, 404)

    async def test_a_freshness_lapse_on_submit_is_a_retryable_503_not_a_404(self):
        # The dispatcher's session under a restriction barrier refused the
        # enqueue; the message was stored and the page showed 'saved, but not
        # queued' until a person clicked (2026-09-18). The lapse is 503 with a
        # Retry-After and the page retries.
        from .firecracker import FreshnessUnavailable
        original = self.coordinator.gateway.dispatch
        lapsed = True

        def dispatch(cookie, conversation, message, bot_version=None):
            if lapsed:
                raise FreshnessUnavailable('Current consumer freshness is unavailable.')
            return original(cookie, conversation, message, bot_version=bot_version)

        self.coordinator.gateway.dispatch = dispatch
        request = str(uuid4())
        response = await self.post('submit', {'conversation': self.conversation, 'request': request, 'text': 'hello'})
        self.assertEqual(response.status, 503)
        self.assertEqual(response.headers['Retry-After'], '1')
        lapsed = False
        response = await self.post('submit', {'conversation': self.conversation, 'request': request, 'text': 'hello'})
        self.assertEqual(response.status, 200)

    async def test_history_reports_only_the_callers_pending_publication_before_object_lookup(self):
        original = self.coordinator.content
        pending = True
        probes = []

        def content(request):
            # An unpublished login reaches no content, so its history fails too.
            probes.append(request['action'])
            if pending:
                raise ProviderDenied('Content publication pending.')
            return original(request)

        self.coordinator.content = content
        missing = str(uuid4())
        for conversation in (self.conversation, missing):
            response = await self.post('history', {'conversation': conversation})
            self.assertEqual(response.status, 503)
            self.assertEqual(response.headers['Retry-After'], '1')
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            self.assertEqual(await response.read(), b'503: Service Unavailable')
        # A value that is not an identifier names no conversation: the same 404
        # as a missing one, without a readiness probe, even while publication is pending.
        probes.clear()
        for action, extra in (('history', {}), ('history_page', {'before': None, 'limit': 50})):
            for conversation in ('abc', '', missing + "' AND '1'='1", '../../etc/passwd', 'a' * 300):
                response = await self.post(action, {'conversation': conversation, **extra})
                self.assertEqual(response.status, 404, (action, conversation))
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertNotIn('changes', probes)
        pending = False
        probes.clear()
        self.assertEqual((await self.post(
            'history', {'conversation': self.conversation})).status, 200)
        # A served page proves publication: no readiness probe.
        self.assertNotIn('changes', probes)
        self.assertEqual((await self.post(
            'history', {'conversation': missing})).status, 404)

    async def test_a_second_published_origin_is_an_exact_match_and_nothing_else_is_admitted(self):
        app = web.Application(client_max_size=65536)
        mount_chat(app, self.coordinator, ('https://chat.test', 'https://public.test'))
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        async def create(origin):
            return (await client.post('/chat/api/create', json={}, headers={
                'Origin': origin, 'Cookie': 'sessionid=' + self.cookie, 'X-CSRFToken': self.csrf})).status
        self.assertEqual(await create('https://chat.test'), 200)
        self.assertEqual(await create('https://public.test'), 200)
        # A proxy can pass a body in two packets; a read of the first part alone was a 400.
        reader, writer = await asyncio.open_connection('127.0.0.1', client.port)
        self.addCleanup(writer.close)
        writer.write(('POST /chat/api/create HTTP/1.1\r\nHost: chat.test\r\nOrigin: https://chat.test\r\n'
                      f'Cookie: sessionid={self.cookie}\r\nX-CSRFToken: {self.csrf}\r\n'
                      'Content-Type: application/json\r\nContent-Length: 2\r\n\r\n{').encode())
        await writer.drain()
        await asyncio.sleep(.05)
        writer.write(b'}')
        await writer.drain()
        self.assertIn(b' 200 ', await reader.readline())
        for origin in ('https://public.test:8443', 'http://public.test', 'https://public.test.evil', ''):
            self.assertEqual(await create(origin), 403)
        for bad in ('http://public.test', 'https://public.test/', (), ('https://a.test', 'ftp://b.test')):
            with self.assertRaisesRegex(ProviderDenied, 'Invalid gateway origin'):
                mount_chat(web.Application(), self.coordinator, bad)

    async def test_second_subject_same_tenant_and_cross_tenant_get_identical_not_found(self):
        submitted = await (await self.post('submit', {
            'conversation': self.conversation, 'request': str(uuid4()),
            'text': 'Private question'})).json()
        sibling = {**self.owner, 'subject': str(uuid4()), 'workspace': str(uuid4())}
        foreign = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        missing_conversation, missing_run = str(uuid4()), str(uuid4())
        for label, owner in (('same-tenant', sibling), ('cross-tenant', foreign)):
            cookie, own_conversation = self.login(owner)

            async def other(action, values, *, _cookie=cookie):
                return await self.client.post('/chat/api/' + action, json=values, headers={
                    'Origin': 'https://chat.test', 'Cookie': 'sessionid=' + _cookie,
                    'X-CSRFToken': 'y' * 32})
            with self.subTest(owner=label):
                # Positive control: the second login works for its own conversation.
                self.assertEqual((await other('history', {'conversation': own_conversation})).status, 200)
                # The authenticated session is the only owner source.  Every
                # owner or generation selector remains outside the closed API,
                # even when it contains the victim's exact value.
                authority_fields = {**self.owner, 'generation': 1, 'session': self.cookie}
                action_bodies = (
                    ('history', {'conversation': self.conversation}),
                    ('stream', {'conversation': self.conversation}),
                    ('submit', {'conversation': self.conversation, 'request': str(uuid4()), 'text': 'hijack'}),
                    ('cancel', {'run': submitted['run']}),
                    ('schedules', {'conversation': self.conversation}),
                    ('schedule_cancel', {'conversation': self.conversation, 'schedule': str(uuid4())}),
                )
                for field, value in authority_fields.items():
                    for action, body in action_bodies:
                        with self.subTest(injected=field, action=action):
                            self.assertEqual((await other(action, {**body, field: value})).status, 400)
                mixed = await self.client.post('/chat/api/history', json={'conversation': self.conversation}, headers={
                    'Origin': 'https://chat.test', 'Cookie': 'sessionid=' + cookie,
                    'X-CSRFToken': self.csrf})
                unknown = await self.client.post('/chat/api/history', json={'conversation': self.conversation}, headers={
                    'Origin': 'https://chat.test', 'Cookie': 'sessionid=' + uuid4().hex,
                    'X-CSRFToken': 'y' * 32})
                self.assertEqual((mixed.status, unknown.status), (403, 403))
                for action, real, missing in (
                        ('history', {'conversation': self.conversation}, {'conversation': missing_conversation}),
                        ('stream', {'conversation': self.conversation}, {'conversation': missing_conversation}),
                        ('submit', {'conversation': self.conversation, 'request': str(uuid4()), 'text': 'hijack'},
                         {'conversation': missing_conversation, 'request': str(uuid4()), 'text': 'hijack'}),
                        ('cancel', {'run': submitted['run']}, {'run': missing_run}),
                        ('schedules', {'conversation': self.conversation}, {'conversation': missing_conversation}),
                        ('schedule_cancel', {'conversation': self.conversation, 'schedule': str(uuid4())},
                         {'conversation': missing_conversation, 'schedule': str(uuid4())})):
                    with self.subTest(action=action):
                        # Timing (M1 exit audit row 2): a real foreign object and a
                        # missing one cost the same to be refused. One
                        # untimed round first, so that neither path pays a first-call
                        # cost inside the measurement. Then each round times both
                        # paths once, in a new seeded order, so that a load burst on a
                        # shared CI runner falls on both paths of one round alike. The
                        # statistic is the median, over rounds, of the difference
                        # between the two paths in the same round. A real lookup
                        # difference is in every round, so it moves this median; a
                        # load burst in some rounds does not.
                        import random, statistics, time

                        async def attempt(kind, *, _action=action, _real=real, _missing=missing):
                            values = _real if kind == 'real' else _missing
                            started = time.perf_counter()
                            response = await other(_action, {**values, **({'request': str(uuid4())} if 'request' in values else {})})
                            body = await response.read()
                            return time.perf_counter() - started, response, body
                        for kind in ('real', 'missing'):
                            await attempt(kind)
                        order, differences = random.Random(192), []
                        for _ in range(40):
                            kinds = ['real', 'missing']
                            order.shuffle(kinds)
                            timings = {}
                            for kind in kinds:
                                timings[kind], response, body = await attempt(kind)
                                if kind == 'real':
                                    real_response, real_body = response, body
                                else:
                                    missing_response, missing_body = response, body
                            differences.append(timings['real'] - timings['missing'])
                        self.assertEqual(real_response.status, 404)
                        self.assertEqual((real_response.status, real_body), (missing_response.status, missing_body))
                        self.assertEqual(real_response.headers.get('Content-Type'),
                                         missing_response.headers.get('Content-Type'))
                        median = statistics.median(differences)
                        self.assertLess(abs(median), 0.005, {'median_real_minus_missing': median})
        self.assertEqual(self.stops, [])
        self.assertEqual([turn['outcome'] for turn in self.messages], ['incomplete'])
        self.assertEqual(self.turn_state(submitted['run']), 'queued')
        history = await (await self.post('history', {'conversation': self.conversation})).json()
        self.assertEqual([turn['text'] for turn in history], ['Private question'])

    async def retired_turn(self, *, outcome='incomplete'):
        submitted = await (await self.post('submit', {
            'conversation': self.conversation, 'request': str(uuid4()),
            'text': 'Synthetic interrupted turn'})).json()
        with closing(self.admission_queue(self.path, eligible=lambda *args: True,
                generation=lambda owner: 1, fenced=lambda proof: True)) as queue:
            queue.retire(self.owner, self.desktop['slot'])
            claim = queue.acquire(self.owner, 'bot')
            self.assertEqual(claim['slot'], submitted['run'])
            queue.retire(self.owner, claim['slot'])
        self.messages[0].update(chunks=['Retained partial answer'], outcome=outcome)
        return submitted

    async def test_explicit_cancel_closes_retired_incomplete_history_without_replaying_turn(self):
        submitted = await self.retired_turn()
        self.coordinator.content = Mock(side_effect=self.content)
        for _ in range(2):
            response = await self.post('cancel', {'run': submitted['run']})
            self.assertEqual(response.status, 200)
            self.assertEqual(await response.json(), {'state': 'retired'})
        self.assertEqual(self.messages[0]['outcome'], 'canceled')
        self.assertEqual(self.messages[0]['chunks'], ['Retained partial answer'])
        self.assertEqual([call.args[0]['action'] for call in self.coordinator.content.call_args_list],
                         ['history', 'cancel', 'history'])
        with closing(self.admission_queue(self.path, eligible=lambda *args: True,
                generation=lambda owner: 1, fenced=lambda proof: True)) as queue:
            self.assertIsNone(queue.workspace(self.owner)['slot'])
            self.assertEqual(self.turn_state(submitted['run']), 'retired')
        self.assertEqual(self.stops, [])


    async def test_retired_turn_cancel_requires_current_login_and_same_owner(self):
        submitted = await self.retired_turn()
        self.coordinator.content = Mock(side_effect=self.content)
        original_owner = self.owner
        self.owner = {**self.owner, 'subject': str(uuid4())}
        self.assertEqual((await self.post('cancel', {'run': submitted['run']})).status, 404)
        self.owner = original_owner
        self.allowed = False
        self.assertEqual((await self.post('cancel', {'run': submitted['run']})).status, 403)
        self.coordinator.content.assert_not_called()
        self.assertEqual(self.messages[0]['outcome'], 'incomplete')

    async def test_stream_rechecks_revocation_and_never_replays_after_access_ends(self):
        response = await self.post('stream', {'conversation': self.conversation})
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(await response.content.readline(), b'data: []\n')
        self.allowed = False
        # An idle stream polls every three seconds (exit audit row 20).
        self.assertEqual(await asyncio.wait_for(response.read(), 4), b'\n')
        self.assertEqual((await self.post('history', {'conversation': self.conversation})).status, 403)

    async def test_activity_stream_sends_states_and_ends_when_the_standing_or_access_ends(self):
        """ADR 0178: one stream per open activity page; each tick rechecks the login."""
        from unittest.mock import Mock
        feed = {'schema': 1, 'at': 1.0, 'bots': [{'owner': 'a', 'bot': None, 'state': 'running', 'runs': []}]}
        self.coordinator.activity_state = Mock(side_effect=[feed, {**feed, 'at': 2.0}, ProviderDenied('Activity view read denied.')])
        response = await self.post('activity_stream', {})
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        first = await response.content.readline()
        self.assertTrue(first.startswith(b'data: {'))
        self.assertIn(b'"at":1.0', first)
        await response.content.readline()
        # A running bot is re-read every half second; a lost standing ends the stream.
        self.assertIn(b'"at":2.0', await asyncio.wait_for(response.content.readline(), 2))
        await asyncio.wait_for(response.read(), 4)
        self.assertEqual(self.coordinator.activity_state.call_count, 3)
        self.coordinator.activity_state = Mock(return_value={**feed, 'bots': []})
        response = await self.post('activity_stream', {})
        await response.content.readline()
        self.allowed = False
        await asyncio.wait_for(response.read(), 5)
        self.assertEqual((await self.post('activity_stream', {})).status, 403)


    async def test_paged_stream_reads_only_the_newest_turns_while_a_turn_is_in_flight(self):
        """Changed in-flight turns use tail pages at active poll boundaries."""
        polls = StreamPolls()
        with patch('workspaces.chat_service.asyncio', polls):
            await self.post('submit', {'conversation': self.conversation, 'request': str(uuid4()), 'text': 'first'})
            response = await self.post('stream_page', {'conversation': self.conversation, 'limit': 50})
            self.assertTrue((await response.content.readline()).startswith(b'data: '))
            await polls.ready()
            self.page_limits = []
            for _ in range(7):
                await self.post('submit', {'conversation': self.conversation, 'request': str(uuid4()), 'text': 'more'})
                self.assertEqual(polls.interval, .25)
                await polls.advance()
            # Seven changed polls use seven tail reads, below the real eight-token budget.
            self.assertEqual(self.page_limits, [2] * 7)
            frames = []
            while len(frames) < 3:
                line = await asyncio.wait_for(response.content.readline(), 4)
                if line.startswith(b'data: '):
                    frames.append(json.loads(line[6:]))
            self.assertTrue(any(len(frame['turns']) == 2 for frame in frames))
            response.close()
            polls.release()
            # ADR 0316 amendment of 2026-12-28: a turn can wait a day for its member's answer. Its page polls as an idle one.
            turn = {'message': str(uuid4()), 'state': 'queued', 'outcome': 'incomplete', 'waiting': 'answer'}
            gateway = self.coordinator.gateway
            for waiting, interval in (('answer', .1), ('turn', .25)):
                with self.subTest(waiting=waiting), patch.object(
                        gateway, 'history_page', return_value={'turns': [{**turn, 'waiting': waiting}], 'next_before': None}):
                    response = await self.post('stream_page', {'conversation': self.conversation, 'limit': 50})
                    await response.content.readline()
                    await polls.ready()
                    self.assertEqual(polls.interval, interval)
                    response.close()
                    polls.release()
            self.allowed = False

    async def test_tail_reads_stop_when_the_edge_budget_is_spent(self):
        polls = StreamPolls()
        with patch('workspaces.chat_service.asyncio', polls), patch('workspaces.chat_service.TAIL_READS_PER_SECOND', 0):
            await self.post('submit', {'conversation': self.conversation, 'request': str(uuid4()), 'text': 'first'})
            response = await self.post('stream_page', {'conversation': self.conversation, 'limit': 50})
            await response.content.readline()
            await polls.ready()
            self.page_limits = []
            for _ in range(4):
                await self.post('submit', {'conversation': self.conversation, 'request': str(uuid4()), 'text': 'more'})
                self.assertEqual(polls.interval, .25)
                await polls.advance()
            self.assertNotIn(2, self.page_limits)
            self.assertGreaterEqual(self.page_limits.count(50), 1)
            self.allowed = False
            polls.release()
            await asyncio.wait_for(response.read(), 4)


    async def test_a_routine_edit_reaches_content_in_its_closed_shape(self):
        """The page previews and saves an edit; any other shape is refused before content."""
        spec = {'prompt': 'Check the inbox', 'every': 3600}
        body = {'conversation': self.conversation, 'schedule': SCHEDULE, 'spec': spec, 'timezone': 'UTC'}
        response = await self.post('schedule_preview', body)
        self.assertEqual((response.status, (await response.json())['routine']['prompt']), (200, 'Check the inbox'))
        response = await self.post('schedule_edit', {**body, 'revision': 2})
        self.assertEqual(response.status, 200)
        self.assertEqual(self.schedule_edits[-1], {'action': 'schedule_edit', **body, 'revision': 2})
        for action, bad in (('schedule_edit', body),
                            ('schedule_edit', {**body, 'revision': '2'}),
                            ('schedule_edit', {**body, 'revision': 2, 'spec': {**spec, 'preload_tools': []}}),
                            ('schedule_edit', {**body, 'revision': 2, 'spec': ['prompt']}),
                            ('schedule_preview', {**body, 'timezone': 5}),
                            ('schedule_preview', {**body, 'schedule': 'not-a-uuid'})):
            with self.subTest(action=action, body=bad):
                self.assertIn((await self.post(action, bad)).status, (400, 404))
        self.assertEqual(len(self.schedule_edits), 2)
        self.allowed = False
        self.assertEqual((await self.post('schedule_edit', {**body, 'revision': 2})).status, 403)


    async def test_attached_skills_remind_select_and_detach(self):
        """ADR 0091: a skill already attached to a conversation stays listed,
        selectable for the bot, remindable and removable."""
        self.attached = [{'name': 'pdf', 'description': 'PDFs.', 'identifier': 'anthropics/skills/skills/pdf',
                          'source': 'github', 'trust_level': 'trusted', 'scan_verdict': 'safe', 'omitted': []}]
        response = await self.post('skills', {'conversation': self.conversation})
        self.assertEqual((response.status, [item['name'] for item in await response.json()]), (200, ['pdf']))
        response = await self.post('bot_skill_select', {'bot': BOT, 'conversation': self.conversation, 'name': 'pdf'})
        self.assertEqual((response.status, (await response.json())['name']), (200, 'pdf'))
        response = await self.post('bot_skills', {'bot': BOT})
        self.assertEqual((response.status, [item['name'] for item in await response.json()]), (200, ['pdf']))
        self.assertEqual((await self.post('bot_skill_remove', {'bot': BOT, 'name': 'pdf'})).status, 200)
        # The reminder is an ordinary turn of the owner's with host-composed text.
        response = await self.post('skill_remind', {'conversation': self.conversation, 'request': str(uuid4()), 'name': 'pdf'})
        self.assertEqual(response.status, 200)
        self.assertIn('Reminder: the skill "pdf" is attached', self.messages[-1]['text'])
        self.assertIn('attached_skills.view', self.messages[-1]['text'])
        self.assertIn('tool_search', self.messages[-1]['text'])
        self.assertEqual((await self.post('skill_remind', {'conversation': self.conversation, 'request': str(uuid4()), 'name': 'absent'})).status, 404)
        # Retired company skills are not offered or available for reminders.
        response = await self.post('company_skills', {})
        self.assertEqual((response.status, await response.json()), (200, []))
        self.assertEqual((await self.post('skill_remind', {'conversation': self.conversation,
                       'request': str(uuid4()), 'name': 'notes'})).status, 404)
        response = await self.post('skill_detach', {'conversation': self.conversation, 'name': 'pdf'})
        self.assertEqual((response.status, await response.json()), (200, True))
        self.assertEqual(self.attached, [])
        for action, body in (('skill_detach', {'conversation': self.conversation, 'name': 'pdf', 'extra': 1}),):
            self.assertEqual((await self.post(action, body)).status, 400)
        # ADR 0243 section 5: host note routes round-trip and return 422 on tagged refusals.
        from datetime import datetime, timezone
        today = datetime.now(timezone.utc).date().isoformat()
        response = await self.post('note_read', {'scope': 'bot', 'bot': BOT})
        self.assertEqual((response.status, (await response.json())['version']), (200, 'absent'))
        response = await self.post('note_append', {'scope': 'bot', 'bot': BOT, 'text': 'Prefers metric.', 'date': today})
        self.assertEqual(response.status, 200)
        saved_ver = (await response.json())['version']
        response = await self.post('note_read', {'scope': 'bot', 'bot': BOT})
        self.assertEqual((response.status, (await response.json())['text']), (200, f'- {today}: Prefers metric.\n'))
        response = await self.post('note_append', {'scope': 'bot', 'bot': BOT, 'text': 'password is hunter2!', 'date': today})
        self.assertEqual((response.status, (await response.json())['error']), (422, 'invalid-note'))
        response = await self.post('note_save', {'scope': 'bot', 'bot': BOT, 'text': 'x', 'version': 'absent'})
        self.assertEqual((response.status, (await response.json())['error']), (422, 'changed'))
        response = await self.post('note_save', {'scope': 'bot', 'bot': BOT, 'text': 'x' * 16385, 'version': saved_ver})
        self.assertEqual((response.status, (await response.json())['error']), (422, 'too-large'))
        self.assertEqual((await self.post('note_read', {'scope': 'bot'})).status, 400)
        self.allowed = False
        self.assertEqual((await self.post('skills', {'conversation': self.conversation})).status, 403)
        self.assertEqual((await self.post('note_read', {'scope': 'bot', 'bot': BOT})).status, 403)

    async def test_personal_skill_selection_is_private_chat_and_audited_without_text(self):
        """ADR 0202: selection and removal need private_chat, not bot_authoring, and each
        change reserves its record before it reaches the content service."""
        log = []
        class Audit:
            def reserve(self, record):
                log.append(('reserve', record))
                return 'request-1'
            def outcome(self, record, request, outcome):
                log.append(('outcome', record, outcome))
        self.coordinator.audit_sink = Audit()
        response = await self.post('bot_personal_select', {'bot': BOT, 'name': 'weekly-report', 'description': 'Steps.'})
        self.assertEqual((response.status, (await response.json())['name']), (200, 'weekly-report'))
        response = await self.post('bot_personal_skills', {'bot': BOT})
        self.assertEqual([item['name'] for item in await response.json()], ['weekly-report'])
        self.assertEqual((await self.post('bot_personal_remove', {'bot': BOT, 'name': 'weekly-report'})).status, 200)
        response = await self.post('personal_skill_forget', {'name': 'weekly-report'})
        self.assertEqual((response.status, await response.json()), (200, {'removed': 0}))
        records = [member_record(self.owner, action, values) for action, values in (
            ('bot_personal_select', {'bot': BOT, 'name': 'weekly-report', 'description': 'Steps.'}),
            ('bot_personal_remove', {'bot': BOT, 'name': 'weekly-report'}),
            ('personal_skill_forget', {'name': 'weekly-report'}))]
        self.assertEqual(log, [entry for record in records for entry in (
            ('reserve', record), ('outcome', record, 'succeeded'))])
        for action, body in (('bot_personal_select', {'bot': BOT, 'name': 'x'}),
                             ('bot_personal_select', {'bot': BOT, 'name': 'x', 'description': '', 'text': 'x'}),
                             ('personal_skill_forget', {'name': 'x', 'bot': BOT})):
            self.assertEqual((await self.post(action, body)).status, 400)
        self.assertEqual((await self.post('bot_personal_select', {'bot': BOT, 'name': 7, 'description': ''})).status, 404)
        self.assertEqual(ADMISSION_CAPABILITIES['bot_personal_select'], 'private_chat')
        # The route calls the gateway method named by the action; only streams and warmup are its own.
        from .bot_gateway import BotGateway
        self.assertEqual({action for action in ADMISSION_CAPABILITIES if not hasattr(BotGateway, action)},
                         {'activity_stream', 'room_stream', 'stream', 'stream_page', 'warmup', 'window_stream'})
        self.allowed = False
        self.assertEqual((await self.post('bot_personal_skills', {'bot': BOT})).status, 403)

    async def test_personal_skill_conversation_attach_is_private_chat_and_audited_without_text(self):
        """ADR 0202 note 2026-10-21: a skill command attaches a personal skill to this
        conversation. Each attach and detach reserves its record first; a refusal by a
        bound is recorded as refused; the body names no tenant, owner, or bot."""
        log = []
        class Audit:
            def reserve(self, record):
                log.append(('reserve', record))
                return 'request-1'
            def outcome(self, record, request, outcome):
                log.append(('outcome', record, outcome))
        self.coordinator.audit_sink = Audit()
        body = {'conversation': self.conversation, 'name': 'weekly-report', 'description': 'Steps.'}
        response = await self.post('skill_personal_attach', body)
        self.assertEqual((response.status, (await response.json())['source']), (200, 'personal'))
        response = await self.post('skill_personal_attach', body)
        self.assertEqual(await response.json(), {'refused': 'That skill is already attached to this conversation.'})
        # The personal skill is named by the conversation's skills read, and a reminder names skill_view.
        response = await self.post('skills', {'conversation': self.conversation})
        self.assertEqual([item['name'] for item in await response.json()], ['weekly-report'])
        response = await self.post('skill_remind', {'conversation': self.conversation, 'request': str(uuid4()),
                                                    'name': 'weekly-report'})
        self.assertEqual(response.status, 200)
        self.assertIn('read it with skill_view', self.messages[-1]['text'])
        self.assertNotIn('attached_skills.view', self.messages[-1]['text'])
        response = await self.post('skill_personal_detach', {'conversation': self.conversation, 'name': 'weekly-report'})
        self.assertEqual((response.status, await response.json()), (200, True))
        attach = member_record(self.owner, 'skill_personal_attach', body)
        detach = member_record(self.owner, 'skill_personal_detach', {'conversation': self.conversation,
                                                                    'name': 'weekly-report'})
        self.assertEqual(log, [('reserve', attach), ('outcome', attach, 'succeeded'),
                               ('reserve', attach), ('outcome', attach, 'refused'),
                               ('reserve', detach), ('outcome', detach, 'succeeded')])
        log.clear()
        # A foreign conversation is not found and is recorded as failed; a malformed one has no record.
        foreign = {**body, 'conversation': str(uuid4())}
        response = await self.post('skill_personal_attach', foreign)
        self.assertEqual(response.status, 404)
        attach = member_record(self.owner, 'skill_personal_attach', foreign)
        self.assertEqual(log, [('reserve', attach), ('outcome', attach, 'failed')])
        log.clear()
        self.assertEqual((await self.post('skill_personal_attach', {**body, 'conversation': 'nope'})).status, 404)
        self.assertEqual(log, [])
        for extra in ({'tenant': str(uuid4())}, {'bot': BOT}, {'subject': str(uuid4())}):
            self.assertEqual((await self.post('skill_personal_attach', {**body, **extra})).status, 400)
        self.assertEqual((await self.post('skill_personal_attach', {**body, 'name': 7})).status, 404)
        self.assertEqual(ADMISSION_CAPABILITIES['skill_personal_attach'], 'private_chat')
        self.assertEqual(ADMISSION_CAPABILITIES['skill_personal_detach'], 'private_chat')
        self.allowed = False
        self.assertEqual((await self.post('skill_personal_attach', body)).status, 403)

    async def test_public_install_request_uses_existing_turn_dedup_and_closed_schema(self):
        body = {'conversation': self.conversation, 'request': str(uuid4()),
                'identifier': 'skills-sh/anthropics/skills/docx'}
        first = await self.post('skill_install_request', body)
        self.assertEqual(first.status, 200)
        result = await first.json()
        self.assertEqual(set(result), {'run', 'generation', 'message'})
        text = self.messages[-1]['text']
        self.assertIn('"skills-sh/anthropics/skills/docx".', text)
        self.assertIn('skill_install', text)
        self.assertIn('does not prove', text)
        count = len(self.messages)
        repeated = await self.post('skill_install_request', body)
        self.assertEqual(repeated.status, 200)
        self.assertEqual((await repeated.json())['message'], result['message'])
        self.assertEqual(len(self.messages), count)
        changed = await self.post('skill_install_request', {**body, 'identifier': 'official/other'})
        self.assertEqual(changed.status, 404)
        self.assertEqual(len(self.messages), count)
        for extra in ({'owner': {}}, {'text': 'install something else'}, {'bot': BOT}):
            self.assertEqual((await self.post('skill_install_request', {**body, **extra})).status, 400)
        for value in ('https://example.com/a', 'bare', 'a/../b', 'a/b\n', 7):
            self.assertEqual((await self.post('skill_install_request', {**body, 'identifier': value})).status, 404)
        self.assertEqual(len(self.messages), count)
        self.assertEqual(ADMISSION_CAPABILITIES['skill_install_request'], 'private_chat')
        self.allowed = False
        self.assertEqual((await self.post('skill_install_request', body)).status, 403)

    async def test_learn_submits_a_host_composed_turn_that_can_only_draft(self):
        """ADR 0202 /learn: an ordinary turn of the owner's; the text names the draft tool and no save."""
        response = await self.post('learn', {'conversation': self.conversation, 'request': str(uuid4()),
                                             'topic': 'weekly "report"'})
        self.assertEqual(response.status, 200)
        text = self.messages[-1]['text']
        self.assertTrue(text.startswith('/learn: draft one personal skill from this conversation'))
        self.assertIn("weekly 'report'", text)
        self.assertIn('personal_skills.draft', text)
        self.assertIn('Do not write any skill file yourself.', text)
        response = await self.post('learn', {'conversation': self.conversation, 'request': str(uuid4()), 'topic': ''})
        self.assertEqual(response.status, 200)
        self.assertNotIn('about this topic', self.messages[-1]['text'])
        sent = len(self.messages)
        for topic in ('x' * 201, 'line\nbreak', 7):
            with self.subTest(topic=topic):
                response = await self.post('learn', {'conversation': self.conversation, 'request': str(uuid4()),
                                                     'topic': topic})
                self.assertEqual(response.status, 404)
        self.assertEqual(len(self.messages), sent)
        self.assertEqual((await self.post('learn', {'conversation': self.conversation, 'topic': ''})).status, 400)
        self.allowed = False
        self.assertEqual((await self.post('learn', {'conversation': self.conversation, 'request': str(uuid4()),
                                                    'topic': ''})).status, 403)

    async def test_bot_share_and_unshare_reach_content_under_the_login(self):
        """ADR 0010 row 3: sharing names a bot and a subject, nothing else, and is the login's own act.
        ADR 0295: each share and its end reserves its record before it reaches the content service."""
        log, refuse = [], []
        class Audit:
            def reserve(inner, record):
                if refuse:
                    raise ProviderDenied('Audit reservation unavailable.')
                log.append(('reserve', record))
                return 'request-1'
            def outcome(inner, record, request, outcome):
                log.append(('outcome', record, outcome))
        self.coordinator.audit_sink = Audit()
        subject = str(uuid4())
        response = await self.post('bot_share', {'bot': BOT, 'subject': subject})
        self.assertEqual((response.status, await response.json()), (200, True))
        response = await self.post('bot_unshare', {'bot': BOT, 'subject': subject})
        self.assertEqual((response.status, await response.json()), (200, True))
        self.assertEqual(self.shares, [('bot_share', BOT, subject), ('bot_unshare', BOT, subject)])
        share, unshare = (member_record(self.owner, action, {'bot': BOT, 'subject': subject})
                          for action in ('bot_share', 'bot_unshare'))
        self.assertEqual(log, [('reserve', share), ('outcome', share, 'succeeded'),
                               ('reserve', unshare), ('outcome', unshare, 'succeeded')])
        # A refused reservation shares nothing.
        refuse.append(True)
        self.assertEqual((await self.post('bot_share', {'bot': BOT, 'subject': subject})).status, 404)
        self.assertEqual(len(self.shares), 2)
        refuse.clear()
        for body in ({'bot': BOT}, {'bot': BOT, 'subject': subject, 'extra': 1}):
            self.assertEqual((await self.post('bot_share', body)).status, 400)
        self.assertEqual((await self.post('bot_share', {'bot': BOT, 'subject': 'not-a-uuid'})).status, 404)
        self.allowed = False
        self.assertEqual((await self.post('bot_share', {'bot': BOT, 'subject': subject})).status, 403)

    async def test_stream_falls_back_to_history_when_the_signature_is_denied(self):
        """A host that cannot answer 'changes' costs a history read per poll, as
        before the signature existed; it must not end the stream, which the page
        would reopen with a fresh history read every reconnect."""
        self.changes_denied = True
        response = await self.post('stream', {'conversation': self.conversation})
        self.assertEqual(await response.content.readline(), b'data: []\n')
        reads = getattr(self, 'history_reads', 0)
        await self.wait_for_history_reads(reads + 2)
        self.assertGreaterEqual(getattr(self, 'history_reads', 0), reads + 2)
        self.assertFalse(response.content.at_eof())
        self.allowed = False
        await asyncio.wait_for(response.read(), 4)

    async def test_unmounted_chat_routes_never_forward_bodies_to_django(self):
        from types import SimpleNamespace
        from scripts.desktop_edge import mount_shell, speech_sender
        received, headers = [], []
        csrf_failures = False
        require_csrf = None

        async def backend(request):
            if request.path == '/csrf-token':
                headers.append((request.path, dict(request.headers)))
                return web.json_response({'token': 'fresh-csrf'})
            received.append(await request.read())
            headers.append((request.path, dict(request.headers)))
            if request.path == '/api/speech/speak':
                if require_csrf is not None and request.headers.get('X-CSRFToken') != require_csrf:
                    resp_headers = {'X-CSRF-Failure': '1'} if csrf_failures else {}
                    return web.Response(status=403, text='CSRF failed', headers=resp_headers)
                return web.Response(body=b'ID3 audio', content_type='audio/mpeg')
            return web.Response(text='shell')
        upstream = web.Application()
        upstream.router.add_route('*', '/{path:.*}', backend)
        server = TestServer(upstream)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        edge = web.Application()
        mount_shell(edge, str(server.make_url('/')), self.directory.name)
        client = TestClient(TestServer(edge))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        # ADR 0305 slice 2 + streaming dictation: a browser never reaches edge-only speech routes.
        for route in ('/chat/api', '/chat/api/submit', '/chat/api/stream', '/chat/api/unknown', '/chat/hooks/x', '/api/speech/speak',
                      '/api/speech/stream-session', '/api/speech/stream-finish'):
            response = await client.post(route, json={'text': 'synthetic-private-sentinel'},
                                         headers={'X-Dezk-Speech-Edge': '1'})
            self.assertEqual(response.status, 404)
        self.assertEqual(received, [])
        self.assertEqual((await client.get('/')).status, 200)
        self.assertNotIn('X-Dezk-Speech-Edge', headers[-1][1])
        # Only the chat edge's sender reaches it, with the member's session, token and origin and its own header.
        member = SimpleNamespace(headers={'Cookie': 'sessionid=s', 'X-CSRFToken': 't', 'Origin': 'https://chat.test',
                                          'X-Other': 'dropped'}, host='chat.test', remote='127.0.0.1')
        part = {'conversation': 'c', 'message': 'm', 'part': 0, 'text': 'Hello.'}
        sender = speech_sender(str(server.make_url('/')), trusted_client_header='')
        answer = await sender(member, part)
        self.assertEqual(answer, (200, 'audio/mpeg', b'ID3 audio'))
        self.assertEqual(json.loads(received[-1]), part)
        self.assertEqual({key: headers[-1][1].get(key) for key in ('Cookie', 'X-CSRFToken', 'Origin',
                                                                    'X-Dezk-Speech-Edge', 'X-Other')},
                         {'Cookie': 'sessionid=s', 'X-CSRFToken': 't', 'Origin': 'https://chat.test',
                          'X-Dezk-Speech-Edge': '1', 'X-Other': None})
        # X-Page-CSRFToken overrides the edge CSRF token when forwarding to Django, without forwarding itself.
        headers.clear()
        page_member = SimpleNamespace(
            headers={'Cookie': 'sessionid=s', 'X-CSRFToken': 't', 'X-Page-CSRFToken': 'page-csrf',
                     'Origin': 'https://chat.test', 'X-Other': 'dropped'},
            host='chat.test', remote='127.0.0.1',
        )
        self.assertEqual(await sender(page_member, part), (200, 'audio/mpeg', b'ID3 audio'))
        self.assertEqual([path for path, _ in headers], ['/api/speech/speak'])
        self.assertEqual(headers[0][1].get('X-CSRFToken'), 'page-csrf')
        self.assertNotIn('X-Page-CSRFToken', headers[0][1])
        self.assertNotIn('X-Other', headers[0][1])
        # A 403 with X-CSRF-Failure never fetches /csrf-token and passes X-CSRF-Failure back to the edge.
        headers.clear()
        require_csrf = 'fresh-csrf'
        csrf_failures = True
        self.assertEqual(await sender(member, part), (403, 'text/plain', b'CSRF failed', {'X-CSRF-Failure': '1'}))
        self.assertEqual([path for path, _ in headers], ['/api/speech/speak'])
        # A 403 without X-CSRF-Failure never calls /csrf-token and returns directly as a 3-tuple.
        headers.clear()
        csrf_failures = False
        self.assertEqual(await sender(member, part), (403, 'text/plain', b'CSRF failed'))
        self.assertEqual([path for path, _ in headers], ['/api/speech/speak'])

    async def test_shell_edge_preserves_only_closed_recovery_referrer_policies(self):
        from scripts.desktop_edge import mount_shell
        async def backend(request):
            return web.Response(text='recovery', headers={
                'Referrer-Policy': request.query['policy'], 'X-Unapproved-Header': 'not-forwarded'})
        upstream = web.Application()
        upstream.router.add_route('*', '/{path:.*}', backend)
        server = TestServer(upstream)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        edge = web.Application()
        mount_shell(edge, str(server.make_url('/')), self.directory.name)
        client = TestClient(TestServer(edge))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        for policy in ('same-origin', 'no-referrer', 'unsafe-url', 'origin'):
            response = await client.get('/accounts/password/recovery/', params={'policy': policy})
            self.assertEqual(response.status, 200)
            if policy in ('same-origin', 'no-referrer'):
                self.assertEqual(response.headers.get('Referrer-Policy'), policy)
            else:
                self.assertNotIn('Referrer-Policy', response.headers)
            self.assertNotIn('X-Unapproved-Header', response.headers)

    async def test_the_shell_edge_admits_uploads_only_on_their_routes_and_within_bound(self):
        """A 64 KiB cap on every body refused each real company logo with a 413
        the Security page read as a lost sign-in (2026-09-28)."""
        from scripts.desktop_edge import BODY_LIMIT, PUBLISHED_FILE_RESPONSE_LIMIT, UPLOAD_LIMITS, mount_shell
        received = []
        async def backend(request):
            if request.path.startswith(('/big/', '/p/', '/pages/company/')):
                # A shared file streams with its size as an attachment; an answer without it is refused.
                return web.Response(body=b'x' * (3 * 1024 * 1024), headers={} if 'NoDisposition' in request.path
                                    or request.path.startswith('/big/') else {'Content-Disposition': 'attachment'})
            if request.method == 'POST' and await request.read() == b'slow':
                # An answer that comes after the ordinary proxy timeout, as a transcription can.
                await asyncio.sleep(1.2)
                return web.Response(text='late')
            received.append((request.path, len(await request.read())))
            names.append(request.headers.get('X-File-Name'))
            clips.append((request.headers.get('X-Clip-Seconds'), request.headers.get('X-Clip-Language')))
            return web.Response(text='ok')
        names, clips = [], []
        upstream = web.Application(client_max_size=5 * 1024 * 1024)
        upstream.router.add_route('*', '/{path:.*}', backend)
        server = TestServer(upstream)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        edge = web.Application(client_max_size=65536)
        mount_shell(edge, str(server.make_url('/')), self.directory.name)
        client = TestClient(TestServer(edge))
        # The ordinary proxy timeout, shortened so that the test waits a second, not ten.
        with patch('scripts.desktop_edge.PROXY_TIMEOUT', 1), patch('scripts.desktop_edge.SPEECH_TIMEOUT', 4):
            await client.start_server()
        self.addAsyncCleanup(client.close)
        logo = b'x' * (256 * 1024)
        for route in ('/company/security/api/logo/', '/company/security/'):
            self.assertEqual((await client.post(route, data=logo)).status, 200)
        self.assertEqual((await client.post('/company/plugin', data=b'x' * (2 * 1024 * 1024))).status, 200)
        self.assertEqual((await client.post('/company/security/api/logo/',
                                            data=b'x' * (UPLOAD_LIMITS['/company/security/api/logo/'] + 1))).status, 413)
        self.assertEqual((await client.post('/accounts/logout/', data=b'x' * (BODY_LIMIT + 1))).status, 413)
        # A route whose view takes more than the ordinary bound gets the view's own bound, so the
        # view answers its own refusal; a 100 KiB page publish reaches the page service.
        self.assertEqual((await client.post('/pages/published/api/publish', data=b'x' * (100 * 1024))).status, 200)
        # ADR 0280: a shared file's name reaches the page service on its own route alone.
        for route in ('/pages/published/api/publish-file', '/pages/published/api/publish'):
            self.assertEqual((await client.post(route, data=b'# Plan', headers={'X-File-Name': 'plan.md'})).status, 200)
        self.assertEqual(names[-2:], ['plan.md', None])
        # ADR 0305: a dictation clip passes up to the route's own bound with its stated length and language; another
        # route never gets them. The edge, not only the Django test client, must let them through.
        clip_headers = {'X-Clip-Seconds': '31.5', 'X-Clip-Language': 'en'}
        self.assertEqual((await client.post('/api/speech/transcribe', data=b'x' * (1024 * 1024), headers=clip_headers)).status, 200)
        self.assertEqual((await client.post('/pages/published/api/publish', data=b'x', headers=clip_headers)).status, 200)
        self.assertEqual(clips[-2:], [('31.5', 'en'), (None, None)])
        self.assertEqual((await client.post('/api/speech/transcribe',
                                            data=b'x' * (UPLOAD_LIMITS['/api/speech/transcribe'] + 1))).status, 413)
        # A transcription can answer after the ordinary timeout; only the dictation route waits for it. The edge's
        # wait outlasts the web application's wait for the speech service.
        with patch('scripts.desktop_edge.SPEECH_TIMEOUT', 4):
            answers = [await client.post('/api/speech/transcribe', data=b'slow'),
                       await client.post('/pages/published/api/publish', data=b'slow')]
        self.assertEqual([answer.status for answer in answers], [200, 504])
        from scripts.desktop_edge import SPEECH_TIMEOUT
        from tenancy.voice_settings import TRANSCRIBE_WAIT
        self.assertGreater(SPEECH_TIMEOUT, TRANSCRIBE_WAIT)
        # A 4.7 MiB shared file answered 502; its bytes pass up to the share's own bound.
        self.assertEqual([(await client.get(route)).status for route in
                          ('/p/UlIljkVWqj73r6m3QXB1Lw/file', '/p/UlIljkVWqj73r6m3QXB1Lw/slides', '/big/page', '/p/x/y/file',
                           '/pages/company/40000000-0000-4000-8000-0000000000c1/file', '/p/NoDisposition1234/file')],
                         [200, 200, 502, 502, 200, 502])
        streamed = await client.get('/pages/company/40000000-0000-4000-8000-0000000000c1/slides')
        self.assertEqual((streamed.headers['Content-Length'], len(await streamed.read())), (str(3 * 1024 * 1024), 3 * 1024 * 1024))
        from tenancy import admin_assistant_views, assistant_bot_views, published_pages
        from workspaces.speech_transcription import MAX_CLIP_BYTES
        self.assertEqual(PUBLISHED_FILE_RESPONSE_LIMIT, published_pages.FILE_LIMIT)
        self.assertEqual({route: UPLOAD_LIMITS[route] for route in UPLOAD_LIMITS if not route.startswith('/company/s')
                          and route != '/company/plugin'},
                         {'/pages/published/api/publish': published_pages.REQUEST_LIMIT,
                          '/pages/published/api/publish-file': published_pages.FILE_LIMIT,
                          '/company/assistant/api/': admin_assistant_views.REQUEST_LIMIT,
                          '/company/assistant/call/': assistant_bot_views.REQUEST_LIMIT,
                          '/api/speech/transcribe': MAX_CLIP_BYTES})
        self.assertEqual([path for path, _ in received],
                         ['/company/security/api/logo/', '/company/security/', '/company/plugin',
                          '/pages/published/api/publish', '/pages/published/api/publish-file', '/pages/published/api/publish',
                          '/api/speech/transcribe', '/pages/published/api/publish'])

    async def test_web_release_changes_keep_chat_stream_and_desktop_transport_open(self):
        """Real local HTTP/SSE/WebSocket; desktop echo and content authority are fakes. Each publish selects a new
        release while the stream and the desktop socket stay open."""
        import os
        from django.test import RequestFactory, override_settings
        from control_plane.web_templates import TemplateDeploymentError, publish_templates, release_asset
        from scripts.desktop_edge import mount_shell
        root = Path(self.directory.name)
        templates, assets = root / 'templates', root / 'static'
        templates.mkdir(); assets.mkdir()
        (templates / 'home.html').write_text("{% load static %}{% static 'chat.js' %}")
        script = assets / 'chat.js'
        script.write_text('before')
        # Exact pinned VAD assets (including >2 MiB WASM/ONNX) publish and serve with their content types,
        # while invalid WASM headers or arbitrary .wasm/.onnx names stay refused.
        vad_dir = assets / 'tenancy/chat-assets/vad'
        vad_dir.mkdir(parents=True)
        (assets / 'tenancy/html-frame.js').write_text('0;')
        (vad_dir / 'ort-wasm-simd-threaded.mjs').write_text('export default {};')
        (vad_dir / 'ort-wasm-simd-threaded.wasm').write_bytes(b'\x00asm\x01\x00\x00\x00' + b'\x00' * (2 * 1024 * 1024))
        (vad_dir / 'silero_vad_v5.onnx').write_bytes(b'\x08\x07' + b'\x00' * (2 * 1024 * 1024))
        # The compiled main chat bundle is bounded separately at 4 MiB, while other .js files stay capped at 2 MiB.
        (assets / 'tenancy/chat-assets/chat-AbCd1234.js').write_bytes(b'x' * (2 * 1024 * 1024 + 65536))
        bad_assets = root / 'bad-static'
        (bad_assets / 'tenancy/chat-assets/vad').mkdir(parents=True)
        (bad_assets / 'tenancy/chat-assets/vad/ort-wasm-simd-threaded.wasm').write_bytes(b'not-wasm')
        with self.assertRaises(TemplateDeploymentError):
            publish_templates(templates, root / 'bad-dest', static_source=bad_assets, owner_uid=os.geteuid())
        (bad_assets / 'tenancy/chat-assets/vad/ort-wasm-simd-threaded.wasm').unlink()
        (bad_assets / 'other.wasm').write_bytes(b'\x00asm\x01\x00\x00\x00')
        with self.assertRaises(TemplateDeploymentError):
            publish_templates(templates, root / 'bad-dest', static_source=bad_assets, owner_uid=os.geteuid())
        (bad_assets / 'other.wasm').unlink()
        (bad_assets / 'other.js').write_bytes(b'x' * (2 * 1024 * 1024 + 1))
        with self.assertRaises(TemplateDeploymentError):
            publish_templates(templates, root / 'bad-dest', static_source=bad_assets, owner_uid=os.geteuid())
        (bad_assets / 'other.js').unlink()
        (bad_assets / 'tenancy/chat-assets/chat-TooBig12.js').write_bytes(b'x' * (4 * 1024 * 1024 + 1))
        with self.assertRaises(TemplateDeploymentError):
            publish_templates(templates, root / 'bad-dest', static_source=bad_assets, owner_uid=os.geteuid())
        destination = root / 'web-templates'
        first = publish_templates(templates, destination, static_source=assets, owner_uid=os.geteuid())
        with override_settings(WEB_TEMPLATE_ROOT=str(destination)):
            chat_resp = release_asset(RequestFactory().get('/'), first.name, 'tenancy/chat-assets/chat-AbCd1234.js')
            try:
                self.assertEqual(chat_resp['Content-Type'], 'text/javascript')
            finally:
                chat_resp.close()
            wasm_resp = release_asset(RequestFactory().get('/'), first.name, 'tenancy/chat-assets/vad/ort-wasm-simd-threaded.wasm')
            try:
                self.assertEqual(wasm_resp['Content-Type'], 'application/wasm')
                # CASA F2: only a script or a stylesheet is shared with the opaque-origin frames.
                self.assertEqual((wasm_resp.get('Access-Control-Allow-Origin'), wasm_resp['Cross-Origin-Resource-Policy']),
                                 (None, 'same-origin'))
            finally:
                wasm_resp.close()
            onnx_resp = release_asset(RequestFactory().get('/'), first.name, 'tenancy/chat-assets/vad/silero_vad_v5.onnx')
            try:
                self.assertEqual(onnx_resp['Content-Type'], 'application/octet-stream')
            finally:
                onnx_resp.close()
            async def backend(request):
                parts = request.path.split('/', 3)
                response = release_asset(RequestFactory().get(request.path), parts[2], parts[3])
                try:
                    return web.Response(body=b''.join(response.streaming_content), headers=dict(response.headers))
                finally:
                    response.close()

            upstream = web.Application()
            upstream.router.add_get('/web-assets/{path:.*}', backend)
            server = TestServer(upstream)
            await server.start_server()
            self.addAsyncCleanup(server.close)
            edge = web.Application()
            mount_chat(edge, self.coordinator, 'https://chat.test')

            async def desktop(request):
                socket = web.WebSocketResponse()
                await socket.prepare(request)
                async for message in socket:
                    if message.type == web.WSMsgType.TEXT:
                        await socket.send_str(message.data)
                return socket

            edge.router.add_get('/desktop/ws', desktop)
            mount_shell(edge, str(server.make_url('/')), root)
            client = TestClient(TestServer(edge))
            await client.start_server()
            self.addAsyncCleanup(client.close)
            headers = {'Origin': 'https://chat.test', 'Cookie': 'sessionid=' + self.cookie,
                       'X-CSRFToken': self.csrf}
            stream = await client.post('/chat/api/stream_page', json={'conversation': self.conversation, 'limit': 50}, headers=headers)
            self.addCleanup(stream.close)
            self.assertTrue((await stream.content.readline()).startswith(b'data: '))
            socket = await client.ws_connect('/desktop/ws')
            self.addAsyncCleanup(socket.close)
            for body in ('after', 'before'):
                script.write_text(body)
                release = publish_templates(templates, destination, static_source=assets, owner_uid=os.geteuid())
                self.assertNotEqual(release.name, first.name)
                asset = await client.get(f'/web-assets/{release.name}/chat.js')
                self.assertEqual(await asset.text(), body)
                # CASA F3: the page's own script is this site's only; a script of an opaque-origin frame is shared without CORS.
                frame = await client.get(f'/web-assets/{release.name}/tenancy/html-frame.js')
                self.assertEqual([(answer.headers.get('Access-Control-Allow-Origin'),
                                   answer.headers['Cross-Origin-Resource-Policy']) for answer in (asset, frame)],
                                 [(None, 'same-origin'), (None, 'cross-origin')])
                await socket.send_str(body)
                self.assertEqual((await socket.receive(timeout=2)).data, body)
                self.assertFalse(stream.content.at_eof())
            # The same authenticated stream continues carrying turn updates.
            result = await client.post('/chat/api/submit', json={'conversation': self.conversation,
                'request': str(uuid4()), 'text': 'synthetic after rollback'}, headers=headers)
            self.assertEqual(result.status, 200)
            async def changed_frame():
                while True:
                    line = await stream.content.readline()
                    if b'synthetic after rollback' in line:
                        return line
                    if not line:
                        self.fail('Chat stream closed during web deployment.')
            self.assertIn(b'synthetic after rollback', await asyncio.wait_for(changed_frame(), 5))

    async def window_frames(self, response, count):
        frames = []
        while len(frames) < count:
            line = await asyncio.wait_for(response.content.readline(), 4)
            if line.startswith(b'data: '):
                frames.append(json.loads(line[6:]))
        return frames


    async def test_a_window_stream_refuses_an_unclosed_shape_and_a_foreign_object(self):
        for subscriptions in ([], [{'activity': True}] * 2, [{'room': 'not-an-id'}],
                              [{'conversation': self.conversation, 'limit': 5000}], [{'file': 'x'}],
                              [{'activity': False}], 'activity',
                              [{'room': str(uuid4())} for _ in range(7)]):
            with self.subTest(subscriptions=subscriptions):
                self.assertEqual((await self.post('window_stream', {'subscriptions': subscriptions})).status, 400)
        # A conversation the member does not hold: the whole window is not found, before any frame.
        self.assertEqual((await self.post('window_stream', {'subscriptions': [
            {'conversation': self.conversation, 'limit': 50}, {'conversation': str(uuid4()), 'limit': 50}]})).status, 404)


    async def test_a_window_with_four_panes_holds_one_stream_and_one_login_check_per_tick(self):
        """A window with four panes (a conversation, two rooms and the
        activity view) is one stream. Each tick checks the login once for every
        pane; an activity read takes that identity and adds only its own check
        after its read."""
        from .chat_service import MEMBER_STREAMS
        rooms = [str(uuid4()), str(uuid4())]
        feed = {'schema': 1, 'at': 1.0, 'window_seconds': 3600, 'bots': []}
        real_content, activity_reads = self.content, []

        def content(request):
            if request['action'] == 'activity_state':
                activity_reads.append(len(lookups))
                return json.loads(json.dumps(feed))
            if request['action'] == 'room_changes':
                return {'version': 1}
            return real_content(request)
        self.coordinator.content = self.coordinator.gateway.content = content
        self.coordinator.gateway.room_history = lambda cookie, name: {'room': {'id': name}, 'posts': []}
        real_session, lookups = self.session, []

        def session(digest):
            lookups.append(digest)
            return real_session(digest)
        self.session = session
        subscriptions = [{'conversation': self.conversation, 'limit': 50}, *({'room': room} for room in rooms),
                         {'activity': True}]
        polls = StreamPolls()
        with patch('workspaces.chat_service.asyncio', polls):
            response = await self.post('window_stream', {'subscriptions': subscriptions})
            self.assertEqual(response.status, 200)
            self.assertEqual(len(await self.window_frames(response, 4)), 4)
            await polls.ready()
            per_tick = []
            for _ in range(40):
                looked, read = len(lookups), len(activity_reads)
                await polls.advance()
                per_tick.append((len(lookups) - looked, len(activity_reads) - read, polls.elapsed))
            # A login revoked between ticks ends the stream at the next tick, before any read.
            self.allowed = False
            looked, read = len(lookups), len(activity_reads)
            polls.release()
            await asyncio.wait_for(response.read(), 4)
            self.assertEqual((len(lookups) - looked, len(activity_reads) - read), (1, 0))
        # Rooms and the conversation add no login check; an idle activity view
        # (3 s) adds one, after its read, at its own ticks.
        self.assertEqual({(count, reads) for count, reads, _ in per_tick}, {(1, 0), (2, 1)}, per_tick)
        self.assertEqual(sum(reads for _, reads, _ in per_tick), int(polls.elapsed // 3), per_tick)
        # The window counts as one of the member's streams.
        self.allowed = True
        open_streams = [await self.post('window_stream', {'subscriptions': subscriptions})]
        for _ in range(MEMBER_STREAMS - 1):
            open_streams.append(await self.post('stream_page', {'conversation': self.conversation, 'limit': 50}))
        self.assertEqual([item.status for item in open_streams], [200] * MEMBER_STREAMS)
        self.assertEqual((await self.post('stream_page', {'conversation': self.conversation, 'limit': 50})).status, 503)
        for item in open_streams:
            item.close()

    async def test_an_activity_read_never_reaches_a_login_revoked_or_changed_during_it(self):
        """The activity read takes the tick's identity, so its own check
        after the read is what keeps a reply from a login lost during that read."""
        feed = {'schema': 1, 'at': 1.0, 'window_seconds': 3600, 'bots': []}
        real_content, owner = self.content, self.owner
        for change in ('revoked', 'foreign'):
            with self.subTest(change=change):
                self.allowed, self.owner, reads = True, owner, []

                def content(request, *, _reads=reads, _change=change):
                    if request['action'] != 'activity_state':
                        return real_content(request)
                    _reads.append(request)
                    if len(_reads) == 2:
                        # The content service answered; the login changes before the edge replies.
                        if _change == 'revoked':
                            self.allowed = False
                        else:
                            self.owner = {**owner, 'subject': str(uuid4())}
                    return {**json.loads(json.dumps(feed)), 'at': float(len(_reads))}
                self.coordinator.content = self.coordinator.gateway.content = content
                polls = StreamPolls()
                with patch('workspaces.chat_service.asyncio', polls):
                    response = await self.post('window_stream', {'subscriptions': [{'activity': True}]})
                    self.assertEqual(response.status, 200)
                    self.assertEqual((await self.window_frames(response, 1))[0]['data']['at'], 1.0)
                    await polls.ready()
                    polls.release()
                    rest = await asyncio.wait_for(response.read(), 4)
                self.assertEqual(len(reads), 2)
                self.assertNotIn(b'"at":2.0', rest)
                self.assertIn(b'{"key":"activity","ended":true}', rest)
        self.owner = owner


    async def deadline_client(self, cancelled=None):
        @web.middleware
        async def observe(request, handler):
            try:
                return await handler(request)
            except asyncio.CancelledError:
                if cancelled is not None:
                    cancelled.set()
                raise
        app = web.Application(middlewares=[observe])
        mount_chat(app, self.coordinator, 'https://chat.test', max_streams=1, idle_poll_seconds=.1)
        client = TestClient(TestServer(app, handler_cancellation=True))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def deadline_post(self, client):
        return await client.post('/chat/api/stream_page',
            json={'conversation': self.conversation, 'limit': 50},
            headers={'Origin': 'https://chat.test', 'Cookie': 'sessionid=' + self.cookie,
                     'X-CSRFToken': self.csrf})

    async def deadline_reopened(self, client):
        async def ready():
            while True:
                response = await self.deadline_post(client)
                if response.status == 200:
                    return response
                self.assertEqual(response.status, 503)
                await response.read()
                await asyncio.sleep(.01)
        return await asyncio.wait_for(ready(), 4)

    async def test_stream_deadline_refuses_initial_read_but_holds_its_slot_until_worker_finishes(self):
        client = await self.deadline_client()
        entered, finished = asyncio.Event(), asyncio.Event()
        release, loop = threading.Event(), asyncio.get_running_loop()
        original = self.coordinator.gateway.history_page

        def slow(*args, **kwargs):
            loop.call_soon_threadsafe(entered.set)
            try:
                if not release.wait(8):
                    raise TimeoutError('Test read not released')
                return original(*args, **kwargs)
            finally:
                loop.call_soon_threadsafe(finished.set)
        self.coordinator.gateway.history_page = slow
        with patch('workspaces.chat_service.STREAM_LIFETIME_SECONDS', .5, create=True):
            request = asyncio.create_task(self.deadline_post(client))
            try:
                await asyncio.wait_for(entered.wait(), 4)
                response = await asyncio.wait_for(asyncio.shield(request), 2)
                self.assertEqual(response.status, 503)
                self.assertEqual(response.headers['Retry-After'], '1')
                await response.read()
                self.assertFalse(finished.is_set())
                refused = await self.deadline_post(client)
                self.assertEqual(refused.status, 503)
                await refused.read()
            finally:
                release.set()
                await asyncio.wait_for(finished.wait(), 4)
                if not request.done():
                    (await asyncio.wait_for(request, 4)).close()
                elif not request.cancelled():
                    request.result().close()
            self.coordinator.gateway.history_page = original
            (await self.deadline_reopened(client)).close()
        self.assertEqual(self.messages, [])

    async def test_stream_deadline_ends_open_stream_without_releasing_a_running_poll(self):
        client = await self.deadline_client()
        entered, finished = asyncio.Event(), asyncio.Event()
        release, loop = threading.Event(), asyncio.get_running_loop()
        original, calls = self.coordinator.changes, 0

        def slow(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return original(*args, **kwargs)
            loop.call_soon_threadsafe(entered.set)
            try:
                if not release.wait(8):
                    raise TimeoutError('Test poll not released')
                return original(*args, **kwargs)
            finally:
                loop.call_soon_threadsafe(finished.set)
        self.coordinator.changes = slow
        with patch('workspaces.chat_service.STREAM_LIFETIME_SECONDS', .5, create=True):
            response = await self.deadline_post(client)
            try:
                self.assertEqual(response.status, 200)
                self.assertTrue((await response.content.readline()).startswith(b'data: '))
                await asyncio.wait_for(entered.wait(), 4)
                await asyncio.wait_for(response.read(), 2)
                self.assertFalse(finished.is_set())
                refused = await self.deadline_post(client)
                self.assertEqual(refused.status, 503)
                await refused.read()
            finally:
                release.set()
                await asyncio.wait_for(finished.wait(), 4)
                response.close()
            self.coordinator.changes = original
            (await self.deadline_reopened(client)).close()
        self.assertEqual(self.messages, [])


    async def test_denied_streams_release_capacity(self):
        for _ in range(9):
            self.assertEqual((await self.post('stream', {'conversation': str(uuid4())})).status, 404)
        response = await self.post('stream', {'conversation': self.conversation})
        self.assertEqual(response.status, 200)
        response.close()


class RoomFileAuditInputTests(TestCase):

    def test_a_room_post_of_another_shape_is_refused_before_audit_or_effect(self):
        # Review: a non-string bot was a TypeError and a 500; it is a refusal now.
        from unittest.mock import Mock
        from .chat_service import audited_call
        client, call = Mock(), Mock()
        room = str(uuid4())
        for extra in ({'ask': 1}, {'ask': None}, {'asks': [1]}, {'asks': 'bot'}, {'asks': [None]}):
            with self.subTest(extra=extra), self.assertRaises(ProviderDenied):
                audited_call(client, {'owner': {'tenant': str(uuid4()), 'subject': str(uuid4())}}, 'room_post',
                             {'room': room, 'request': str(uuid4()), 'text': 'Hi', **extra}, call)
        client.reserve.assert_not_called()
        call.assert_not_called()

        # Verify handle_stream_action cancels and awaits sibling poller.open() tasks on failure.
        from .chat_service import _ChatEdgeContext, _ChatStreamHandler

        async def _verify_open_cancel():
            started = asyncio.Event()
            cancelled = asyncio.Event()

            class FailingPoller:
                owner = None
                key = None

                async def open(self):
                    await started.wait()
                    raise ValueError('bad stream target')

            class SlowPoller:
                owner = None
                key = None

                async def open(self):
                    started.set()
                    try:
                        await asyncio.sleep(10)
                    except asyncio.CancelledError:
                        cancelled.set()
                        raise

            edge = _ChatEdgeContext(
                Mock(), 'https://app.example.com',
                cookie_name='sessionid', max_streams=4, idle_poll_seconds=1.0,
                read_bound_seconds=5.0, in_flight_read_seconds=0.5, manual_handoff=None,
                attachments=Mock(), max_member_streams=4, typing_warmup=None,
                hub=Mock(), speech=None, speech_stream=None,
            )
            edge.reserve_stream = lambda *_a, **_kw: 'reserved-slot'
            edge.release_stream = Mock()
            streams = _ChatStreamHandler(edge)

            async def fake_build_pollers(*_args, **_kwargs):
                return {'slow': SlowPoller(), 'fail': FailingPoller()}

            streams.build_pollers = fake_build_pollers
            source = {'owner': {'tenant': str(uuid4()), 'subject': str(uuid4()), 'workspace': str(uuid4())}}
            with self.assertRaisesRegex(ValueError, 'bad stream target'):
                await streams.handle_stream_action(Mock(), 'window_stream', 'cookie', source, {}, {})
            self.assertTrue(cancelled.is_set())
            edge.release_stream.assert_called_once_with('reserved-slot')

        asyncio.run(_verify_open_cancel())
        # ADR 0316 section 8: so is a goal decision whose identifiers or totals are not well formed.
        from .bot_gateway import BotGateway
        client, sent, gateway = Mock(), [], BotGateway.__new__(BotGateway)
        gateway.content = lambda request: sent.append(request) or {'changed': True}
        owner, good = {'owner': {'tenant': str(uuid4()), 'subject': str(uuid4())}}, {
            'conversation': str(uuid4()), 'goal': str(uuid4()), 'decision': 'resume', 'runs': 20, 'budget_micros': 5}
        for wrong in ({'conversation': 'free text'}, {'goal': 'free text'}, {'decision': 'edit'}, {'decision': 'start'},
                      {'runs': '20'}, {'budget_micros': True}):
            with self.subTest(wrong=wrong), self.assertRaises(ProviderDenied):
                audited_call(client, owner, 'goal_decide', {**good, **wrong}, call)
        self.assertEqual((client.mock_calls, call.mock_calls), ([], []))
        gateway.goal_decide('cookie', **good)
        start = {**good, 'decision': 'start'}
        del start['runs'], start['budget_micros']
        gateway.goal_decide('cookie', **start)
        self.assertEqual(sent, [{'action': 'goal_decide', 'cookie': 'cookie', **values} for values in (good, start)])
