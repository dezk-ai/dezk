"""Published private chat HTTP and durable queue adapter.

Ownership and queue checks are application guards.
Host execution and fencing are supplied by the trusted runtime, never HTTP fields.
This module does not implement guest isolation or model transport.
"""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import threading
from contextlib import asynccontextmanager, closing, contextmanager

from aiohttp import web

from .database_tasks import database_task
from .bot_gateway import BotGateway
from .cancellation_audit import CancellationAudit
from .conversations import conversation_title_checked, identifier
from .desktop_gateway import allowed_origins
from .dispatch_queue import STOP_CODES, STOPPED_BY_ADMINISTRATOR, WorkspaceAdmission
from .admission_owner import owner_checked
from .controller_selection import admission_records
from .errors import FreshnessUnavailable, ProviderDenied
from .http_request_head import read_body
from .stream_wake import WakeHub, WakeListener, account_keys, owner_key, room_key
from .upload_types import REFUSAL as UPLOAD_TYPE_REFUSAL


ADMISSION_CAPABILITIES = {
    'warmup': 'private_chat',
    'create': 'private_chat',
    'submit': 'private_chat',
    'history': 'private_chat',
    'history_page': 'private_chat',
    # ADR 0178: a file's versions in the member's own conversation.
    'shown_versions': 'private_chat',
    # ADR 0189: the home files the member's own conversation read or wrote.
    'conversation_files': 'private_chat',
    'stream_page': 'private_chat',
    'feedback': 'private_chat',
    # ADR 0202 amendment of 2026-10-21: the owner's title for their own conversation.
    'rename': 'private_chat',
    'past_conversations': 'private_chat',
    'reopen_conversation': 'private_chat',
    # ADR 0204: the owner's search of their own conversations; not audited, as their own reads are not.
    'conversation_search': 'private_chat',
    'cancel': 'private_chat',
    'stream': 'private_chat',
    # ADR 0178: one stream per window; each subscription is admitted for its own capability.
    'window_stream': 'private_chat',
    'schedules': 'schedules',
    'schedule_cancel': 'schedules',
    'schedule_pause': 'schedules',
    # The owner previews and saves an edit of a routine.
    'schedule_preview': 'schedules',
    'schedule_edit': 'schedules',
    # ADR 0133, 2026-10-11: approving the room a private routine posts to publishes to it.
    'schedule_room': 'shared_publication',
    'bots': 'private_chat',
    # ADR 0209 phase 2: the run owner's page relays its assistant calls; the content
    # service lists and accepts only the owner's own.
    'assistant_calls': 'private_chat',
    'assistant_result': 'private_chat',
    'assistant_unavailable': 'private_chat',
    'conversations': 'private_chat',
    'active': 'private_chat',
    'ensure': 'private_chat',
    'bot_create': 'bot_authoring',
    'bot_update': 'bot_authoring',
    # Whether matching catalog skills that the agent has not selected can load is part of it too.
    'bot_catalog_skills': 'bot_authoring',
    # Whether the agent browses in its own session is part of it too.
    'bot_own_browser': 'bot_authoring',
    # ADR 0052 amendment 2026-10-08: applying a bot's proposal is an edit.
    'bot_proposal': 'bot_authoring', 'bot_proposal_decide': 'bot_authoring',
    'bot_delete': 'bot_authoring',
    'bot_share': 'shared_publication',
    'bot_unshare': 'shared_publication',
    # ADR 0133: a room post is a publication to the room's members.
    # ADR 0178: the line under each of the member's own answers.
    'run_usage': 'private_chat',
    'rooms': 'shared_publication', 'room_reviews': 'shared_publication', 'room_history': 'shared_publication',
    'room_post': 'shared_publication', 'room_stream': 'shared_publication',
    'room_consent': 'shared_publication', 'room_routine': 'shared_publication',
    'room_share_preview': 'shared_publication', 'room_share': 'shared_publication',
    'room_folder': 'shared_publication', 'room_file': 'shared_publication',
    'room_context': 'shared_publication', 'room_context_file': 'shared_publication',
    'room_context_file_remove': 'shared_publication',
    # ADR 0178: company-wide metadata under the tenant deployment ceiling; the content
    # service checks the login's own activity view standing.
    'activity_state': 'tenant_audit',
    'activity_ack': 'tenant_audit',
    # ADR 0195: an administrator's Stop run; the content service checks the stop standing.
    'activity_stop': 'tenant_audit',
    'activity_stream': 'tenant_audit',
    'conversation_bot': 'private_chat',
    # ADR 0091: the owner's attached skills of one conversation. ADR 0132: the
    # member API no longer searches the Hermes hub or attaches from it.
    'skills': 'private_chat',
    'skill_detach': 'private_chat',
    'skill_remind': 'private_chat',
    'company_skills': 'private_chat',
    'bot_skills': 'private_chat',
    'bot_skill_select': 'bot_authoring',
    'bot_skill_remove': 'bot_authoring',
    'bot_skill_catalog_select': 'bot_authoring',
    'bot_skill_catalog_remove': 'bot_authoring',
    # ADR 0202: the bot owner selects personal skills without bot_authoring.
    'bot_personal_skills': 'private_chat',
    'bot_personal_select': 'private_chat',
    'bot_personal_remove': 'private_chat',
    'personal_skill_forget': 'private_chat',
    # ADR 0202 note 2026-10-21: a skill command attaches a personal skill to this conversation.
    'skill_personal_attach': 'private_chat',
    'skill_personal_detach': 'private_chat',
    # ADR 0202 /learn: the owner's turn and the owner's inactive drafts.
    'learn': 'private_chat',
    'skill_install_request': 'private_chat',
    'learn_draft': 'private_chat',
    'learn_draft_close': 'private_chat',
}
# docs/editions.md (amendment of 2026-11-26): an extension may add chat edge actions with their schema, admission
# capability, record and handler (the ``chat_actions`` registry of ``workspaces.extensions``). The open edition has
# none, so the edge refuses each one as not found.


# ADR 0103: chat actions that are privileged effects or content access. Each sends a reservation request to the
# audit sink before it is forwarded. Note: open code names only the action and its outcome
# fields; the sink of the tree composes any record (:func:`member_record`).
RECORDED_ACTIONS = frozenset({
    'warmup', 'rename', 'reopen_conversation', 'schedule_cancel', 'schedule_pause', 'schedule_edit', 'schedule_room',
    'bot_skill_catalog_select', 'bot_skill_catalog_remove', 'bot_personal_select', 'bot_personal_remove',
    'personal_skill_forget', 'skill_personal_attach', 'skill_personal_detach',
    'room_post', 'room_consent', 'room_routine', 'room_share', 'room_context', 'room_context_file',
    'room_context_file_remove', 'room_file', 'attachment_upload',
    # ADR 0295: the internal names are not edge actions; `shown` calls them.
    'own_attachment', 'shown_file',
    'bot_share', 'bot_unshare',
})


# ADR 0228 rules 2 to 4: reads of other members' or company data. Each sends one
# `read` request to the audit sink before the data.
READ_ACTIONS = frozenset({'room_file', 'own_attachment', 'shown_file'})


# The identifier fields of a member action that an open tree passes to its sink; every other
# field, such as a title, a post's text or a skill's name and description, stays out of the open record fields.
RECORD_IDENTIFIERS = frozenset({'conversation', 'message', 'file', 'attachment', 'schedule', 'bot', 'room', 'room_bot',
                                'turn', 'routine', 'subject', 'member', 'run', 'ask', 'asks'})


def member_record(owner, action, fields):
    """The audit sink request of the member ``owner``'s ``action`` from its outcome ``fields`` (an edge action's
    values, or the fields of a Stop run or a Take control). The tree decides, not the environment: an open
    tree's sink (NullAudit) takes the action, the company and member identifiers and the identifier fields, and keeps
    nothing; a commercial tree composes its record from them with its named part, and refuses (``EditionRefused``)
    when the part is missing."""
    from .edition import COMMERCIAL, EditionRefused, open_tree
    from .extensions import provided
    if open_tree():
        # Only identifier fields reach the open sink, never free text (a title, a post, a description or a name).
        return {'action': action, 'company': owner['tenant'], 'member': owner['subject'],
                'fields': {name: value for name, value in fields.items() if name in RECORD_IDENTIFIERS}}
    compose = getattr(provided('chat_action_records', {'DEZK_EDITION': COMMERCIAL}), 'member_record', None)
    if not callable(compose):
        raise EditionRefused('The chat action record part is malformed.')
    return compose(owner, action, fields)


def room_post_checked(values):
    """ADR 0178: a post's room, ask and asks. A value of another shape is refused here, before a reservation, as the
    content service would refuse it."""
    asks = values.get('asks', [])
    if (type(values['room']) is not str or ('ask' in values and type(values['ask']) is not str)
            or type(asks) is not list or any(type(item) is not str for item in asks)):
        raise ProviderDenied('Invalid room post.')
    return values


def audited_call(client, source, action, values, call):
    """Reserve with the audit sink, call, and give the sink the outcome; without a client, just call."""
    if action in {'room_file','room_context_file','room_context_file_remove','bot_personal_select','bot_personal_remove','personal_skill_forget',
                  'skill_personal_attach','skill_personal_detach'} and type(values.get('name')) is not str:
        raise ProviderDenied('Invalid room file name.')
    if action == 'rename':
        # ADR 0202 amendment: a malformed title or identifier is refused here, before a reservation.
        identifier(values['conversation'])
        conversation_title_checked(values['title'])
    if action == 'reopen_conversation':
        identifier(values['conversation'])
    if action in ('skill_personal_attach', 'skill_personal_detach'):
        identifier(values['conversation'])
    # ADR 0295: a delivery record names only identifiers, checked before the record.
    if action == 'own_attachment':
        identifier(values['attachment'])
    if action == 'shown_file':
        for name in ('conversation', 'message', 'file'):
            identifier(values[name])
    if action in ('bot_share', 'bot_unshare'):
        identifier(values['bot'])
        identifier(values['subject'])
    if client is None:
        return call()
    if action not in RECORDED_ACTIONS:
        # docs/editions.md (amendment of 2026-11-26): the record of an extension's action; the open edition has none.
        from .extensions import registry
        extension = registry('chat_actions').get(action)
        # R18-27: each entry names its record or None (an action with no record on purpose); the registry
        # refuses an entry without the field, so a lost field never drops the record.
        if extension is None or extension['audited'] is None:
            return call()
        return reserved_call(client, member_record(source['owner'], action, values), call, read=extension['read'])
    if action == 'room_post':
        room_post_checked(values)
    # ADR 0133, 2026-10-10: a share refused because the text or the members
    # changed since the preview posted nothing, and the sink gets a refused outcome.
    # An edit refused by its bounds or a newer revision changed nothing.
    refused = lambda result: isinstance(result, dict) and (
        (action == 'room_share' and result.get('posted') is False)
        or (action == 'schedule_edit' and result.get('saved') is False)
        or (action == 'schedule_room' and result.get('approved') is False)
        # ADR 0202 note 2026-10-21: an attach refused by a bound changed nothing.
        or (action == 'skill_personal_attach' and 'refused' in result))
    return reserved_call(client, member_record(source['owner'], action, values), call, read=action in READ_ACTIONS,
                         refused=refused)


