"""Shared fixture for the model.respond v2 broker tests.

Not collected by the test runner; the concern modules subclass ModelBrokerV2Fixture.
"""
import asyncio
from copy import deepcopy
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from uuid import uuid4

from workspaces.alignment import ActionReviewer, check
from workspaces.conversations import ConversationStore
from workspaces.firecracker import ProviderDenied
from workspaces.model_broker import PINNED_GUEST_TOOLS, ModelBroker
from .edition_test_support import model_audit_support
from .model_ledger_test_support import (CurrentLedgerSchema, LedgerTables, ModelLedgerPostgreSQLFixture,
                                       share_ledger_database)
from workspaces.model_family import Presentation
from workspaces.model_protocol import DEFAULT_ROUNDS, encode_context
from testing.policy_fixture_records import fixture_policy_store

# docs/editions.md: the PostgreSQL model audit of an extension, or the NullAudit of the open edition.
ModelAuditFixture, share_audit_database = model_audit_support()


class ToolProfile:
    model = 'synthetic-tools'
    presentation = Presentation('neutral', max_rounds=DEFAULT_ROUNDS)
    version = 'synthetic-tools-v1'
    units = 'tokens'
    max_output_tokens = 64

    @staticmethod
    def charge(usage):
        return usage['input_tokens'] + usage['output_tokens']

    def request(self, context, *, allow_tools=True):
        encode_context(context)
        return {'context': context, 'allow_tools': allow_tools}, 1024, 1088


class BatchTransport:
    def __init__(self, batches):
        self.batches = list(batches)
        self.calls = []

    async def events(self, payload, credential):
        self.calls.append((deepcopy(payload), credential))
        batch = self.batches[len(self.calls) - 1]
        for event in batch:
            await asyncio.sleep(0)
            yield deepcopy(event)


class MeasuredTransport:
    """A transport that reports its call to the broker's observer, when the edition gives one (docs/editions.md, an internal change: the
    open edition gives none), and then answers with one text."""
    def __init__(self, clock):
        self.clock, self.calls = clock, []

    async def events(self, payload, credential):
        self.calls.append(deepcopy(payload))
        observer = getattr(self, 'call_timing', None)
        if observer is not None:
            observer.request_started()
            observer.output(11.)
            observer.output(13.)
        self.clock[0] = 14.
        if observer is not None:
            observer.terminal(completed=True, usage={'input_tokens': 8, 'output_tokens': 3}, cache=None)
            observer.finished()
        for event in completed(text_event('answer')):
            await asyncio.sleep(0)
            yield event


def completed(*events, input_tokens=8, output_tokens=3):
    values = list(events)
    values.append({'type': 'response.completed', 'sequence_number': len(values),
                   'response': {'usage': {'input_tokens': input_tokens,
                                          'output_tokens': output_tokens}}})
    return values


def text_event(text, sequence=0):
    return {'type': 'response.output_text.delta', 'sequence_number': sequence,
            'delta': text}


def tool_event(call_id, name='terminal', arguments=None, sequence=0):
    return {'type': 'response.output_item.done', 'sequence_number': sequence,
            'item': {'type': 'function_call', 'call_id': call_id, 'name': name,
                     'arguments': {} if arguments is None else arguments}}


# The optional fields of an agent context, in their order; a test sets each one on the fixture. A test of an extension
# gives its further fields with the fixture attribute ``optional_context``.
OPTIONAL_CONTEXT = ('host_clock', 'earlier_tools', 'carried', 'compaction', 'agent_roster', 'member_turn', 'scheduled_turn',
                    'steering', 'plan', 'memory_capture')


