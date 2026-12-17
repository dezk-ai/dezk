from django.test import SimpleTestCase

from .admin_commands import (
    Action, Adapter, AdminCommandError, AdminRoundGrant, Failure, ReadKind, checked_call,
)
from .capability_contract import Capability as C
from unittest import skipUnless
from testing.edition_test_support import open_edition

GROUP = '3f2b8c1e-0a4d-4e8f-9b7a-1c2d3e4f5a6b'


# Note: the closed test doubles of the AdminPrincipal and AdminModelRound protocols (formerly in
# tenancy/admin_commands.py; only tests use them). Neither is an identity source or a model.
class FakeAdminPrincipal:
    """Closed fake for consumer tests; it is not an identity source."""

    def __init__(self, *, membership_id='m1', organization_id='o1', role_revision=0,
                 adapter=Adapter.WEBSITE, capabilities=()):
        self.membership_id = membership_id
        self.organization_id = organization_id
        self.role_revision = role_revision
        self.adapter = Adapter(adapter)
        self.capabilities = frozenset(C(value) for value in capabilities)

    def current_capabilities(self):
        return self.capabilities


class FakeAdminModelRound:
    """Scripted replies for tests; records each grant it saw."""

    def __init__(self, replies=(), failure=None):
        self.replies = list(replies)
        self.failure = failure
        self.grants = []

    def round(self, grant, context):
        self.grants.append(grant)
        if self.failure is not None:
            raise AdminCommandError(self.failure)
        if not self.replies:
            raise AdminCommandError(Failure.UNAVAILABLE)
        return self.replies.pop(0)


def call(operation, **arguments):
    return {'schema': 1, 'operation': operation, 'arguments': arguments}