def reserved_call(client, record, call, *, read=False, refused=None):
    """ADR 0103: send the reservation request ``record`` (:func:`member_record`) to the audit sink, call, and give
    the sink the outcome. ADR 0228 rules 3 and 4: a ``read`` sends one request before the data, and no outcome
    follows."""
    if read:
        client.read(record)
        return call()
    request = client.reserve(record)
    try:
        result = call()
    except BaseException:
        client.outcome(record, request, 'failed')
        raise
    client.outcome(record, request, 'refused' if refused is not None and refused(result) else 'succeeded')
    return result


# ADR 0178: the closed fields of one run's usage on the wire. The model is
# named by its label and revision only; no key, key reference, or endpoint digest.
# And the effort its rounds ran with, or null when the ledger did not record one.
RUN_USAGE_FIELDS = ('rounds', 'input_tokens', 'output_tokens', 'estimated_micro_usd', 'unpriced',
                    # Absent when the ledger has no count; the context pill reads them.
                    'cache_read_tokens', 'cache_write_tokens', 'largest_input_tokens')
RUN_MODEL_FIELDS = ('model', 'label', 'revision', 'effort')


def run_usage_entry(value):
    """One run's usage from the ledger, reduced to the closed wire fields. A fact
    the ledger did not record stays absent or null; nothing is guessed. docs/editions.md: an extension may add
    the closed fields of its own facts (the ``run.usage`` hooks); the open edition adds none."""
    if not isinstance(value, dict):
        raise ProviderDenied('Invalid run usage.')
    from .model_endpoint import EFFORTS
    entry = {name: value[name] for name in RUN_USAGE_FIELDS if name in value}
    models = value.get('models')
    if isinstance(models, list):
        entry['models'] = [{name: item.get(name) for name in RUN_MODEL_FIELDS}
                           for item in models[:4] if isinstance(item, dict)
                           and type(item.get('model')) is str and type(item.get('label')) is str
                           and (item.get('revision') is None or type(item.get('revision')) is int)
                           and (item.get('effort') is None or item.get('effort') in EFFORTS)]
    from .extensions import contribute
    entry.update(contribute('run.usage', value=value))
    return entry