class ModelBrokerV2Fixture(CurrentLedgerSchema, ModelLedgerPostgreSQLFixture, ModelAuditFixture,
                          IsolatedAsyncioTestCase):
    """The broker with a PostgreSQL model token ledger and model audit on the current schemas (ADR 0198).
    The open edition has no model audit: its broker reserves and records through NullAudit (docs/editions.md)."""

    # The optional agent context fields that a test may set (OPTIONAL_CONTEXT); a test of an extension adds its own.
    optional_context = OPTIONAL_CONTEXT

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.owner = {name: str(uuid4())
                      for name in ('tenant', 'subject', 'workspace')}
        self.grant = {name: str(uuid4())
                      for name in ('run', 'bot_version', 'conversation', 'message')}
        self.grant.update(owner=self.owner, generation=1, statement_version=1,
                          session_digest='a' * 64, session_epoch=1,
                          permission_revision=0, consumers={}, expires_at=1030,
                          run_deadline=1120)
        self.records = []
        self.prefix = {'instructions': 'Follow the host instructions.',
                       'messages': [{'role': 'user', 'content': 'hello'}]}
        self.chunks = []
        self.content_outcomes = []
        self.content_flags = []
        self.delivered = []
        if not getattr(self, 'shared_ledger', False):
            self.clear_ledger()
        self.ledger = self.model_ledger()
        self.addCleanup(lambda: self.ledger.close())
        self.ledger_db = LedgerTables(self.operator)
        self.audit_service = self.class_model_audit()
        self.policy_store = fixture_policy_store(capacity=64)
        self.addCleanup(self.policy_store.close)
        self.policy_effect = 'allow'
        self.restriction_revision = 1
        self.policy_expires_at = 1020.0
        self.policy_reevaluate_at = 1010.0
        self.policy_dispatch = str(uuid4())
        self.policy_calls = []
        self.shell_reviews = []

        def required_shell_pass(statement, *, subject, content, operation, mode):
            self.shell_reviews.append(deepcopy(content))
            return {**check(statement, subject=subject, content=content,
                            operation=operation, mode=mode),
                    'decision': 'pass', 'reason': 'Synthetic shell review passed.'}

        self.required_shell_reviewer = ActionReviewer(
            {'published': True, 'version': 6,
             'guidance': 'Protect customers.'},
            checker=required_shell_pass, mode='required')

    @classmethod
    def sharing(cls, source):
        """A fixture that shares the ledger database of `source`, in its own namespace, and its audit store."""
        other = share_audit_database(share_ledger_database(cls(), source), source)
        other.shared_ledger = True
        return other

    @staticmethod
    def declaration(name='terminal'):
        # A guest may declare only its pinned table; any other name is a host tool.
        if name in PINNED_GUEST_TOOLS:
            return deepcopy(PINNED_GUEST_TOOLS[name])
        return {'type': 'function', 'function': {
            'name': name, 'parameters': {'type': 'object', 'properties': {},
                                         'required': [],
                                         'additionalProperties': False}}}

    def request(self, round_number=1, *, segment=None, tools=None,
                request_id=None):
        return {'operation': 'model.respond', 'schema': 2,
                'request': request_id or str(uuid4()), 'round': round_number,
                'segment': [] if segment is None else segment,
                'tools': [] if tools is None else tools}

    def agent_context(self, grant):
        return {'base_cursor': 1, 'generation': grant['generation'],
                'prefix': deepcopy(self.prefix), 'records': deepcopy(self.records),
                'transcript_start': 0, 'transcript_end': len(self.records),
                'next_sequence': len(self.records),
                **{name: getattr(self, name) for name in self.optional_context if hasattr(self, name)},
                # These fixtures exercise the guest hub tools unless a test turns them off.
                **({'guest_hub_skills': True} if getattr(self, 'guest_hub_skills', True) else {})}

    def agent_round(self, grant, start=0):
        """The narrow context of a later round (ADR 0024 amendment of 2026-11-13), with the records from ``start``."""
        value = {name: value for name, value in self.agent_context(grant).items()
                 if name not in ('prefix', 'base_cursor', 'earlier_tools', 'compaction', 'carried', 'plan', 'memory_capture')}
        return {**value, 'records': value['records'][start:], 'transcript_start': start}

    def agent_append(self, grant, round_number, sequence, origin, record):
        wrapper = ConversationStore.agent_record(round_number, origin, record)
        # As the content store: the same record again at its sequence is a replay.
        if sequence < len(self.records) and self.records[sequence] == wrapper:
            pass
        elif sequence != len(self.records):
            raise ProviderDenied('Synthetic transcript sequence conflict.')
        else:
            self.records.append(wrapper)
        digest = hashlib.sha256(
            ConversationStore.agent_record_bytes(wrapper)).hexdigest()
        return {'schema': 1, 'message': grant['message'],
                'generation': grant['generation'], 'round': round_number,
                'sequence': sequence, 'transcript_end': sequence + 1,
                'origin': origin, 'record_digest': digest}

    @staticmethod
    def review(grant, context):
        return {'context': deepcopy(context),
                'alignment': {'decision': 'pass', 'policy': 'test'},
                'statement_version': 1}

    def audit(self, request):
        return self.audit_service.handle(request, os.getuid())

    def policy_context(self, grant, metadata):
        self.policy_calls.append((deepcopy(grant), deepcopy(metadata)))
        return {
            'dispatch': self.policy_dispatch,
            'destination': 'synthetic-model-provider',
            'ceiling': ['model:respond'],
            'required_capability': 'model:respond',
            'restriction_revision': self.restriction_revision,
            'current_restriction_revision': self.restriction_revision,
            'policy_revisions': {'company': 1},
            'current_policy_revisions': {'company': 1},
            'policy_effect': self.policy_effect,
            'evaluated_at': 1000.0,
            'expires_at': self.policy_expires_at,
            'reevaluate_at': self.policy_reevaluate_at,
        }

    def broker(self, transport, **overrides):
        args = dict(
            authorize=lambda channel: deepcopy(self.grant),
            context=lambda grant: None,
            credential=lambda grant, request: 'host-secret',
            append=lambda grant, sequence, text: self.chunks.append((sequence, text)),
            finish_content=lambda grant, outcome, **flags: (self.content_outcomes.append(outcome),
                                                            self.content_flags.append(flags)),
            audit=self.audit, ledger=self.ledger, profile=ToolProfile(),
            transport=transport, wall=lambda: 1000,
            agent_context=self.agent_context, agent_append=self.agent_append,
            agent_review=self.review, policy_store=self.policy_store,
            policy_adapter=self.policy_context,
            action_reviewer=self.required_shell_reviewer)
        args.update(overrides)
        broker = ModelBroker(**args)
        broker.host_loop_image = True  # ADR 0243 slice 11: a computer with no runner has no turn.
        # Direct calls to the table helpers run outside a turn; the turn sets this from its context.
        broker._hub_install = getattr(self, 'guest_hub_skills', True)
        # The provider 5xx retry waits a second in production only.
        broker.provider_retry_delays = (0, 0, 0)
        return broker

    async def deliver(self, event):
        self.delivered.append(deepcopy(event))

    def policy_row(self, request):
        return self.policy_store.records.policy_row(request['request'])

    def host_tools(self, execute=None, name='browser.read'):
        outputs = []

        def default_execute(grant, request, call):
            outputs.append((grant['run'], request['round'], deepcopy(call)))
            return 'page text'
        return outputs, {name: {'declaration': self.declaration(name),
                                'execute': execute or default_execute}}

    def subject_fixture(self, *, tenant=None):
        """An independent owner with its own records and policy stores, on the shared audit store."""
        other = ModelBrokerV2Fixture.sharing(self)
        other.setUp()
        self.addCleanup(other.doCleanups)
        if tenant is not None:
            other.owner['tenant'] = tenant
            other.grant['owner'] = other.owner
        return other