def failure(value):
    try:
        checked_call(value)
    except AdminCommandError as error:
        return error.code
    return None


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class ContractTests(SimpleTestCase):
    def extension_call_checks(self):
        """docs/editions.md: a read kind or an action of a feature group of an extension is a member of the enums of
        that extension only, so the open edition refuses an undeclared one as an unknown operation. An extension's
        suite gives its own checks."""
        undeclared = (call('admin.inspect', kind='not_declared'),
                      call('admin.propose', action='not_declared', expected_revision=None, changes={'reason': 'r'}))
        self.assertEqual([failure(value) for value in undeclared], [Failure.UNKNOWN_OPERATION] * 2)
        self.assertEqual(('not_declared' in {kind.value for kind in ReadKind},
                          'not_declared' in {action.value for action in Action}), (False, False))

    def test_identity_fields_are_refused(self):
        base = call('admin.list', kind='members')
        for field in ('actor', 'tenant', 'organization', 'roles', 'membership'):
            self.assertIs(failure({**base, field: 'x'}), Failure.INVALID_ARGUMENTS)
            self.assertIs(failure(call('admin.list', kind='members', **{field: 'x'})), Failure.INVALID_ARGUMENTS)

    def test_unknown_operations_kinds_and_actions(self):
        self.assertIs(failure(call('admin.apply', proposal='x' * 32)), Failure.UNKNOWN_OPERATION)
        self.assertIs(failure(call('admin.list', kind='api_keys')), Failure.UNKNOWN_OPERATION)
        self.assertIs(failure(call('admin.propose', action='set_owner', changes={})), Failure.UNKNOWN_OPERATION)
        self.assertIs(failure({**call('admin.list', kind='members'), 'schema': 2}), Failure.INVALID_ARGUMENTS)
        self.extension_call_checks()

    def test_read_shapes(self):
        self.assertEqual(checked_call(call('admin.list', kind='members', filters={'status': 'active'})).arguments,
                         {'kind': 'members', 'filters': {'status': 'active'}})
        self.assertIs(failure(call('admin.list', kind='company_model')), Failure.INVALID_ARGUMENTS)
        self.assertIs(failure(call('admin.inspect', kind='groups')), Failure.INVALID_ARGUMENTS)
        self.assertIs(failure(call('admin.inspect', kind='groups', target='../x')), Failure.INVALID_ARGUMENTS)
        self.assertEqual(checked_call(call('admin.inspect', kind='company_model')).arguments, {'kind': 'company_model'})
        endpoint = '6a1f0d58-3c8e-4e36-9a45-8f3b9b1c2e10'
        self.assertEqual(checked_call(call('admin.inspect', kind='model_tuning', target=endpoint)).arguments,
                         {'kind': 'model_tuning', 'target': endpoint})
        self.assertIs(failure(call('admin.list', kind='model_tuning')), Failure.INVALID_ARGUMENTS)
        self.assertIs(failure(call('admin.inspect', kind='model_tuning')), Failure.INVALID_ARGUMENTS)
        self.assertIs(failure(call('admin.inspect', kind='model_tuning', target='not-a-uuid')), Failure.INVALID_ARGUMENTS)

    def test_group_and_company_model_shapes(self):
        group = call('admin.propose', action='set_group_models', target=GROUP, expected_revision=3,
                     changes={'allowed_models': ['endpoint:x', 'endpoint:y'], 'default_model': 'endpoint:y'})
        self.assertEqual(checked_call(group).arguments['target'], GROUP)
        bad_default = {**group['arguments'], 'changes': {'allowed_models': ['endpoint:a'], 'default_model': 'endpoint:b'}}
        self.assertIs(failure(call('admin.propose', **bad_default)), Failure.INVALID_ARGUMENTS)
        no_revision = {key: value for key, value in group['arguments'].items() if key != 'expected_revision'}
        self.assertIs(failure(call('admin.propose', **no_revision)), Failure.INVALID_ARGUMENTS)
        endpoint = '6a1f0d58-3c8e-4e36-9a45-8f3b9b1c2e10'
        self.assertEqual(checked_call(call('admin.propose', action='set_company_model', expected_revision=None,
                                           changes={'transport': 'endpoint', 'endpoint': endpoint})
                                      ).arguments['changes'], {'transport': 'endpoint', 'local_model': '', 'endpoint': endpoint})
        for removed in ('local', 'anthropic-direct', 'default'):
            with self.subTest(removed=removed):
                self.assertIs(failure(call('admin.propose', action='set_company_model', expected_revision=None,
                                           changes={'transport': removed})), Failure.INVALID_ARGUMENTS)
        self.assertIs(failure(call('admin.propose', action='set_company_model', expected_revision=None,
                                   changes={'transport': 'endpoint'})), Failure.INVALID_ARGUMENTS)

    def test_model_price_and_new_model_shapes(self):
        # A model price names all four rates, and a new model one of two providers within the page bounds.
        # A limit above the platform's is lowered to it, as the Models page does, never refused.
        rates = {'input': 1, 'output': 1, 'cache_read': 1, 'cache_write': 1}
        model = {'provider': 'openai', 'model': 'gpt-6.2-sol', 'name': 'GPT-6.2 Sol', 'context_tokens': 262144,
                 'max_output_tokens': 32768}
        for action, changes in (('set_model_rate', {'model': 'm', 'rates': {'input': 1}, 'reason': 'r'}),
                                ('set_model_rate', {'model': 'm', 'rates': {**rates, 'input': -1}, 'reason': 'r'}),
                                ('set_model_rate', {'model': ' m', 'rates': rates, 'reason': 'r'}),
                                ('add_model', {**model, 'provider': 'qwen'}),
                                ('add_model', {**model, 'context_tokens': 1024}),
                                ('add_model', {**model, 'context_tokens': 8192, 'max_output_tokens': 8192})):
            with self.subTest(action=action, changes=changes):
                arguments = {'expected_revision': 4} if action == 'set_model_rate' else {}
                self.assertIs(failure(call('admin.propose', action=action, changes=changes, **arguments)),
                              Failure.INVALID_ARGUMENTS)
        self.assertEqual(checked_call(call('admin.propose', action='add_model', changes=model)).arguments['changes'], model)
        # A published 1M window is kept; past the platform's 2,097,152 it is lowered, as a reply limit is.
        fable = {**model, 'context_tokens': 1_000_000, 'max_output_tokens': 128_000}
        self.assertEqual(checked_call(call('admin.propose', action='add_model', changes=fable)).arguments['changes'],
                         {**model, 'context_tokens': 1_000_000})
        huge = {**fable, 'context_tokens': 10_000_000}
        self.assertEqual(checked_call(call('admin.propose', action='add_model', changes=huge)).arguments['changes'],
                         {**model, 'context_tokens': 2_097_152})
        # Non-canonical providers: openai_compatible (e.g. AWS Bedrock), ollama, llama-server, and optional model_key.
        bedrock = {'provider': 'openai_compatible', 'base_url': 'https://bedrock-runtime.us-east-2.amazonaws.com/openai/v1',
                   'model': 'global.amazon.ergo-1.0', 'name': 'Amazon Ergo 1.0', 'context_tokens': 1_000_000,
                   'max_output_tokens': 32_768}
        self.assertEqual(checked_call(call('admin.propose', action='add_model', changes=bedrock)).arguments['changes'],
                         bedrock)
        key_id = '6a1f0d58-3c8e-4e36-9a45-8f3b9b1c2e10'
        with_key = {**bedrock, 'model_key': key_id}
        self.assertEqual(checked_call(call('admin.propose', action='add_model', changes=with_key)).arguments['changes'],
                         with_key)
        ollama = {'provider': 'ollama', 'base_url': 'http://10.0.0.5:11434/', 'model': 'qwen3.8:27b',
                  'name': 'Local Qwen', 'context_tokens': 131_072, 'max_output_tokens': 16_384}
        self.assertEqual(checked_call(call('admin.propose', action='add_model', changes=ollama)).arguments['changes']['base_url'],
                         'http://10.0.0.5:11434')
        llama = {'provider': 'llama-server', 'base_url': 'http://127.0.0.1:8080', 'model': '/models/qwen.gguf',
                 'name': 'Local Llama', 'context_tokens': 65_536, 'max_output_tokens': 8_192}
        self.assertEqual(checked_call(call('admin.propose', action='add_model', changes=llama)).arguments['changes']['model'],
                         '/models/qwen.gguf')
        for bad_model in (
                {'provider': 'openai_compatible', 'model': 'm', 'name': 'No URL', 'context_tokens': 8192, 'max_output_tokens': 1024},
                {**bedrock, 'base_url': 'https://api.openai.com'},
                {**model, 'base_url': 'https://bedrock-runtime.us-east-2.amazonaws.com/openai/v1'},
                {**ollama, 'model_key': key_id},
                {**bedrock, 'model': 'claude-3-5-sonnet-latest', 'provider': 'anthropic', 'base_url': ''}):
            with self.subTest(bad_model=bad_model):
                self.assertIs(failure(call('admin.propose', action='add_model', changes=bad_model)),
                              Failure.INVALID_ARGUMENTS)
        # set_model_status requires a UUID endpoint target, exact revision, and boolean enabled.
        endpoint = '6a1f0d58-3c8e-4e36-9a45-8f3b9b1c2e10'
        enable_call = checked_call(call('admin.propose', action='set_model_status', target=endpoint,
                                        expected_revision=3, changes={'enabled': True}))
        self.assertEqual(enable_call.arguments, {'action': 'set_model_status', 'target': endpoint,
                                                 'expected_revision': 3, 'changes': {'enabled': True}})
        for bad_status in (
                call('admin.propose', action='set_model_status', target=endpoint, expected_revision=None,
                     changes={'enabled': True}),
                call('admin.propose', action='set_model_status', target=endpoint, expected_revision=3,
                     changes={'enabled': 'yes'})):
            with self.subTest(bad_status=bad_status):
                self.assertIs(failure(bad_status), Failure.INVALID_ARGUMENTS)
        # ADR 0310: apply_model_tuning accepts only closed ergonomic fields with an exact revision and UUID target.
        endpoint = '6a1f0d58-3c8e-4e36-9a45-8f3b9b1c2e10'
        tuned = checked_call(call('admin.propose', action='apply_model_tuning', target=endpoint, expected_revision=2,
                                  changes={'strict_tool_rules': False, 'check_ending': True, 'skill_list': 'matches',
                                           'effort': 'medium', 'cache_warmup': False, 'max_output_tokens': 16384}))
        self.assertEqual(tuned.arguments, {
            'action': 'apply_model_tuning', 'target': endpoint, 'expected_revision': 2,
            'changes': {'strict_tool_rules': False, 'check_ending': True, 'skill_list': 'matches',
                        'effort': 'medium', 'cache_warmup': False, 'max_output_tokens': 16384}})
        for bad in (
            call('admin.propose', action='apply_model_tuning', target=endpoint, expected_revision=2, changes={}),
            call('admin.propose', action='apply_model_tuning', target=endpoint, expected_revision=None,
                 changes={'strict_tool_rules': False}),
            call('admin.propose', action='apply_model_tuning', expected_revision=2,
                 changes={'strict_tool_rules': False}),
            call('admin.propose', action='apply_model_tuning', target=endpoint, expected_revision=2,
                 changes={'strict_tool_rules': 'off'}),
            call('admin.propose', action='apply_model_tuning', target=endpoint, expected_revision=2,
                 changes={'skill_list': 'all'}),
            call('admin.propose', action='apply_model_tuning', target=endpoint, expected_revision=2,
                 changes={'effort': 'turbo'}),
            call('admin.propose', action='apply_model_tuning', target=endpoint, expected_revision=2,
                 changes={'base_url': 'https://evil.example', 'strict_tool_rules': False}),
        ):
            with self.subTest(bad=bad):
                self.assertIs(failure(bad), Failure.INVALID_ARGUMENTS)
        # set_model_limits checks batch bounds, duplicate endpoints, and context/output invariants.
        other_ep = '7b2e1e69-4d9f-4f47-ab56-9a4c0c2d3f21'
        limits_call = checked_call(call('admin.propose', action='set_model_limits', changes={'models': [
            {'endpoint': endpoint, 'expected_revision': 2, 'context_tokens': 1_000_000, 'max_output_tokens': 32_768},
            {'endpoint': other_ep, 'expected_revision': 1, 'max_output_tokens': 16_384},
        ]}))
        self.assertEqual(limits_call.arguments['action'], 'set_model_limits')
        self.assertEqual(len(limits_call.arguments['changes']['models']), 2)
        for bad_limits in (
            call('admin.propose', action='set_model_limits', changes={'models': []}),
            call('admin.propose', action='set_model_limits', changes={'models': [
                {'endpoint': endpoint, 'expected_revision': 2}]}),
            call('admin.propose', action='set_model_limits', changes={'models': [
                {'endpoint': endpoint, 'expected_revision': 2, 'context_tokens': 1024}]}),
            call('admin.propose', action='set_model_limits', changes={'models': [
                {'endpoint': endpoint, 'expected_revision': 2, 'context_tokens': 8192, 'max_output_tokens': 8192}]}),
            call('admin.propose', action='set_model_limits', changes={'models': [
                {'endpoint': endpoint, 'expected_revision': 2, 'context_tokens': 262144},
                {'endpoint': endpoint, 'expected_revision': 2, 'max_output_tokens': 16384}]}),
        ):
            with self.subTest(bad_limits=bad_limits):
                self.assertIs(failure(bad_limits), Failure.INVALID_ARGUMENTS)


    def test_model_round_fake(self):
        grant = AdminRoundGrant(company='o1', membership='m1', role_revision=0, selection_revision=2,
                                task='t' * 24, round=1, reserve_micro_usd=10_000, expires_at=1)
        model = FakeAdminModelRound(replies=[{'text': 'ok'}])
        self.assertEqual(model.round(grant, {}), {'text': 'ok'})
        with self.assertRaises(AdminCommandError) as unavailable:
            model.round(grant, {})
        self.assertIs(unavailable.exception.code, Failure.UNAVAILABLE)
        with self.assertRaises(AdminCommandError) as budget:
            FakeAdminModelRound(failure=Failure.BUDGET).round(grant, {})
        self.assertIs(budget.exception.code, Failure.BUDGET)
        self.assertEqual(model.grants, [grant, grant])


    def test_second_scope_shapes(self):
        member = '3f2b8c1e-0a4d-4e8f-9b7a-1c2d3e4f5a6c'
        self.assertEqual(checked_call(call('admin.propose', action='set_member_status', target=member,
                                           changes={'status': 'suspended'})).arguments['changes'], {'status': 'suspended'})
        self.assertIs(failure(call('admin.propose', action='set_member_status', target=member,
                                   changes={'status': 'deleted'})), Failure.INVALID_ARGUMENTS)
        roles = checked_call(call('admin.propose', action='set_member_roles', target=member, expected_revision=3,
                                  changes={'roles': ['security_admin', 'member']}))
        self.assertEqual(roles.arguments['changes']['roles'], ['member', 'security_admin'])
        for bad in (['company_owner'], [], ['member', 'member'], ['root']):
            with self.subTest(roles=bad):
                self.assertIs(failure(call('admin.propose', action='set_member_roles', target=member,
                                           expected_revision=3, changes={'roles': bad})), Failure.INVALID_ARGUMENTS)
        created = checked_call(call('admin.propose', action='save_group', expected_revision=None,
                                    changes={'name': ' Sales ', 'add': [member]}))
        self.assertNotIn('target', created.arguments)
        self.assertEqual(created.arguments['changes'], {'name': 'Sales', 'add': [member], 'remove': []})
        self.assertIs(failure(call('admin.propose', action='save_group', expected_revision=None,
                                   changes={'name': 'Sales', 'add': [member], 'remove': [member]})),
                      Failure.INVALID_ARGUMENTS)