class ChatCoordinator:
    audit_sink = None  # ADR 0103: an AuditSinkClient, set by the launcher

    def __init__(self, path, source, content, *, bot_version, statement_version,
                 generation, fenced, cancel_active, guard=None, owner_seen=None, skill_hub=None, queued_wait=None, turn_queued=None, controller=None):
        identifier(bot_version)
        if not callable(statement_version):
            raise ProviderDenied('Trusted company statement resolver required.')
        self.controller = controller
        self.path, self.source, self.content = path, source, content
        self.bot_version, self.statement_version = bot_version, statement_version
        self.generation, self.fenced = generation, fenced
        self.cancel_active = cancel_active
        self.skill_hub = skill_hub  # Kept for existing callers; the member API does not use it (ADR 0132).
        # None, or a call that gives the fields of each queued turn while an extension's drain holds the queue
        # (scripts/chat_runtime.world_drain), or None when nothing holds it. The open edition has none.
        if queued_wait is not None and not callable(queued_wait):
            raise ProviderDenied('Invalid queued turn reader.')
        self.queued_wait = queued_wait or (lambda: None)
        if guard is not None and not callable(guard):
            raise ProviderDenied('Chat admission guard is invalid.')
        # A launch service's guard of an owner's capability (``guard(owner, capability)``), or None.
        self.guard = guard
        # Called with the owner of every admitted request: the host behind the
        # edge admits an owner it did not start with (ADR 0059 test 1).
        self.owner_seen = owner_seen
        # Wakes the owner's idle host at once for a queued turn.
        self.turn_queued = turn_queued
        self.logins = {}
        # Change signatures and history pages reuse idle read-only
        # queues; see ``read_queue``.
        self.readers_lock, self.readers, self.readers_epoch = threading.Lock(), [], 0
        self.gateway = BotGateway(content=content, dispatch=self.enqueue, history=self.history, cancel=self.cancel,
                                  run_usage=self.run_usage, activity=self.activity_state, activity_stop=self.activity_stop)

    # ADR 0209 phase 2: (tenant, subject) -> (call key, assistant summary) from the
    # published model settings; None where the launcher serves no node document.
    assistant_reader = None

    def assistant_kinds(self, owner):
        """The assistant kinds the control plane published for this member now;
        none without a reader or a published summary."""
        if not callable(self.assistant_reader):
            return []
        try:
            _key, summary = self.assistant_reader(owner['tenant'], owner['subject'])
        except (ProviderDenied, OSError, ValueError, TimeoutError):
            return []
        return sorted(summary) if isinstance(summary, dict) else []

    def activity_state(self, cookie, range=None, source=None):
        """ADR 0178: the company activity view. The content service checks the login's
        own activity standing and gives bot states; this adds the closed catalog text of
        each failed run, then drops the identifiers it used, and an extension may add its
        own fields over the same range. Metadata only. A range past the last hour is
        capped by the content service at the company's reach.

        ``source`` is the identity trusted code resolved for this cookie in the
        same stream tick; without it the cookie is resolved here.
        The check after the read stays: the failure text and the usage are read
        here after the content service's last check, and the next tick's login
        check runs only after this reply is written."""
        if source is None:
            source = self.identity(cookie)
        feed = self.gateway.content({'action': 'activity_state', 'cookie': cookie, **({'range': range} if range is not None else {})})
        tenant = source['owner']['tenant']
        wanted = [(bot['owner'], run['message']) for bot in feed['bots'] for run in bot['runs'] if run.get('message')]
        failures = {}
        if wanted:
            with self.read_queue() as queue:
                failures = queue.tenant_failures(tenant, wanted)
        from .denials import public
        for bot in feed['bots']:
            for run in bot['runs']:
                message = run.pop('message', None)
                if message in failures:
                    run['failure'] = public(failures[message])['message']
        # docs/editions.md: an extension may add each bot's usage over the same range; the open edition adds no
        # usage fields.
        from .extensions import run
        run('activity.reading', coordinator=self, source=source, feed=feed)
        current = self.identity(cookie)
        if current['owner'] != source['owner']:
            raise ProviderDenied('Activity view read denied.')
        return feed

    # ADR 0178: the reader of the usage of the login's own runs that a launch service gives, or None.
    run_usage_reader = None

    def run_usage(self, cookie, runs):
        """ADR 0178: each of the login's own runs' tokens and estimated cost. A reader reads only the
        rounds of the login's tenant and subject, so a run identifier names nothing of another member's. Without
        a reader the content service answers from its per-turn usage record, for the owner of the login that it
        checks itself (docs/editions.md decision 2g)."""
        source = self.identity(cookie)
        if callable(self.run_usage_reader):
            usage = self.run_usage_reader(source['owner'], list(runs))
        else:
            usage = self.content({'action': 'run_usage', 'cookie': cookie, 'runs': list(runs)})
        if self.identity(cookie)['owner'] != source['owner']:
            raise ProviderDenied('Run usage read denied.')
        return {'schema': 1, 'runs': {run: run_usage_entry(value) for run, value in usage['runs'].items()}}

    def identity(self, cookie):
        if not isinstance(cookie, str) or not cookie or len(cookie) > 4096:
            raise ProviderDenied('Chat authentication required.')
        return self.source.session(hashlib.sha256(cookie.encode()).hexdigest())['payload']

    def queue(self, source):
        def eligible(owner, action, context):
            current = self.source.session(source['session_digest'])['payload']
            return current['owner'] == owner and (context is None or (
                context['session_digest'] == current['session_digest']
                and context['permission_revision'] == current['permission_revision']))
        return WorkspaceAdmission(self.path, records=admission_records(self.controller, self.path), eligible=eligible, generation=self.generation, fenced=self.fenced)

    @contextmanager
    def read_queue(self):
        """A read-only queue for change signatures and history pages, held for one read.

        A read takes an idle queue and gives it back, and reuses it while the
        controller selection holds, so a stream tick or a history page does not
        reopen and recheck the database. A read opens a
        new queue only when every open one is in use, so reads still run at the
        same time. The idle queues are not bound to a thread: the executor of
        ``asyncio.to_thread`` can run two sequential reads on two threads.
        It admits nothing: its eligibility check always refuses, and its callers
        only read the owner's rows. Every write and admission keeps ``queue``."""
        with self.readers_lock:
            reader, epoch = (self.readers.pop() if self.readers else None), self.readers_epoch
        try:
            if reader is None:
                reader = WorkspaceAdmission(
                    self.path, records=admission_records(self.controller, self.path),
                    eligible=lambda owner, action, context: False, generation=self.generation, fenced=self.fenced)
            else:
                self.controller.check_selection()
            yield reader
        finally:
            if reader is not None:
                with self.readers_lock:
                    kept = epoch == self.readers_epoch
                    if kept:
                        self.readers.append(reader)
                if not kept:
                    reader.close()

    def close(self):
        """Close the read-only queues; a later call opens them again, and a queue in use closes when its read ends."""
        with self.readers_lock:
            readers, self.readers = self.readers, []
            self.readers_epoch += 1
        for reader in readers:
            reader.close()

    def admit(self, source, capability):
        owner_checked(source['owner'])
        owner = source['owner']
        receipt = None if self.guard is None else self.guard(owner, capability)
        if self.owner_seen is not None:
            self.owner_seen(owner)
        # ADR 0138: the owner's latest resolved sign-in; an app wake resolves it again.
        self.logins[owner['workspace']] = {'session_digest': source['session_digest'],
                                           'permission_revision': source['permission_revision']}
        return receipt

    def latest_login(self, owner):
        """The last sign-in this edge resolved for the owner's workspace, or None."""
        return self.logins.get(owner.get('workspace')) if isinstance(owner, dict) else None

    def enqueue(self, cookie, conversation, message, bot_version=None):
        """``bot_version`` is the conversation's bot's current version as the
        gateway read it before storing the turn (ADR 0052); None means a content
        service without bots, whose every turn runs under the pinned version."""
        source = self.identity(cookie)
        with closing(self.queue(source)) as queue:
            old = queue.turn_replay(source['owner'], message)
            if old is not None:
                if old['owner'] != owner_checked(source['owner']) or json.loads(old['context'])['conversation'] != conversation:
                    raise ProviderDenied('Turn not found.')
            else:
                bot_version = self.bot_version if bot_version is None else identifier(bot_version)
                queue.enqueue(source['owner'], message, dict(conversation=conversation, message=message,
                    bot_version=bot_version, statement_version=self.statement_version(source['owner']),
                    session_digest=source['session_digest'],
                    permission_revision=source['permission_revision']), manual_handoff=False)
                # ADR 0110 amendment 2026-10-02: a Send no longer hands the
                # member's desktop to the bot. With a desktop open the queue
                # admits the turn beside it when ADR 0047 allows (no browser,
                # input or screen authority), so the workspace is not fenced
                # and rebooted for a turn that never touches the screen; the
                # member hands over explicitly when the bot needs the computer.
                if self.turn_queued is not None:
                    self.turn_queued(source['owner'])
            # The durable turn id is also its eventual dispatch slot. Zero means
            # no generation has been admitted, not authority to name a guest.
            return {'run': message, 'generation': 0, 'message': message}

    def manual_handoff_claim(self, cookie, turn):
        """Bind a just-submitted turn to this login's exact queued desktop slot."""
        from .desktop_handoff_contract import handoff_claim_checked
        source = self.identity(cookie)
        with closing(self.queue(source)) as queue:
            row = queue.turn_record(source['owner'], turn)
            if row is None or row['owner'] != owner_checked(source['owner']):
                raise ProviderDenied('Turn not found.')
            context = json.loads(row['context'])
            if context['session_digest'] != source['session_digest']:
                raise ProviderDenied('Turn not found.')
            desktop = context.get('manual_handoff')
            if row['state'] != 'queued' or desktop is None:
                return None
            current = queue.channel(source['owner'], 'desktop')
            if (current is None or current['generation'] != desktop['generation']
                    or current['slot'] != desktop['slot']):
                return None
            return handoff_claim_checked({
                'owner': source['owner'], 'session_digest': source['session_digest'],
                'turn': turn, 'generation': desktop['generation'],
                'slot': desktop['slot'],
            })

    def history(self, request):
        source = self.identity(request['cookie'])
        history = self.content(request)
        held = self.queued_wait()
        turns = history['turns'] if request['action'] == 'history_page' else history
        messages = [turn['message'] for turn in turns]
        # The page's workspace, states and failures in one read-only transaction.
        with self.read_queue() as queue, queue.read_snapshot():
            workspace = queue.workspace(source['owner'])
            states = queue.states(source['owner'], messages)
            failures = queue.failures(source['owner'], messages)
        stopped = []
        # ADR 0300: a conversation runs one turn at a time, and turns of other conversations run beside it.
        busy = any(state in ('admitted', 'canceling') for state in states.values())
        for turn in turns:
            state = states.get(turn['message'], 'unsubmitted')
            turn['run'] = turn['message'] if turn['message'] in states else None
            turn['state'] = state
            failure = failures.get(turn['message'])
            # A turn the host refused keeps its reason after the page closes it,
            # so the page still offers to send it again.
            if failure is not None and turn.get('outcome') != 'completed':
                from .denials import public
                turn['failure'] = public(failure)
            # A member's Cancel the host could not stop at once
            # left the turn open; once its run is retired it has stopped,
            # so the turn closes as canceled.
            # ADR 0195: an administrator's Stop run closes the same way.
            if (state == 'retired' and turn.get('outcome') == 'incomplete' and failure is not None
                    and failure.get('code') in STOP_CODES):
                stopped.append(turn)
            if state == 'queued':
                # The computer runs one agent turn at a time, so a turn
                # queued behind a running one says that, not that the computer is slow.
                turn['waiting'] = ('desktop' if workspace and workspace['kind'] == 'desktop'
                                   else 'agent' if busy
                                   else 'turn' if workspace and workspace['slot'] is not None else 'computer')
                if held is not None:
                    turn.update(held)
        for turn in stopped:
            try:
                self.content({'action': 'cancel', 'cookie': request['cookie'],
                              'conversation': request['conversation'], 'message': turn['message']})
            except ProviderDenied:
                continue  # A later read closes it.
            turn['outcome'] = 'canceled'
        self.identity(request['cookie'])
        return history

    def room_changes(self, cookie, room):
        """ADR 0133: the room's post count signature; no key, no store read."""
        return self.content({'action': 'room_changes', 'cookie': cookie, 'room': room})['version']

    def changes(self, cookie, conversation, source=None):
        """A signature of everything a history reader would see change: the content
        consumer's per-conversation version (no key release, no audit) and the
        owner's queue rows for this conversation. Cheaper than history by the
        cost of a conversation key release, which every history read pays.

        ``source`` is the identity trusted code resolved for this cookie in the
        same stream tick; without it the cookie is resolved here."""
        if source is None:
            source = self.identity(cookie)
        version = self.content({'action': 'changes', 'cookie': cookie, 'conversation': conversation})['version']
        with self.read_queue() as queue, queue.read_snapshot():  # One transaction per poll, not three.
            workspace = queue.workspace(source['owner'])
            rows = queue.conversation_turns(source['owner'], conversation)
            found = queue.failures(source['owner'], [row['id'] for row in rows])
        failures = tuple((row['id'], found.get(row['id'])) for row in rows)
        held = self.queued_wait()
        return (version, tuple((row['id'], row['state']) for row in rows), failures,
                (workspace['kind'], workspace['slot']) if workspace else None,
                None if held is None else tuple(sorted(held.items())))

    def history_publication_ready(self, cookie, conversation):
        """Check this login's content publication without testing object existence.

        ``changes`` validates the content and key session but deliberately
        does not look up the conversation, so this readiness result cannot tell
        a caller whether a named conversation is missing or belongs to someone
        else.
        """
        self.identity(cookie)
        self.content({'action': 'changes', 'cookie': cookie, 'conversation': conversation})
        self.identity(cookie)
        return True

    def cancel(self, cookie, run, *, strict=False, attempting=None, committed=None, require=None):
        source = self.identity(cookie)
        callbacks = (attempting, committed, require)
        if any(value is not None for value in callbacks) and any(value is None for value in callbacks):
            raise ProviderDenied('Cancellation audit callbacks must be supplied together.')
        with closing(self.queue(source)) as queue:
            state = queue.cancel(source['owner'], run, participant=True, attempting=attempting,
                                 committed=committed)
            if require is not None:
                require()
            row = queue.turn_record(source['owner'], run)
            context = json.loads(row['context'])
        stopped = True
        if state == 'canceling':
            try:
                self.cancel_active(source['owner'], run)
            except ProviderDenied:
                # The cancellation is durable in the queue: a run not yet bound
                # to the host slot is refused at preparation, and a later Cancel
                # stops a bound one. The first click used to answer 404 while a
                # second succeeded (GUI sweep, 2026-10-11). Take control must
                # know the stop failed, so it asks for the strict form.
                if strict:
                    raise
                stopped = False
            else:
                # Only now is the run known to have stopped.
                with closing(self.queue(source)) as queue:
                    queue.confirm_cancellation(source['owner'], run)
        close_retired = False
        if state == 'retired':
            # The host has fenced this dispatch, but an expired model grant may
            # have prevented its final content write. Only a new authenticated
            # user cancellation can close that unfinished history entry here.
            history = self.content({'action': 'history', 'cookie': cookie,
                                    'conversation': context['conversation']})
            turn = next((item for item in history
                         if item['message'] == context['message']), None)
            if turn is None:
                raise ProviderDenied('Turn not found.')
            close_retired = turn['outcome'] == 'incomplete'
        if state == 'canceled' or (state == 'canceling' and stopped) or close_retired:
            self.content({'action': 'cancel', 'cookie': cookie,
                          'conversation': context['conversation'], 'message': context['message']})
        return {'state': state}

    def activity_stop(self, cookie, owner, bot, since):
        """ADR 0195: an authorized administrator stops the running turn of a member's bot
        in their own company, from Activity. The content service checks the stop standing
        and names the one live run that started at ``since``; the queue's owner record
        must be that member of the login's own tenant. The audit sink gets a reservation
        before the cancellation and its exact outcome, also when a step after the
        committed cancellation raises. Application guards."""
        source = self.identity(cookie)
        admin = source['owner']
        target = self.content({'action': 'activity_stop_target', 'cookie': cookie,
                               'owner': owner, 'bot': bot, 'since': since})
        run = target['run']
        identifier(run)
        with closing(self.queue(source)) as queue:
            row = queue.member_turn_record(admin['tenant'], owner, run)
        member = json.loads(row['owner']) if row is not None else None
        if (not isinstance(member, dict) or member.get('tenant') != admin['tenant']
                or member.get('subject') != owner):
            raise ProviderDenied('Run not found.')
        owner_checked(member)
        audit = self.audit_sink
        if audit is None:
            raise ProviderDenied('Audit sink unavailable.')
        record = member_record(admin, 'activity_stop', {'member': owner, 'bot': bot, 'run': run})
        receipt = CancellationAudit(audit, record)
        # The exact outcome so far; the sink takes it once, also when a step raises.
        # A Stop reports the cancellation that it made. A Stop that finds the run
        # already stopping made none: it asks the host again and reports unknown,
        # because that request may end the run; only the Stop that made the
        # cancellation can report succeeded.
        try:
            try:
                with closing(self.administrator_queue(source)) as queue:
                    queue.cancel(member, run, administrator=True,
                                 attempting=receipt.attempting, committed=receipt.committed)
                    receipt.require_committed()
            except Exception as exc:
                if not receipt.effect:
                    raise  # Failed only before the attempt; an unacknowledged commit is unknown.
                # The cancellation committed, then the queue failed (for example while
                # its lock was released); the stop goes on.
                logging.getLogger(__name__).warning(
                    'Administrator stop: queue error after the cancellation: %s', type(exc).__name__)
            except BaseException:
                if receipt.effect:
                    # Committed; the outcome follows what the commit did.
                    if not receipt.effect['changed']:
                        receipt.outcome = 'refused'
                    elif receipt.effect['state'] == 'canceled':
                        receipt.outcome = 'succeeded'
                    else:
                        receipt.outcome = 'unknown'
                raise
            state, changed, names = (receipt.effect[key] for key in ('state', 'changed', 'names'))
            # The reply stopped says that the member sees an administrator's stop, so a
            # Stop answers it only when the administrator's stop is the turn's end.
            if state == 'canceled' and changed:
                # A queued run never started, so the committed cancellation stops it.
                result, receipt.outcome = 'stopped' if names else 'stopping', 'succeeded'
            elif state == 'canceling':
                # Durable in the queue: the host refuses the run at its next check. A
                # Stop of a run that is already stopping asks the host again, as a
                # repeated Cancel does. The reply is stopping until the host stop
                # returns; then the turn's end after the confirmation decides stopped.
                result, receipt.outcome = 'stopping', 'unknown'
                try:
                    self.cancel_active(member, run)
                except Exception as exc:
                    # ADR 0195: a host stop that fails gets stopping.
                    if not isinstance(exc, ProviderDenied):
                        logging.getLogger(__name__).warning(
                            'Administrator stop: host stop failed: %s', type(exc).__name__)
                else:
                    # The host asked the run's slot to stop, or found the slot no longer
                    # bound to the run.
                    if changed:
                        receipt.outcome = 'succeeded'
                    end, confirmed = None, False
                    try:
                        with closing(self.administrator_queue(source)) as queue:
                            # The turn's stored end after this settlement, read in
                            # the same transaction.
                            end = queue.confirm_cancellation(member, run)
                            confirmed = True
                    except Exception as exc:
                        # The run's retirement settles the cancellation instead.
                        logging.getLogger(__name__).warning(
                            'Administrator stop: confirmation failed: %s', type(exc).__name__)
                    # The turn's end after the confirmation decides the reply. When the
                    # confirmation failed, its transaction changed nothing and the end is
                    # not known: the host may have recorded its own report, which the
                    # run's retirement keeps, so the reply stays stopping.
                    stopped = confirmed and end == STOPPED_BY_ADMINISTRATOR
                    if stopped:
                        result = 'stopped'
            else:
                # Nothing changed: the run had ended, or another Cancel ended it.
                result, receipt.outcome = 'finished', 'refused'
        except BaseException:
            try:
                receipt.write()
            except Exception as exc:
                # The original error stays the one that the caller sees.
                logging.getLogger(__name__).warning('Administrator stop: audit outcome failed: %s',
                                                    type(exc).__name__)
            raise
        try:
            receipt.write()
        except Exception as exc:
            # The stop took effect; the sink got no outcome for its reservation (ADR 0103),
            # and the reply does not report a failed stop.
            logging.getLogger(__name__).warning('Administrator stop: audit outcome failed: %s', type(exc).__name__)
        return {'state': result}

    def administrator_queue(self, source):
        """ADR 0195: the queue for an administrator's Stop run. It admits only a
        cancellation, only of a member of the login's own tenant, and only while that
        login is current; it never admits a turn."""
        def eligible(owner, action, context):
            current = self.source.session(source['session_digest'])['payload']
            return (action == 'cancel' and context is None and current['owner'] == source['owner']
                    and isinstance(owner, dict) and owner.get('tenant') == source['owner']['tenant'])
        return WorkspaceAdmission(self.path, records=admission_records(self.controller, self.path), eligible=eligible, generation=self.generation, fenced=self.fenced)

    def active_bot(self, cookie, expected_owner):
        """Return only this login's currently admitted bot run for watch status, as ``{'run', 'conversation'}``.

        The conversation lets the member's page name the agent whose turn Take control stops."""
        from .admission_owner import owner_checked
        source = self.identity(cookie)
        if owner_checked(source['owner']) != owner_checked(expected_owner):
            raise ProviderDenied('Take control owner conflicts.')
        with closing(self.queue(source)) as queue:
            bot = queue.channel(source['owner'], 'bot')
            if bot is None:
                return None
            row = queue.turn_record(source['owner'], bot['slot'])
            if row is None or row['state'] not in ('admitted', 'canceling'):
                return None
            context = json.loads(row['context']) if isinstance(row['context'], str) else row['context']
            return {'run': bot['slot'], 'conversation': context['conversation']}

    def take_control(self, cookie, expected_owner, run):
        """Cancel only the run still holding this owner's bot admission."""
        from .conversations import identifier
        from .admission_owner import owner_checked
        identifier(run)
        source = self.identity(cookie)
        if owner_checked(source['owner']) != owner_checked(expected_owner):
            raise ProviderDenied('Take control owner conflicts.')
        with closing(self.queue(source)) as queue:
            bot = queue.channel(source['owner'], 'bot')
            row = queue.turn_record(source['owner'], run)
            state = row['state'] if row is not None else None
        if bot is None:
            return 'ready' if state == 'retired' else 'absent'
        if bot['slot'] != run or state not in ('admitted', 'canceling'):
            return 'absent'
        record = member_record(source['owner'], 'take_control', {'run': run})
        audit = self.audit_sink
        receipt = CancellationAudit(audit, record)
        try:
            self.cancel(cookie, run, strict=True, attempting=receipt.attempting,
                        committed=receipt.committed, require=receipt.require_committed)
        except BaseException:
            receipt.write()
            raise
        receipt.outcome = 'succeeded'
        receipt.write()
        with closing(self.queue(source)) as queue:
            bot = queue.channel(source['owner'], 'bot')
            row = queue.turn_record(source['owner'], run)
            if bot is None and row is not None and row['state'] == 'retired':
                return 'ready'
            return 'absent' if bot is not None and bot['slot'] != run else 'pending'


TAIL_READ_SECONDS = .25
TAIL_READS_PER_SECOND = 8


# An upload refusal is shown to the member as it is sent. Only these
# known, actionable refusals pass through in plain words; any other cause (a
# path, an errno, a database or service error) is logged and replaced with one
# sentence. The status code and what was stored are unchanged.
UPLOAD_REFUSALS = {
    'Invalid attachment name.': 'That file name can\u2019t be used. Rename the file and try again.',
    'File type not allowed.': UPLOAD_TYPE_REFUSAL,
    'Attachment is empty.': 'That file is empty. Choose a file with content.',
    'Attachment too large.': 'That file is too large to attach.',
    'A room file name is one name of at most 120 printable characters, without a folder.':
        'A room file name is one name of at most 120 printable characters, without a folder.',
    'A file added to a room is at most 10 MB.': 'A file added to a room is at most 10 MB.',
    'A different agent owns this context file. Choose another file name.':
        'A different agent owns this context file. Choose another file name.',
    'The room folder is full (100 MB or 200 files).': 'The room folder is full (100 MB or 200 files). Remove a file first.',
    'Unfinished room uploads exceed the owner or company limit. Finish an upload or retry after it expires.':
        'Too many room uploads are still unfinished. Wait a few minutes, then try again.',
}
def checked_upload_type(name, data, declared):
    """CASA 5.2.1: refuse a file that is not on the fixed list of ``workspaces.upload_types``. An application guard."""
    from .upload_types import allowed
    if not allowed(name, data, declared):
        raise ProviderDenied('File type not allowed.')


ATTACHMENT_REFUSED = 'The file was not attached. Try again; if it keeps failing, ask your company administrator.'
ROOM_FILE_REFUSED = 'The file was not added to the room. Try again; if it keeps failing, ask your company administrator.'


def upload_refusal(exc, fallback):
    """The plain text for one refused upload; the cause itself goes to the log."""
    known = UPLOAD_REFUSALS.get(str(exc)) if isinstance(exc, ProviderDenied) else None
    if known is None:
        logging.getLogger(__name__).warning('Upload refused: %s: %s', type(exc).__name__, str(exc)[:200])
    return known or fallback


# ADR 0178: the streams a page opens; a window holds one, whatever its number of panes.
STREAM_ACTIONS = ('stream', 'stream_page', 'room_stream', 'activity_stream', 'window_stream')
WINDOW_SUBSCRIPTIONS = 6
# One member's open streams on an edge: a few windows and tabs, not the edge's whole bound.
MEMBER_STREAMS = 6
# An upload body that has not arrived in this time ends, so a slow sender holds no memory for long.
UPLOAD_SECONDS = 60
STREAM_LIFETIME_SECONDS = 120
# A stream woken by notices, not a timer, lives longer; each new
# stream pays a full history read. A woken stream ticks at most every WAKE_SPACING.
def login_tag(cookie):
    """' login=<8 hex>' for a refusal log line, or ''. It follows one login
    across lines and is a hash of the login's digest, never the cookie or the digest."""
    if not isinstance(cookie, str) or not cookie or len(cookie) > 4096:
        return ''
    digest = hashlib.sha256(cookie.encode()).hexdigest()
    return ' login=' + hashlib.sha256(b'chat-refusal-log:' + digest.encode()).hexdigest()[:8]


PUSHED_STREAM_LIFETIME_SECONDS = 900
WAKE_SPACING = .25


class _ResumeTokenCodec:
    """Sign and validate bounded stream resume tokens per edge process."""

    def __init__(self):
        self._secret = secrets.token_bytes(32)

    def encode(self, owner, values, signature):
        if owner is None or not isinstance(signature, tuple):
            return None
        body = json.dumps(
            [owner['tenant'], owner['subject'], values, signature],
            sort_keys=True,
            separators=(',', ':'),
            default=str,
        )
        return base64.urlsafe_b64encode(hmac.digest(self._secret, body.encode(), 'sha256')[:18]).decode()

    @staticmethod
    def checked(since):
        if since is not None and (type(since) is not str or not re.fullmatch('[A-Za-z0-9_-]{24}', since)):
            raise ValueError('Invalid stream resume token.')
        return since


class _TailReadLimiter:
    """Edge-wide token bucket bounding in-flight tail reads per second.

    It reads TAIL_READS_PER_SECOND at each take, as the former closure did."""

    def __init__(self):
        self._tokens = 0.0
        self._at = None

    def take(self):
        now, rate = asyncio.get_running_loop().time(), float(TAIL_READS_PER_SECOND)
        last = self._at
        tokens = rate if last is None else min(rate, self._tokens + (now - last) * rate)
        self._at = now
        if tokens < 1:
            self._tokens = tokens
            return False
        self._tokens = tokens - 1
        return True


class _StreamReads:
    """Keep a stream's reservation until its synchronous reads finish."""

    def __init__(self):
        self.pending = set()

    async def call(self, function, *args, **kwargs):
        task = asyncio.create_task(database_task(function, *args, **kwargs))
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)
        # Cancelling an HTTP handler cannot stop its running thread.
        return await asyncio.shield(task)


class _StreamEnded(Exception):
    pass


def mount_chat(app, coordinator, origin, cookie_name='sessionid', max_streams=8, idle_poll_seconds=3., read_bound_seconds=30.,
               in_flight_read_seconds=1., manual_handoff=None, attachments=None, max_member_streams=MEMBER_STREAMS,
               typing_warmup=None, wake_listener=None, speech=None, speech_stream=None):
    """Mount before the shell proxy; every operation requires published CSRF.

    ``max_streams`` bounds the open history streams of the whole edge: a
    single-owner world keeps the default eight; a world serving many owners
    passes room for each signed-in page, or the pages past the bound never
    see a turn progress and retry into the control plane instead (twenty
    owners at one instant, exit audit row 20, 2026-09-14).

    ``wake_listener`` returns a connection that listens for runtime change
    notices. While it is connected, an idle stream checks the login
    at each tick but reads only after a notice for its member or room.

    ``speech`` sends one part of a reply's speech text to the web application's provider voice route (ADR 0305
    slice 2, ``scripts/desktop_edge.speech_sender``) and answers its status, content type and body; None serves no
    provider voice."""
    if type(max_streams) is not int or max_streams < 1:
        raise ValueError('max_streams must be a positive integer')
    if type(max_member_streams) is not int or max_member_streams < 1:
        raise ValueError('max_member_streams must be a positive integer')
    if manual_handoff is not None and not callable(manual_handoff):
        raise ValueError('Invalid manual desktop handoff.')
    if speech is not None and not callable(speech):
        raise ValueError('Invalid speech sender.')
    if speech_stream is not None and (not isinstance(speech_stream, dict)
                                      or not callable(speech_stream.get('start'))
                                      or not callable(speech_stream.get('finish'))):
        raise ValueError('Invalid speech stream opener.')
    # The idle signature poll and the bound on a missed signal (2026-09-14
    # values); a qualification may set the earlier 0.5 s and 10 s to load the
    # content service as twenty idle pages once did (ADR 0056 acceptance).
    if not (0.1 <= float(idle_poll_seconds) <= 60 and 1 <= float(read_bound_seconds) <= 600):
        raise ValueError('idle_poll_seconds and read_bound_seconds out of range')
    idle_poll_seconds, read_bound_seconds = float(idle_poll_seconds), float(read_bound_seconds)
    hub = WakeHub() if wake_listener is not None else None
    # docs/editions.md (amendment of 2026-11-26): the extension's chat actions, or none in the open edition. An entry
    # with request shapes is an edge action; an entry with file shapes is a file read of /chat/files.
    from .extensions import registry
    extension_entries = registry('chat_actions').entries()
    extension_actions = {entry['name']: entry for entry in extension_entries if entry['schema']}
    extension_files = tuple(entry for entry in extension_entries if entry.get('file_schema'))
    resume_codec = _ResumeTokenCodec()
    resume_token = resume_codec.encode
    resume_checked = resume_codec.checked
    streams, member_streams = 0, {}
    # Tail reads (the newest two turns) while a turn is in flight, shared by
    # every stream of this edge. Each read still releases the conversation key
    # from the key source, about 60 ms of the serial content service (chat UI
    # performance review, 2026-10-09), so the edge as a whole takes at most
    # TAIL_READS_PER_SECOND; a stream refused a token keeps the one-second
    # full-page pace.
    take_tail_read = _TailReadLimiter().take
    origins = allowed_origins(origin)
    from .rate_limit import TokenBuckets
    from .typing_warmup_contract import WARMUP_SECONDS, WARMUP_STATES
    warmup_limits = TokenBuckets(1 / WARMUP_SECONDS, 1)
    StreamReads = _StreamReads

    def release_stream(member):
        nonlocal streams
        streams -= 1
        member_streams[member] -= 1
        if not member_streams[member]:
            del member_streams[member]

    def refused(request, reason, detail=''):
        # Each refusal logs one line with its closed reason, so a
        # 403 that a page keeps getting is explainable. Never the cookie, a
        # token or the body; the answer itself stays the same plain 403.
        logging.getLogger(__name__).warning('Chat refused: path=%s status=403 reason=%s%s',
                                            request.path[:80], reason, detail)
        return web.HTTPForbidden()

    async def authenticate(request, reads=None):
        origin = request.headers.get('Origin')
        if origin not in origins:
            raise refused(request, 'origin', f' origin={(origin or "")[:80]!r}')
        if request.query_string:
            raise refused(request, 'query')
        cookie = request.cookies.get(cookie_name)
        try:
            call = database_task if reads is None else reads.call
            source = await call(coordinator.identity, cookie)
            csrf, sent = source.get('csrf'), request.headers.get('X-CSRFToken', '')
            if type(csrf) is not str or not csrf:
                reason = 'csrf-unpublished'
            elif not hmac.compare_digest(sent, csrf):
                # Not the login's published token: none sent, or another one,
                # such as a stale page's or one from another login.
                reason = 'csrf-missing' if not sent else 'csrf-mismatch'
            else:
                return cookie, source
        except (ProviderDenied, OSError, ValueError) as exc:
            # No published login for this cookie: none sent, not yet or no
            # longer published, or a lapsed authority document. The host
            # service and action that refused, and a tag that follows one
            # login across lines (a hash of its digest), say which and for how long.
            diagnostic = getattr(exc, 'diagnostic', None)
            host = {'service': getattr(exc, 'rpc_service', None), 'action': getattr(exc, 'rpc_action', None),
                    'phase': getattr(exc, 'rpc_phase', None), 'class': getattr(exc, 'rpc_error_class', None),
                    'code': diagnostic.get('code') if isinstance(diagnostic, dict) else None}
            retry = isinstance(exc, FreshnessUnavailable) or getattr(exc, 'retryable', False) is True
            raise refused(request, 'login', f' error={type(exc).__name__}: {str(exc)[:160]!r}'
                          + ''.join(f' {name}={str(value)[:64]}' for name, value in host.items() if value is not None)
                          + f' retry={retry}' + login_tag(cookie)) from None
        raise refused(request, reason, login_tag(cookie))

    async def body(request, fields):
        if request.content_type != 'application/json':
            raise web.HTTPBadRequest()
        try:
            raw = await read_body(request.content, 65536)
            if len(raw) > 65536:
                raise web.HTTPRequestEntityTooLarge(max_size=65536, actual_size=len(raw))
            value = json.loads(raw)
        except (ValueError, UnicodeError):
            raise web.HTTPBadRequest() from None
        if not isinstance(value, dict) or set(value) not in fields:
            raise web.HTTPBadRequest()
        return value

    # ADR 0178: each update a page follows is a poller with its own pace. A
    # stream runs one poller, as the page asked before; a window stream runs
    # several, so a window holds one stream whatever its number of panes.
    StreamEnded = _StreamEnded

    def in_flight(turns):
        if isinstance(turns, dict):
            turns = turns['turns']
        return isinstance(turns, list) and any(
            isinstance(turn, dict) and turn.get('state') in ('queued', 'admitted', 'canceling') for turn in turns)

    class ConversationPoller:
        """A conversation's history. The signature poll is cheap for one page and
        a serial host service's whole second for forty of them: twenty pages at half
        a second starved every submit behind them (exit audit row 20, 2026-09-14).
        A page polls fast only while its conversation has a turn in flight; idle
        pages poll every ``idle_poll_seconds``."""
        repeat = False
        capability = 'stream_page'
        key = owner = resume = None
        pending = False

        def __init__(self, cookie, conversation, limit=None, *, reads, since=None):
            self.reads, self.since = reads, resume_checked(since)
            self.cookie, self.conversation, self.paged = cookie, conversation, limit is not None
            self.reader = coordinator.gateway.history_page if self.paged else coordinator.gateway.history
            self.values = ({'conversation': conversation, 'before': None, 'limit': limit} if self.paged
                           else {'conversation': conversation})
            self.interval, self.index, self.first = TAIL_READ_SECONDS, -1, None
            self.signature, self.last_read, self.last_tail = None, 0., -TAIL_READ_SECONDS

        def token(self, signature):
            # Only a paged stream takes a resume token; the full stream keeps its frames.
            return resume_token(self.owner, self.values, signature) if self.paged else None

        async def open(self):
            # The signature first: a read after it shows at least that state.
            try:
                self.signature = await self.reads.call(coordinator.changes, self.cookie, self.conversation)
            except (ProviderDenied, OSError, ValueError, sqlite3.Error, TimeoutError):
                self.signature = object()
            token = self.token(self.signature)
            if token is not None and self.since is not None and hmac.compare_digest(token, self.since):
                # The page holds this state already: a reconnect costs no history read.
                self.active = any(state in ('queued', 'admitted', 'canceling') for _, state in self.signature[1])
                return
            # Fetch before preparing so missing/foreign objects have the same
            # response. Each subsequent snapshot rechecks authority.
            self.first = await self.reads.call(self.reader, self.cookie, **self.values)
            self.active = in_flight(self.first)
            self.resume = token

        async def tick(self, tick_source, elapsed, quiet=False):
            self.index += 1
            if self.index == 0:
                # open read the signature just before its history read, or the
                # page proved it holds that state.
                result, self.first = self.first, None
                self.last_read = elapsed
                self.interval = TAIL_READ_SECONDS if self.active else idle_poll_seconds
                return result
            if quiet:
                # No notice since the last read and no turn in flight.
                return None
            # Every history read releases the conversation key from its key source,
            # about a second of the single-threaded content service; poll the
            # cheap change signature instead and read only when it moved, or
            # every thirty seconds as a bound on any missed signal. Twenty
            # idle pages at ten seconds wanted two reads a second and starved
            # every submit behind them (exit audit row 20, 2026-09-14).
            # A signature the host cannot answer is not the end of the
            # stream: history is authoritative and decides that below.
            try:
                # The identity this tick's authenticate resolved: one
                # login lookup per tick, and revocation still ends the
                # stream at the next tick.
                current = await self.reads.call(coordinator.changes, self.cookie, self.conversation, tick_source)
            except (ProviderDenied, OSError, ValueError, sqlite3.Error, TimeoutError):
                current = object()
            # While a turn is in flight the signature moves with every
            # appended chunk and each read releases the conversation key
            # again (about fifteen of a mail turn's forty resolutions,
            # 2026-09-21): reads are spaced at least ``in_flight_read_seconds``
            # apart, and the next poll after that catches up.
            if (self.paged and self.active and current != self.signature
                    and elapsed - self.last_tail >= TAIL_READ_SECONDS and take_tail_read()):
                # The answer as it is written: only the newest turns,
                # which the page merges by message. If the in-flight
                # turn is not among them, the full page follows.
                result = await self.reads.call(self.reader, self.cookie, **{**self.values, 'limit': 2})
                if in_flight(result):
                    self.signature, self.last_tail = current, elapsed
                else:
                    result = await self.reads.call(self.reader, self.cookie, **self.values)
                    self.signature, self.last_read = current, elapsed
                    self.resume = self.token(current)
            elif (current != self.signature and elapsed - self.last_read >= in_flight_read_seconds) \
                    or elapsed - self.last_read >= read_bound_seconds:
                result = await self.reads.call(self.reader, self.cookie, **self.values)
                self.signature, self.last_read = current, elapsed
                self.resume = self.token(current)
            else:
                result = None
            # A change seen inside the read spacing is read at the next tick.
            self.pending = current != self.signature
            if result is not None:
                self.active = in_flight(result)
                self.interval = TAIL_READ_SECONDS if self.active else idle_poll_seconds
            elif self.pending:
                self.interval = TAIL_READ_SECONDS
            return result

    class ActivityPoller:
        """ADR 0178: the company activity view. A lost standing ends it; a running
        bot is re-read every half second, an idle company every three."""
        repeat = True
        capability = 'activity_stream'
        key = resume = None
        active = pending = False

        def __init__(self, cookie, *, reads):
            self.reads = reads
            self.cookie, self.interval, self.result = cookie, .5, None

        async def open(self):
            self.result = await self.reads.call(coordinator.activity_state, self.cookie)

        async def tick(self, tick_source, elapsed, quiet=False):
            result, self.result = self.result, None
            if result is None:
                try:
                    # The identity this tick's authenticate resolved: the read makes
                    # no login lookup before it, only its own check after.
                    result = await self.reads.call(coordinator.activity_state, self.cookie, None, tick_source)
                except ProviderDenied:
                    raise StreamEnded() from None
                except (OSError, ValueError, sqlite3.Error, TimeoutError):
                    result = None
            busy = result is not None and any(bot.get('state') == 'running' for bot in result.get('bots', ()))
            self.interval = .5 if busy else 3.
            return result

    class RoomPoller:
        """ADR 0133: a room thread, re-read when its change signature moves."""
        repeat = False
        capability = 'room_stream'
        key = resume = None
        active = pending = False

        def __init__(self, cookie, room, *, reads):
            self.reads = reads
            self.cookie, self.room, self.interval = cookie, room, 1.5
            self.reader, self.result, self.last_read = coordinator.gateway.room_history, None, 0.

        async def open(self):
            self.signature = await self.reads.call(coordinator.room_changes, self.cookie, self.room)
            self.result = await self.reads.call(self.reader, self.cookie, self.room)

        async def tick(self, tick_source, elapsed, quiet=False):
            result, self.result = self.result, None
            if result is None and not quiet:
                try:
                    current = await self.reads.call(coordinator.room_changes, self.cookie, self.room)
                except (ProviderDenied, OSError, ValueError, sqlite3.Error, TimeoutError):
                    current = object()
                if current != self.signature or elapsed - self.last_read >= read_bound_seconds:
                    result = await self.reads.call(self.reader, self.cookie, self.room)
                    self.signature, self.last_read = current, elapsed
            return result

    def window_pollers(cookie, subscriptions, reads):
        """ADR 0178: a window's subscriptions, a closed shape: up to six, each a
        conversation (with an optional page limit), a room, or the activity view."""
        from .history_paging import history_window
        if type(subscriptions) is not list or not 1 <= len(subscriptions) <= WINDOW_SUBSCRIPTIONS:
            raise web.HTTPBadRequest()
        pollers = {}
        try:
            for item in subscriptions:
                if type(item) is dict and set(item) in ({'conversation'}, {'conversation', 'limit'},
                                                         {'conversation', 'limit', 'since'}):
                    identifier(item['conversation'])
                    if 'limit' in item:
                        history_window(None, item['limit'])
                    key, poller = 'conversation:' + item['conversation'], ConversationPoller(
                        cookie, item['conversation'], item.get('limit'), reads=reads, since=item.get('since'))
                elif type(item) is dict and set(item) == {'room'}:
                    identifier(item['room'])
                    key, poller = 'room:' + item['room'], RoomPoller(cookie, item['room'], reads=reads)
                elif item == {'activity': True}:
                    key, poller = 'activity', ActivityPoller(cookie, reads=reads)
                else:
                    raise ValueError('Invalid subscription.')
                if key in pollers:
                    raise ValueError('Duplicate subscription.')
                pollers[key] = poller
        except (ProviderDenied, ValueError, TypeError):
            raise web.HTTPBadRequest() from None
        return pollers

    def stream_lifetime(pollers):
        return (PUSHED_STREAM_LIFETIME_SECONDS if hub is not None and hub.healthy
                and all(poller.key is not None for poller in pollers.values()) else STREAM_LIFETIME_SECONDS)

    async def run_stream(request, pollers, response, keyed, reads, lifetime):
        """Tick each due poller after one login check, write what changed, and
        sleep until the next poller is due or a notice wakes it. Unkeyed, one
        poller writes the frames its page has always read; keyed, each frame
        names its subscription, and one subscription that ends does not end the
        others.

        A stream that follows notices also tells its page whether they arrive
        (``: push``, or ``: poll`` when the listener is lost) and when one names
        its member (``: changed``), so the page's own polls can wait.
        ADR 0225 adds the control-plane topics: ``: push account`` while the
        publisher's heartbeat arrives, and ``: account <topic> <scope>``."""
        owner = next(iter(pollers.values())).owner
        member, accounts = owner_key(owner), account_keys(owner)
        follow = (hub.follow({member} | set(accounts) | {poller.key for poller in pollers.values() if poller.key is not None})
                  if hub is not None else None)
        try:
            return await stream_ticks(request, pollers, response, keyed, reads, lifetime, follow, member, accounts)
        finally:
            if follow is not None:
                hub.leave(follow)

    async def stream_ticks(request, pollers, response, keyed, reads, lifetime, follow, member, accounts):
        due, previous, elapsed, pushing, pushing_account = {key: 0. for key in pollers}, {}, 0., False, False
        while elapsed < lifetime:
            try:
                _, tick_source = await authenticate(request, reads)
            except web.HTTPForbidden:
                return response
            frames, ticked = [], set()
            fired = follow.take() if follow is not None else set()
            # A stream that opens after a dropped one says what changed in the
            # gap, so a reconnect costs the page no read.
            if not elapsed and follow is not None and hub.healthy:
                fired |= {key for key in follow.keys if hub.changed_recently(key)}
            if (follow is not None and hub.healthy) != pushing:
                pushing = not pushing
                frames.append(b': push\n\n' if pushing else b': poll\n\n')
            if (follow is not None and hub.control_live()) != pushing_account:
                pushing_account = not pushing_account
                frames.append(b': push account\n\n' if pushing_account else b': poll account\n\n')
            if member in fired:
                frames.append(b': changed\n\n')
            # One comment a topic, with its nearest scope: a member notice reads at
            # once. Every scope at once is a wake of every key: spread it.
            scopes = {}
            for topic, scope in (accounts[key] for key in fired if key in accounts):
                scopes.setdefault(topic, set()).add(scope)
            for topic, found in sorted(scopes.items()):
                scope = 'platform' if len(found) == 3 else min(found, key=('member', 'company', 'platform').index)
                frames.append(f': account {topic} {scope}\n\n'.encode())
            for key, poller in list(pollers.items()):
                if due[key] > elapsed + 1e-6 and poller.key not in fired:
                    continue
                # With the listener connected, a poller of an idle
                # page reads nothing until a notice names its member or room.
                quiet = (follow is not None and hub.healthy and poller.key is not None
                         and poller.key not in fired and not poller.active and not poller.pending)
                try:
                    result = await poller.tick(tick_source, elapsed, quiet)
                except StreamEnded:
                    if not keyed:
                        return response
                    result = StreamEnded
                except (ProviderDenied, OSError, ValueError, sqlite3.Error, TimeoutError):
                    if not keyed:
                        raise
                    result = StreamEnded
                if result is StreamEnded:
                    del pollers[key], due[key]
                    frames.append(('data: {"key":' + json.dumps(key) + ',"ended":true}\n\n').encode())
                    continue
                due[key] = elapsed + poller.interval
                ticked.add(key)
                if not keyed:
                    if poller.repeat:
                        frames.append(('data: ' + json.dumps(result, separators=(',', ':')) + '\n\n').encode()
                                      if result is not None else b': unavailable\n\n')
                        continue
                    encoded = json.dumps(result, separators=(',', ':')) if result is not None else previous.get(key)
                    frames.append(('data: ' + encoded + '\n\n').encode() if encoded != previous.get(key)
                                  else b': current\n\n')
                    previous[key] = encoded
                elif result is not None:
                    encoded = json.dumps(result, separators=(',', ':'))
                    if encoded != previous.get(key):
                        frames.append(('data: {"key":' + json.dumps(key) + ',"data":' + encoded + '}\n\n').encode())
                        previous[key] = encoded
                if poller.resume is not None:
                    # After the frame it describes; a page that cannot use it ignores a comment.
                    frames.append((': since ' + (key + ' ' if keyed else '') + poller.resume + '\n\n').encode())
                    poller.resume = None
            await asyncio.wait_for(response.write(b''.join(frames) or b': current\n\n'), 2)
            if not pollers:
                return response
            # A poller that just ticked waits its own interval exactly.
            interval = min(pollers[key].interval if key in ticked else due[key] - elapsed for key in pollers)
            if follow is None:
                await asyncio.sleep(interval)
                elapsed += interval
                continue
            started = asyncio.get_running_loop().time()
            try:
                await asyncio.wait_for(follow.event.wait(), interval)
            except TimeoutError:
                elapsed += interval
                continue
            waited = asyncio.get_running_loop().time() - started
            if waited < WAKE_SPACING:
                await asyncio.sleep(WAKE_SPACING - waited)
                waited = WAKE_SPACING
            elapsed += waited
        return response

    async def handle(request):
        nonlocal streams
        cookie, source = await authenticate(request)
        action = request.match_info['action']
        schemas = {'warmup': (set(),), 'create': (set(), {'bot'}, {'previous'}, {'bot', 'previous'}), 'submit': ({'conversation', 'request', 'text'}, {'conversation', 'request', 'text', 'attachments'},
                              {'conversation', 'request', 'text', 'spoken'},
                              {'conversation', 'request', 'text', 'attachments', 'spoken'}),
                   'history': ({'conversation'},),
                   'history_page': ({'conversation', 'before', 'limit'},), 'shown_versions': ({'conversation', 'path'},),
                   'conversation_files': ({'conversation'},),
                   'stream_page': ({'conversation', 'limit'}, {'conversation', 'limit', 'since'}), 'cancel': ({'run'},), 'stream': ({'conversation'},),
                   'feedback': ({'conversation', 'message', 'rating', 'comment'},),
                   'rename': ({'conversation', 'title'},),
                   'past_conversations': ({'bot'}, {'bot', 'before'}), 'reopen_conversation': ({'conversation'},),
                   'conversation_search': ({'query'}, {'query', 'cursor'}),
                   'schedules': ({'conversation'},), 'schedule_cancel': ({'conversation', 'schedule'},),
                   'schedule_pause': ({'conversation', 'schedule', 'paused'},),
                   'schedule_preview': ({'conversation', 'schedule', 'spec', 'timezone'},),
                   'schedule_edit': ({'conversation', 'schedule', 'revision', 'spec', 'timezone'},),
                   'schedule_room': ({'conversation', 'schedule', 'decision'}, {'conversation', 'schedule', 'decision', 'digest'}),
                   # ADR 0052: the owner's bots and the bot a conversation runs under.
                   'bots': (set(),), 'assistant_calls': (set(),), 'assistant_result': ({'answer'},),
                   'assistant_unavailable': ({'call'},), 'conversations': (set(), {'before'}, {'bot'}, {'before', 'bot'}), 'active': (set(),),
                   'ensure': (set(), {'bot'}), 'bot_create': ({'name', 'instructions'}, {'name', 'instructions', 'icon'}),
                   'bot_update': ({'bot', 'name', 'instructions'}, {'bot', 'name', 'instructions', 'icon'}), 'bot_delete': ({'bot'},),
                   'bot_catalog_skills': ({'bot', 'on'},), 'bot_own_browser': ({'bot', 'on'},),
                   'bot_proposal': ({'proposal'},), 'bot_proposal_decide': ({'proposal', 'decision'},),
                   'bot_share': ({'bot', 'subject'},), 'bot_unshare': ({'bot', 'subject'},),
                   'run_usage': ({'runs'},), 'rooms': (set(),), 'room_reviews': (set(),), 'room_history': ({'room'}, {'room', 'limit'}),
                   'room_post': ({'room', 'request', 'text'}, {'room', 'request', 'text', 'ask'}, {'room', 'request', 'text', 'asks'},
                                 {'room', 'request', 'text', 'ask', 'quote'}, {'room', 'request', 'text', 'asks', 'quote'}), 'room_stream': ({'room'},),
                   'room_consent': ({'room', 'turn', 'decision'},),
                   'room_routine': ({'room', 'routine', 'decision'},),
                   'room_share_preview': ({'room', 'conversation', 'message'},),
                   'room_share': ({'room', 'conversation', 'message', 'request', 'digest'},),
                   'room_folder': ({'room'},),
                   'room_context': ({'room', 'room_bot', 'notes'},),
                   'room_context_file_remove': ({'room', 'room_bot', 'name'},),
                   'conversation_bot': ({'conversation'},),
                   'skills': ({'conversation'},), 'skill_detach': ({'conversation', 'name'},),
                   'skill_remind': ({'conversation', 'request', 'name'},), 'company_skills': (set(),),
                   'bot_skills': ({'bot'},), 'bot_skill_select': ({'bot', 'conversation', 'name'},),
                   'bot_skill_remove': ({'bot', 'name'},),
                   'bot_skill_catalog_select': ({'bot', 'scope', 'catalog_id', 'revision'},
                                                {'bot', 'scope', 'catalog_id', 'revision', 'replace'}),
                   'bot_skill_catalog_remove': ({'bot', 'name'},),
                   'bot_personal_skills': ({'bot'},), 'bot_personal_select': ({'bot', 'name', 'description'},),
                   'bot_personal_remove': ({'bot', 'name'},), 'personal_skill_forget': ({'name'},),
                   'skill_personal_attach': ({'conversation', 'name', 'description'},),
                   'skill_personal_detach': ({'conversation', 'name'},),
                   'skill_install_request': ({'conversation', 'request', 'identifier'},),
                   'learn': ({'conversation', 'request', 'topic'},), 'learn_draft': ({'conversation', 'draft'},),
                   'learn_draft_close': ({'conversation', 'draft'},),
                   'activity_state': (set(), {'range'}),
                   'activity_ack': ({'owner', 'bot', 'at'},), 'activity_stream': (set(),),
                   'activity_stop': ({'owner', 'bot', 'since'},),
                   'window_stream': ({'subscriptions'},)}
        # docs/editions.md: an extension's action has its schema from its entry; the open edition has none. An open
        # action keeps its own schema.
        extension = None if action in schemas else extension_actions.get(action)
        if action not in schemas and extension is None:
            raise web.HTTPNotFound()
        values = await body(request, extension['schema'] if extension is not None else schemas[action])
        headers = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}
        reserved, reads, admitted = None, None, False
        try:
            await database_task(coordinator.admit, source,
                                extension['capability'] if extension is not None else ADMISSION_CAPABILITIES[action])
            admitted = True
            if extension is not None:
                result = await database_task(extension['handler'], coordinator, source, cookie, values)
                return web.json_response(result, headers=headers)
            if action == 'warmup':
                member = tuple(source['owner'][key] for key in ('tenant', 'subject', 'workspace'))
                if typing_warmup is None or not warmup_limits.take(member):
                    return web.json_response({'state': 'skipped'}, headers=headers)
                state = await database_task(audited_call, coordinator.audit_sink,
                    source, action, values, lambda: typing_warmup(source))
                if type(state) is not str or state not in WARMUP_STATES:
                    raise ProviderDenied('Invalid warm-up result.')
                return web.json_response({'state': state}, headers=headers)
            if action in STREAM_ACTIONS:
                reads = StreamReads()
                if action == 'window_stream':
                    pollers = window_pollers(cookie, values['subscriptions'], reads)
                    for capability in sorted({poller.capability for poller in pollers.values()}):
                        await database_task(coordinator.admit, source, ADMISSION_CAPABILITIES[capability])
                else:
                    try:
                        resume_checked(values.get('since'))
                    except ValueError:
                        raise web.HTTPBadRequest(headers=headers) from None
                    pollers = {action: ConversationPoller(cookie, values['conversation'], values.get('limit'), reads=reads,
                                                          since=values.get('since'))
                               if action in ('stream', 'stream_page') else RoomPoller(cookie, values['room'], reads=reads)
                               if action == 'room_stream' else ActivityPoller(cookie, reads=reads)}
                # ADR 0178: the bound is per member as well as per edge, so one
                # member's windows cannot take every stream of the edge.
                member = (source['owner']['tenant'], source['owner']['subject'])
                if streams >= max_streams or member_streams.get(member, 0) >= max_member_streams:
                    raise web.HTTPServiceUnavailable(headers=headers)
                streams += 1
                member_streams[member] = member_streams.get(member, 0) + 1
                reserved = member
                for poller in pollers.values():
                    poller.owner = source['owner']
                    poller.key = (owner_key(source['owner']) if isinstance(poller, ConversationPoller)
                                  else room_key(source['owner']['tenant'], poller.room) if isinstance(poller, RoomPoller)
                                  else None)
                seconds = stream_lifetime(pollers)
                lifetime = asyncio.timeout(seconds)
                try:
                    async with lifetime:
                        for poller in pollers.values():
                            await poller.open()
                        response = web.StreamResponse(headers={**headers, 'Content-Type': 'text/event-stream'})
                        await response.prepare(request)
                        return await run_stream(request, pollers, response, keyed=action == 'window_stream', reads=reads,
                                                lifetime=seconds)
                except TimeoutError:
                    if not lifetime.expired():
                        raise
                    if 'response' in locals() and response.prepared:
                        return response
                    raise web.HTTPServiceUnavailable(headers={**headers, 'Retry-After': '1'}) from None
            if action == 'submit' and 'attachments' in values:
                # ADR 0141: the identifiers become the member's own records, or nothing.
                if attachments is None:
                    raise web.HTTPNotFound(headers=headers)
                values = {**values, 'attachments': await database_task(lambda: attachments.describe(
                    source['owner']['subject'], values['attachments'], sending=True))}
            if action == 'bots':
                # ADR 0209 phase 2: the assistant kinds the control plane published for
                # this member; the content service creates each assistant bot once.
                values = {**values, 'assistants': await database_task(coordinator.assistant_kinds, source['owner'])}
            result = await database_task(
                audited_call, coordinator.audit_sink, source, action, values,
                lambda: getattr(coordinator.gateway, action)(cookie, **values))
            if action == 'submit' and values.get('attachments'):
                # Sent: the files now live as long as the turn (ADR 0141).
                await database_task(attachments.mark_sent, source['owner']['subject'],
                                        [item['id'] for item in values['attachments']])
            if action == 'submit' and manual_handoff is not None:
                claim = await database_task(
                    coordinator.manual_handoff_claim, cookie, result['run'])
                if claim is not None:
                    try:
                        outcome = await manual_handoff(claim)
                    except (ProviderDenied, OSError, TimeoutError):
                        outcome = 'pending'
                    if outcome not in ('retired', 'absent', 'pending'):
                        raise ProviderDenied('Invalid desktop handoff outcome.')
                    result = {**result, 'handoff': outcome}
            return web.json_response(result, headers=headers)
        except (ProviderDenied, OSError, ValueError, sqlite3.Error, TimeoutError) as exc:
            if action in STREAM_ACTIONS and 'response' in locals() and response.prepared:
                return response  # Never send an error body or stale cached text.
            if isinstance(exc, FreshnessUnavailable) or getattr(exc, 'retryable', False) is True:
                # A lapse of published freshness (a restriction barrier, a slow
                # publisher cycle), not a judgement on the request: the page
                # retries. A submit refused this way was stored as 'saved, but
                # not queued' and sat until a person clicked (2026-09-18).
                raise web.HTTPServiceUnavailable(headers={**headers, 'Retry-After': '1'}) from None
            if admitted and action in ('history', 'history_page'):
                # A history read that served content proves publication, so the
                # readiness probe runs only after a refusal. It describes
                # only the caller's publication, never the named conversation,
                # whose missing and foreign cases stay the same 404.
                try:
                    await database_task(
                        coordinator.history_publication_ready, cookie, values['conversation'])
                except (ProviderDenied, OSError, ValueError, sqlite3.Error, TimeoutError):
                    raise web.HTTPServiceUnavailable(headers={**headers, 'Retry-After': '1'}) from None
            raise web.HTTPNotFound(headers=headers) from None
        finally:
            if reserved is not None:
                if reads.pending:
                    # End the response now, but retain capacity for unfinished reads.
                    asyncio.gather(*tuple(reads.pending), return_exceptions=True).add_done_callback(
                        lambda done, member=reserved: release_stream(member))
                else:
                    release_stream(reserved)

    # One upload at a time per member, in this web process that every company shares. Each holds its
    # body and its sealed copy in memory, so a member with many parallel uploads held gigabytes.
    uploading = set()

    @asynccontextmanager
    async def one_upload(request, source, limit, headers):
        member = (source['owner']['tenant'], source['owner']['subject'])
        if member in uploading:
            raise web.HTTPTooManyRequests(headers={**headers, 'Retry-After': '1'},
                                          text='Another upload of yours is in progress. Try again when it ends.')
        if request.content_length is not None and request.content_length > limit:
            raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=request.content_length, headers=headers)
        uploading.add(member)
        try:
            yield
        finally:
            uploading.discard(member)

    async def upload_body(request, limit, headers):
        """The request body, refused over `limit` or when it takes more than UPLOAD_SECONDS."""
        data = bytearray()
        try:
            async with asyncio.timeout(UPLOAD_SECONDS):
                async for chunk in request.content.iter_chunked(65536):
                    data += chunk
                    if len(data) > limit:
                        raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=len(data), headers=headers)
        except TimeoutError:
            raise web.HTTPRequestTimeout(headers=headers, text='The upload took too long.') from None
        return bytes(data)

    async def upload(request):
        """ADR 0141: one attached file, streamed under the member's own login
        into the edge's spool; the answer is the record the message carries."""
        headers = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}
        if attachments is None:
            raise web.HTTPNotFound(headers=headers)
        cookie, source = await authenticate(request)
        from urllib.parse import unquote
        from .chat_attachments import ATTACHMENT_LIMIT
        name = unquote(request.headers.get('X-Attachment-Name', ''))
        async with one_upload(request, source, ATTACHMENT_LIMIT, headers):
            data = await upload_body(request, ATTACHMENT_LIMIT, headers)
            try:
                from .chat_attachments import display_name
                checked_upload_type(display_name(name), data, request.content_type)
                record = await database_task(
                    audited_call, coordinator.audit_sink, source, 'attachment_upload', {'name': name},
                    lambda: attachments.store(
                        source['owner']['tenant'], source['owner']['subject'], name, data,
                        lambda record, key: coordinator.gateway.attachment_wrap(
                            cookie, record['id'], key, record['size'], record['sha256'])))
            except (ProviderDenied, OSError, ValueError) as exc:
                raise web.HTTPBadRequest(headers=headers, text=upload_refusal(exc, ATTACHMENT_REFUSED)) from None
        return web.json_response(record, headers=headers)
    async def room_file_upload(request):
        """ADR 0133, 2026-10-10: a file a bot's owner gives their bot for one
        room; it joins the room folder, where every current member sees it."""
        headers = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}
        cookie, source = await authenticate(request)
        from urllib.parse import unquote
        from .room_store import FILE_LIMIT
        room, room_bot = request.headers.get('X-Room', ''), request.headers.get('X-Room-Bot', '')
        name = unquote(request.headers.get('X-File-Name', ''))
        values = {'room': room, 'room_bot': room_bot, 'name': name}
        async with one_upload(request, source, FILE_LIMIT, headers):
            data = await upload_body(request, FILE_LIMIT, headers)
            try:
                checked_upload_type(name, data, request.content_type)
                await database_task(coordinator.admit, source, ADMISSION_CAPABILITIES['room_context_file'])
                result = await database_task(
                    audited_call, coordinator.audit_sink, source, 'room_context_file', values,
                    lambda: coordinator.gateway.room_context_file(cookie, room, room_bot, name, data))
            except (ProviderDenied, OSError, ValueError, sqlite3.Error, TimeoutError) as exc:
                raise web.HTTPBadRequest(headers=headers, text=upload_refusal(exc, ROOM_FILE_REFUSED)) from None
        return web.json_response(result, headers=headers)

    async def shown(request):
        """ADR 0145: one file a turn showed, or one of the member's own
        attachments, for the signed-in owner only. The answer is always an
        opaque download under a sandbox policy; the page builds its preview
        from the bytes and the host's type, never as a page of this origin."""
        headers = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                   'Content-Security-Policy': "sandbox; default-src 'none'"}
        cookie, source = await authenticate(request)
        shapes = ({'conversation', 'message', 'file'}, {'attachment'}, {'room', 'name'}, {'room', 'name', 'post'})
        values = await body(request, (*shapes, *(shape for entry in extension_files for shape in entry['file_schema'])))
        # docs/editions.md: an open shape keeps its open read; another shape is the file read of the extension's entry.
        extension = None if set(values) in shapes else next(
            entry for entry in extension_files if set(values) in entry['file_schema'])
        from urllib.parse import quote
        from .shown_files import display_name, sniff
        try:
            if 'room' in values:
                # ADR 0133, 2026-10-10: a room folder file, for a current member.
                # ADR 0145 as amended by ADR 0178: a preview from a post's file chip
                # names the post, and the content service checks its audience.
                await database_task(coordinator.admit, source, ADMISSION_CAPABILITIES['room_file'])
                meta, data = await database_task(
                    audited_call, coordinator.audit_sink, source, 'room_file', values,
                    lambda: coordinator.gateway.room_file(cookie, values['room'], values['name'], values.get('post')))
                name, kind = display_name(meta['name']), meta['type']
            elif extension is not None:
                # docs/editions.md: a file read of an extension (the ``chat_actions`` registry).
                record, data = await database_task(extension['handler'], coordinator, source, cookie, values,
                                                   attachments)
                name, kind = record['name'], sniff(record['name'], data)
            elif 'attachment' in values:
                await database_task(coordinator.admit, source, ADMISSION_CAPABILITIES['history'])
                if attachments is None:
                    raise ProviderDenied('Attachments unavailable.')
                subject = source['owner']['subject']
                def read_attachment():
                    record = attachments.describe(subject, [values['attachment']])[0]
                    key = coordinator.gateway.attachment_key(cookie, record['id'])
                    return record, attachments.read(source['owner']['tenant'], subject, record, key)
                record, data = await database_task(
                    audited_call, coordinator.audit_sink, source, 'own_attachment', values, read_attachment)
                name, kind = record['name'], sniff(record['name'], data)
            else:
                await database_task(coordinator.admit, source, ADMISSION_CAPABILITIES['history'])
                meta, data = await database_task(
                    audited_call, coordinator.audit_sink, source, 'shown_file', values,
                    lambda: coordinator.gateway.shown_file(cookie, values['conversation'], values['message'], values['file']))
                name, kind = display_name(meta['name']), meta['type']
        except (ProviderDenied, OSError, ValueError, KeyError, IndexError, sqlite3.Error, TimeoutError):
            raise web.HTTPNotFound(headers=headers) from None
        return web.Response(body=data, headers={
            **headers, 'Content-Type': 'application/octet-stream', 'X-File-Type': kind,
            'X-File-Name': quote(name, safe=''),
            'Content-Disposition': "attachment; filename*=UTF-8''" + quote(name, safe='')})
    async def speech_part(request):
        """ADR 0305 slice 2: the MP3 audio of one part of an agent reply in the member's own conversation, in the
        company's provider voice. The edge authorizes the member and the conversation as a history read does; a
        conversation or a reply that is not the member's is not found. The speech text comes from the stored reply,
        never from the page, so the provider gets only text that the member can read. The web application reserves
        audit, checks the allowance and calls the provider (``tenancy.voice_settings.speech_speak``). These are
        application guards, not a boundary."""
        from .speech_output import (AUDIO_TYPE, MAX_PARTS, has_running_tool, reply_text, speech_parts, speech_text,
                                    streaming_markdown_parts, streaming_reply_text)
        headers = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}
        cookie, source = await authenticate(request)
        if speech is None:
            raise web.HTTPNotFound(headers=headers)
        values = await body(request, ({'conversation', 'message', 'part'},
                                      {'conversation', 'message', 'part', 'stream'}))
        try:
            identifier(values['conversation'])
            identifier(values['message'])
            if type(values['part']) is not int or not 0 <= values['part'] < MAX_PARTS:
                raise ProviderDenied('Invalid speech part.')
            stream = values.get('stream', False)
            if type(stream) is not bool:
                raise ProviderDenied('Invalid speech stream flag.')
        except ProviderDenied:
            raise web.HTTPBadRequest(headers=headers) from None
        try:
            await database_task(coordinator.admit, source, ADMISSION_CAPABILITIES['history'])
            turns = await database_task(coordinator.gateway.history, cookie, values['conversation'])
        except (FreshnessUnavailable, TimeoutError):
            raise web.HTTPServiceUnavailable(headers={**headers, 'Retry-After': '1'}) from None
        except (ProviderDenied, OSError, ValueError, sqlite3.Error):
            raise web.HTTPNotFound(headers=headers) from None
        turn = next((item for item in turns if isinstance(item, dict) and item.get('message') == values['message']),
                    None) if isinstance(turns, list) else None
        if stream:
            text, final = streaming_reply_text(turn)
            parts = streaming_markdown_parts(text, final=final, flush_tail=has_running_tool(turn))[:MAX_PARTS]
        else:
            final = True
            parts = speech_parts(speech_text(reply_text(turn)))[:MAX_PARTS]
        if values['part'] >= len(parts):
            raise web.HTTPNotFound(headers=headers)
        try:
            status, kind, data = await speech(request, {'conversation': values['conversation'],
                                                        'message': values['message'], 'part': values['part'],
                                                        'text': parts[values['part']]})
        except (OSError, TimeoutError):
            raise web.HTTPServiceUnavailable(headers={**headers, 'Retry-After': '1'}) from None
        if status == 200 and kind != AUDIO_TYPE:
            raise web.HTTPBadGateway(headers=headers)
        # The web application's refusal is plain JSON with one sentence for the member.
        if status != 200 and not kind.startswith('application/json'):
            raise web.HTTPBadGateway(headers=headers)
        extra = {'X-Speech-Parts': str(len(parts))}
        if stream:
            extra['X-Speech-Final'] = '1' if final else '0'
        return web.Response(status=status, body=data, headers={**headers, 'Content-Type': kind, **extra})

    async def sweep_attachments(app):
        # ADR 0141: an upload never sent with a message is deleted after an hour.
        async def sweep():
            while True:
                try:
                    await database_task(attachments.sweep)
                except OSError as exc:
                    logging.getLogger(__name__).warning('Attachment sweep failed: %s', type(exc).__name__)
                await asyncio.sleep(300)
        task = asyncio.create_task(sweep())
        yield
        task.cancel()
    if attachments is not None:
        app.cleanup_ctx.append(sweep_attachments)
    async def close_read_queues(app):
        coordinator.close()
    app.on_cleanup.append(close_read_queues)
    async def listen(app):
        listener = WakeListener(wake_listener, hub, asyncio.get_running_loop())
        listener.start()
        yield
        await asyncio.to_thread(listener.close)
    if hub is not None:
        app.cleanup_ctx.append(listen)
    active_speech_streams = set()

    async def speech_stream_ws(request):
        """ADR 0305 streaming dictation WebSocket (`/chat/speech/stream`).

        Authenticates same-origin cookie + published CSRF, enforces one stream per member, and delegates the
        bounded OpenAI Realtime relay to ``workspaces.speech_stream.relay_speech_stream``."""
        from .speech_stream import relay_speech_stream
        headers = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}
        if speech_stream is None:
            raise web.HTTPNotFound(headers=headers)
        origin = request.headers.get('Origin')
        if origin not in origins:
            raise refused(request, 'origin', f' origin={(origin or "")[:80]!r}')
        if request.query_string:
            raise refused(request, 'query')
        cookie = request.cookies.get(cookie_name)
        try:
            source = await database_task(coordinator.identity, cookie)
            csrf = source.get('csrf')
            if type(csrf) is not str or not csrf:
                raise refused(request, 'csrf-unpublished', login_tag(cookie))
        except web.HTTPException:
            raise
        except (ProviderDenied, OSError, ValueError):
            raise refused(request, 'login', login_tag(cookie)) from None
        if request.headers.get('Upgrade', '').lower() != 'websocket':
            raise web.HTTPBadRequest(headers=headers)
        member = (source['owner']['tenant'], source['owner']['subject'])
        if member in active_speech_streams or len(active_speech_streams) >= max_streams:
            raise web.HTTPConflict(headers=headers)
        active_speech_streams.add(member)
        try:
            return await relay_speech_stream(request, csrf, speech_stream, headers)
        finally:
            active_speech_streams.discard(member)

    app.router.add_post('/chat/attachments', upload)
    app.router.add_post('/chat/files', shown)
    app.router.add_post('/chat/room-files', room_file_upload)
    app.router.add_post('/chat/speech', speech_part)
    app.router.add_get('/chat/speech/stream', speech_stream_ws)
    app.router.add_post('/chat/api/{action}', handle)
    # The coordinator follows owner notices through this same listener.
    return hub
