"""ADR 0111 model family presentation: resolution, recording and closed payloads."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from . import model_family
from .anthropic_model import AnthropicProfileV2, _validate_payload
from .firecracker import ProviderDenied
from testing.model_broker_v2_fixture import BatchTransport, ModelBrokerV2Fixture, ToolProfile, completed, text_event, tool_event
from .model_family import FAMILIES, Presentation, resolve

HAIKU = 'claude-haiku-4-5-20251001'
CONTEXT = {'instructions': 'Host-owned instructions.',
           'messages': [{'role': 'user', 'content': 'hello'}], 'tools': []}


def tuned(dialect, family, **settings):
    """Patch one family to a tuned revision for the duration of a test."""
    return patch.dict(FAMILIES, {(dialect, family): Presentation(family, 3, **settings)})


class FamilyResolutionTests(TestCase):


    def test_invalid_settings_and_a_neutral_revision_with_settings_are_refused(self):
        for settings in ({'temperature': 2.5}, {'temperature': float('nan')}, {'top_p': 1.5},
                         {'temperature': 1}, {'guidance': 'x' * 5000}, {'family': ''}):
            with self.subTest(settings=settings), self.assertRaises(ProviderDenied):
                Presentation(**{'family': 'f', 'revision': 1, **settings})
        with self.assertRaises(ProviderDenied):
            Presentation('f', 0, enable_thinking=False)
        # ADR 0289: sampling is an administrator's setting of one model, so a neutral revision takes it.
        self.assertEqual(Presentation('f', 0, temperature=0.5).temperature, 0.5)
        # ADR 0289: a model name the table does not list behaves like the family an administrator
        # chose; a listed name keeps its measured family, and an unknown choice is neutral.
        from workspaces.model_family import admin_efforts, resolve
        self.assertEqual([resolve('openai-chat', 'gemma4:26b', family).family for family in ('qwen-flash', None, 'gpt')],
                         ['qwen-flash', 'neutral', 'neutral'])
        self.assertEqual(resolve('anthropic-messages', 'claude-haiku-5-5', 'claude-thinking').family, 'claude-haiku-5')
        self.assertEqual(admin_efforts('openai-api', 'gpt-7-synthetic', family='gpt-responses'),
                         ('low', 'medium', 'high', 'xhigh'))
        # ADR 0111 amendment 2026-12-29: a new version takes the family of the closest earlier listed one
        # of its line and major version; an administrator's choice wins, and no version takes a later one's.
        for dialect, model, family in (
                ('anthropic-messages', 'claude-sonnet-5-6', 'claude-thinking'),
                ('anthropic-messages', 'claude-sonnet-5-6-20261201', 'claude-thinking'),
                ('anthropic-messages', 'claude-sonnet-5-1', 'claude-sonnet'),
                ('anthropic-messages', 'claude-opus-5', 'neutral'), ('anthropic-messages', 'claude-sonnet-6', 'neutral'),
                ('anthropic-messages', 'claude-fable-5-2', 'neutral'), ('openai-api', 'gpt-6.3-sol', 'gpt-responses'),
                ('openai-api', 'gpt-6.3-sol-2026-12-01', 'gpt-responses'), ('openai-api', 'gpt-7-sol', 'neutral'), ('openai-chat', 'claude-sonnet-5-6', 'neutral')):
            with self.subTest(model=model, dialect=dialect):
                self.assertEqual(resolve(dialect, model).family, family)
        self.assertEqual(resolve('anthropic-messages', 'claude-sonnet-5-6', 'claude-sonnet').family, 'claude-sonnet')
        # Haiku 5.5's settings forbid thinking, so a later Haiku that thinks runs on the neutral ones.
        self.assertEqual([resolve('anthropic-messages', 'claude-haiku-5-9', thinks=thinks).family
                          for thinks in (False, True)], ['claude-haiku-5', 'neutral'])
        self.assertEqual(admin_efforts('anthropic-messages', 'claude-haiku-5-9', 'required', ('low', 'high')), ('low', 'high'))
        from workspaces.anthropic_model import AnthropicProfileV2, thinking_required
        self.assertEqual([AnthropicProfileV2(model='claude-haiku-5-9', thinking=thinking).presentation.family
                          for thinking in ('optional', 'required')], ['claude-haiku-5', 'neutral'])
        self.assertEqual([thinking_required(model) for model in ('claude-sonnet-5-6', 'claude-sonnet-5')], [True, False])
        for dialect, model_id, rev in (('openai-api', 'gpt-6-luna', 10), ('openai-chat', 'qwen3.8-flash-next', 10)):
            pres = resolve(dialect, model_id)
            self.assertEqual(pres.revision, rev)
            self.assertIn('independent deferred reads through tool_call', pres.guidance)


class AnthropicFamilyTests(TestCase):

    def test_tuned_family_sets_temperature_and_records_its_revision(self):
        with tuned('anthropic-messages', 'claude-haiku', temperature=0.2):
            profile = AnthropicProfileV2(model=HAIKU, version='endpoint-r10-anthropic-v1')
        payload, _, _ = profile.request(CONTEXT)
        self.assertEqual(profile.version, 'endpoint-r10-anthropic-v1+claude-haiku-r3')
        self.assertEqual(payload['temperature'], 0.2)
        _validate_payload(payload, profile)
        for changed in ({**payload, 'temperature': 0.9}, {k: v for k, v in payload.items() if k != 'temperature'}):
            with self.assertRaises(ProviderDenied):
                _validate_payload(changed, profile)


class DirectHostToolPresentationTests(ModelBrokerV2Fixture):
    """ADR 0111 test 8: a direct and a deferred call reach the same host checks."""

    def bridge(self):
        tools = [self.declaration(name) for name in ('tool_search', 'tool_describe', 'tool_call')]
        item = {'type': 'object', 'additionalProperties': False,
                'properties': {'name': {'type': 'string'},
                               'arguments': {'type': 'object', 'additionalProperties': False}},
                'required': ['name', 'arguments']}
        tools[-1]['function']['parameters'] = {
            'type': 'object', 'additionalProperties': False,
            'properties': {'calls': {'type': 'array', 'items': item}}, 'required': ['calls']}
        return tools

    def profile(self, direct=True, thinking=False):
        profile = ToolProfile()
        profile.preserves_thinking = thinking
        profile.presentation = Presentation('claude-haiku', 1, direct_host_tools=direct)
        return profile

    async def run_direct(self, profile):
        name, arguments = 'connector.mail.search', {'query': 'synthetic'}
        call_id = str(uuid4())
        transport = BatchTransport([completed(tool_event(call_id, name, arguments)),
                                    completed(text_event('Read completed.'))])
        outputs, host = self.host_tools(name=name)
        broker = self.broker(transport, host_tools=host, profile=profile)
        tools = self.bridge()
        first = await broker.respond_v2('trusted', self.request(tools=tools), deliver=self.deliver)
        return transport, outputs, first, broker, tools

    async def test_a_direct_call_is_delivered_as_the_guest_wrapper_and_reviewed_once(self):
        transport, outputs, first, broker, tools = await self.run_direct(self.profile())
        context = transport.calls[0][0]['context']
        self.assertIn('connector.mail.search', [tool['function']['name'] for tool in context['tools']])
        self.assertNotIn('Tools reachable through tool_search', context['instructions'])
        self.assertEqual(first['outcome'], 'tool_results_required')
        self.assertEqual([event['type'] for event in self.delivered], ['tool_call', 'tool_result'])
        self.assertEqual(self.delivered[0]['call']['name'], 'tool_call')
        self.assertEqual(self.delivered[0]['call']['arguments'],
                         {'calls': [{'name': 'connector.mail.search', 'arguments': {'query': 'synthetic'}}]})
        self.assertEqual([(output[2]['name'], output[2]['arguments']) for output in outputs],
                         [('connector.mail.search', {'query': 'synthetic'})])
        self.assertEqual(self.ledger_db.execute('SELECT count(*) FROM round_tool_reviews').fetchone()[0], 1)
        stored = self.records[-1]['record']
        self.assertEqual((stored['name'], stored['bridge_name']), ('connector.mail.search', 'tool_call'))

    async def test_without_direct_presentation_the_direct_call_is_refused_before_effect(self):
        transport, outputs, first, broker, tools = await self.run_direct(self.profile(direct=False))
        context = transport.calls[0][0]['context']
        self.assertNotIn('connector.gmail.search', [tool['function']['name'] for tool in context['tools']])
        self.assertIn('Tools reachable through tool_search', context['instructions'])
        self.assertNotEqual(first['outcome'], 'tool_results_required')
        self.assertEqual(outputs, [])


    async def test_an_oversized_table_presents_the_tool_the_task_names_first(self):
        """The sorted fill left connector.gitlab out of a GitLab review (iteration 541);
        the tools the task names or matches come before the sorted rest."""
        from unittest.mock import patch as patch_attr
        from . import model_broker
        outputs, first = self.host_tools(name='connector.mail.search')
        _, second = self.host_tools(name='connector.mail.read')
        self.prefix['messages'] = [{'role': 'user', 'content': 'Use connector.mail.search for my invoices.'}]
        transport = BatchTransport([completed(text_event('Done.'))])
        # A profile that accepts closed tools, whose round adds the host's reserved tool to the event table.
        profile = self.profile()
        profile.accepts_closed_tools = True
        profile.request = lambda context, allow_tools=True, closed_tools=(): ToolProfile.request(
            profile, context, allow_tools=allow_tools)
        broker = self.broker(transport, host_tools={**first, **second}, profile=profile)
        broker.turn('trusted')
        from guest.hermes.catalog import BRIDGE_BY_NAME
        tools = [deepcopy(BRIDGE_BY_NAME[name]) for name in ('tool_search', 'tool_describe', 'tool_call')]
        one = model_broker.bounded_model_json(broker._declared_tools(tools)
                                              + [first['connector.mail.search']['declaration']],
                                              model_broker.MAX_TOOL_BYTES)
        room = len(model_broker.bounded_model_json([model_broker.UNAVAILABLE_DECLARATION], model_broker.MAX_TOOL_BYTES))
        # The table fills its bound, and the reserved tool still fits: the round goes on (live run, 2026-11-07).
        with patch_attr.object(model_broker, 'MAX_TOOL_BYTES', len(one) + 10 + room):
            result = await broker.respond_v2('trusted', self.request(tools=tools), deliver=self.deliver)
        self.assertEqual(result['outcome'], 'completed')
        context = transport.calls[0][0]['context']
        names = [tool['function']['name'] for tool in context['tools']]
        self.assertEqual([name for name in names if name.startswith('connector.')], ['connector.mail.search'])
        self.assertIn('connector.mail.read', context['instructions'])


class ServerSettingTests(TestCase):
    """Qwen model-card sampling and chat-template switches on the OpenAI-chat dialect only."""


    def test_other_dialects_and_invalid_values_refuse_server_extensions(self):
        with tuned('anthropic-messages', 'claude-haiku', top_k=20), self.assertRaises(ProviderDenied):
            AnthropicProfileV2(model=HAIKU)
        for settings in ({'top_k': 0}, {'top_k': 2.0}, {'min_p': 1.5}, {'presence_penalty': 3.0},
                         {'enable_thinking': 'yes'}, {'reasoning_effort': 'max'}):
            with self.subTest(settings=settings), self.assertRaises(ProviderDenied):
                Presentation('f', 1, **settings)
        with self.assertRaises(ProviderDenied):
            Presentation('f', 0, enable_thinking=False)


class FamilyRoundLimitTests(TestCase):
    """ADR 0024 amendment 2026-09-26: a family chooses a turn's round limit within 100 (2026-11-14)."""

    def test_the_round_limit_is_optional_and_within_the_platform_maximum(self):
        neutral = resolve('openai-chat', 'self-hosted-test-model')
        self.assertEqual(neutral.round_limit, 50)
        updated, _ = model_family.with_turn_limits(neutral, {'rounds': 24})
        self.assertEqual(updated.round_limit, 24)
        for value in (2, 12, 16, 32, 100):
            self.assertEqual(Presentation('f', 1, max_rounds=value).round_limit, value)
        for value in (0, 1, 101, True, 12.0, '12'):
            with self.subTest(max_rounds=value), self.assertRaises(ProviderDenied):
                Presentation('f', 1, max_rounds=value)
        # ADR 0289: a turn bound, not presentation: a neutral revision takes an administrator's limit.
        self.assertEqual(Presentation('f', 0, max_rounds=12).round_limit, 12)
        # The Claude models that always think take the platform limit and preload up to 5 host tools
        # (replaying native tool names from _tool_replay so signed thinking blocks stay valid).
        from .anthropic_model import AnthropicProfileV2
        for model in ('claude-opus-5-5', 'claude-sonnet-5-5'):
            profile = AnthropicProfileV2(model=model, version='t')
            self.assertEqual((profile.preserves_thinking, profile.presentation.round_limit,
                              profile.presentation.run_limit, profile.presentation.host_preload_count),
                             (True, 100, 600, 5))
        # Haiku 5.5 runs without thinking by default, with host tools declared directly.
        haiku = AnthropicProfileV2(model='claude-haiku-5-5', version='t', thinking='optional')
        self.assertEqual((haiku.preserves_thinking, haiku.presentation.direct_host_tools,
                          haiku.presentation.round_limit, haiku.presentation.run_limit), (False, True, 100, 600))


class FamilyRoundLimitBrokerTests(ModelBrokerV2Fixture):
    READ = 'connector.mail.read'

    def wide_ledger(self):
        # A twelve-round turn needs ledger attempts for every round and one summary.
        self.ledger = self.model_ledger(attempts=14)

    @staticmethod
    def profile(max_rounds=None):
        profile = ToolProfile()
        profile.presentation = Presentation('qwen-flash', 1, max_rounds=max_rounds)
        return profile

    def reading_broker(self, profile, rounds):
        _, tools = self.host_tools(name=self.READ)
        transport = BatchTransport([completed(tool_event(str(uuid4()), self.READ, {}))
                                    for _ in range(rounds)])
        return transport, self.broker(transport, host_tools=tools, profile=profile)

    async def run_rounds(self, broker, rounds, start=1):
        return [(await broker.respond_v2('trusted', self.request(number), deliver=self.deliver))['outcome']
                for number in range(start, rounds + 1)]

    def turn_row(self):
        return tuple(self.ledger_db.execute(
            'SELECT expected_round,state,round_limit FROM round_turns').fetchone())


    async def test_a_ledger_without_attempts_for_the_whole_turn_is_refused(self):
        transport, broker = self.reading_broker(self.profile(), 1)
        self.assertEqual(broker.round_limit, 50)
        self.assertEqual(await self.run_rounds(broker, 1), ['tool_results_required'])
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(self.turn_row(), (2, 'active', 50))
        self.ledger = self.model_ledger(attempts=10)
        limited_transport, limited = self.reading_broker(self.profile(), 0)
        with self.assertRaisesRegex(ProviderDenied, 'attempts'):
            limited.turn('trusted')
        with self.assertRaisesRegex(ProviderDenied, 'attempts'):
            await limited.respond_v2('trusted', self.request(1), deliver=self.deliver)
        self.assertEqual(limited_transport.calls, [])
        self.broker(BatchTransport([]), profile=self.profile(9)).turn('trusted')

    async def test_the_limit_bound_at_admission_survives_a_later_profile_change(self):
        self.wide_ledger()
        transport, broker = self.reading_broker(self.profile(12), 4)
        broker.turn('trusted')
        self.assertEqual(await self.run_rounds(broker, 2), ['tool_results_required'] * 2)
        # The same profile version presenting another limit cannot join the turn.
        others = [self.reading_broker(self.profile(changed), 0)[1] for changed in (8, 13)]
        for other in others:
            with self.assertRaisesRegex(ProviderDenied, 'round limit'):
                other.turn('trusted')
            with self.assertRaisesRegex(ProviderDenied, 'round limit'):
                other.call_tool('trusted', {
                    'operation': 'tool.call', 'schema': 1, 'request': str(uuid4()),
                    'round': 2, 'call_id': str(uuid4()), 'name': self.READ, 'arguments': {}})
        # A broker presenting the bound limit continues the same turn.
        self.assertEqual(await self.run_rounds(broker, 3, start=3), ['tool_results_required'])
        self.assertIn('this is model round 3 of 12.', transport.calls[-1][0]['context']['instructions'])
        # A round from a changed limit fails closed with no provider call, as a
        # changed profile does.
        for other in others:
            try:
                result = await other.respond_v2('trusted', self.request(4), deliver=self.deliver)
            except ProviderDenied:
                result = {'outcome': 'denied'}
            self.assertEqual(result['outcome'], 'denied')
        self.assertEqual(len(transport.calls), 3)
        self.assertEqual(self.turn_row(), (4, 'active', 12))

        # The previous default bound eight rounds. A replacement broker may
        # resume that turn with the original budget and profile version.
        self.ledger = self.model_ledger(attempts=10)
        self.grant['message'] = str(uuid4())
        self.grant['run'] = str(uuid4())
        self.records.clear()
        _, previous = self.reading_broker(self.profile(8), 1)
        previous.turn('trusted')
        self.assertEqual(await self.run_rounds(previous, 1), ['tool_results_required'])
        resumed_transport, resumed = self.reading_broker(self.profile(), 1)
        resumed.turn('trusted')
        self.assertEqual(resumed.round_limit, 8)
        self.assertEqual(await self.run_rounds(resumed, 2, start=2), ['tool_results_required'])
        self.assertIn('this is model round 2 of 8.', resumed_transport.calls[0][0]['context']['instructions'])
        changed = self.profile()
        changed.version = 'another-profile-v1'
        denied_transport, denied = self.reading_broker(changed, 0)
        with self.assertRaisesRegex(ProviderDenied, 'turn authority'):
            denied.turn('trusted')
        self.assertEqual(await self.run_rounds(denied, 3, start=3), ['denied'])
        self.assertEqual(denied_transport.calls, [])
        with self.assertRaisesRegex(ProviderDenied, 'exceeds the turn round limit'):
            await resumed.respond_v2('trusted', self.request(9), deliver=self.deliver)
        self.assertEqual(len(resumed_transport.calls), 1)


class FamilyRunTimeTests(TestCase):
    """ADR 0024 amendment 2026-10-04: a family chooses a turn's run time within 900 seconds."""

    def test_the_run_time_is_optional_and_within_the_default_and_the_platform_maximum(self):
        self.assertEqual(Presentation('f', 1).run_limit, 300)
        for value in (300, 600, 900):
            self.assertEqual(Presentation('f', 1, run_seconds=value).run_limit, value)
        for value in (0, 299, 901, True, 600.0, '600'):
            with self.subTest(run_seconds=value), self.assertRaises(ProviderDenied):
                Presentation('f', 1, run_seconds=value)
        self.assertEqual(Presentation('f', 0, run_seconds=600).run_limit, 600)  # ADR 0289, as the round limit


class BotModelLauncherTests(TestCase):
    """ADR 0083 amendment 2026-10-11: the launcher selects a run's model by its bot."""

    def launcher(self):
        import sys
        from pathlib import Path
        from types import SimpleNamespace
        with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'scripts'), *sys.path]):
            from scripts.published_bot_model_fixture import LiveModelFixture
        from .model_selection_registry import launch_model
        return LiveModelFixture, SimpleNamespace(launch=launch_model(key_store=True),
                                                 targets={'content': {'socket': '/s', 'uid': 7}})

    def test_a_run_reads_its_bot_and_that_bots_pick(self):
        fixture, launcher = self.launcher()
        owner = {'tenant': str(uuid4()), 'subject': str(uuid4()), 'workspace': str(uuid4())}
        bot, conversation = str(uuid4()), str(uuid4())
        asked = []

        from .test_model_endpoint import ANTHROPIC, LLAMA

        def selection(tenant, subject=None, bot=None, *, job=False):
            asked.append((bot, job))
            return {'tenant': tenant, 'revision': 1, 'transport': 'endpoint',
                    'local_model': None, 'endpoint': ANTHROPIC if bot else LLAMA}
        launcher.model_selection = selection
        launcher.run_bot = lambda binding: fixture.run_bot(launcher, binding)
        binding = {'owner': owner, 'conversation': conversation, 'message': str(uuid4())}
        with patch('scripts.published_bot_model_fixture.rpc', return_value={'bot': bot}) as call:
            self.assertEqual(fixture.turn_model(launcher, binding)['endpoint'], ANTHROPIC)
        call.assert_called_once_with('/s', {'action': 'run.bot', 'owner': owner, 'conversation': conversation},
                                     expected_uid=7)
        with patch('scripts.published_bot_model_fixture.rpc', return_value={'bot': bot, 'job': True}):
            self.assertEqual(fixture.turn_model(launcher, binding)['endpoint'], ANTHROPIC)
        self.assertEqual(asked, [(bot, False), (bot, True)])
        # The same answer carries the owner's choice of an own browser session for the bot.
        with patch('scripts.published_bot_model_fixture.rpc', return_value={'bot': bot, 'own_browser': True}):
            self.assertEqual(fixture.run_bot(launcher, binding), (bot, None, False, True, False))
        # Admission knows only the owner, so the subject default is read.
        self.assertEqual(fixture.turn_model(launcher, {'owner': owner})['endpoint'], LLAMA)
        for answer in ({'bot': 'not-a-bot'}, {'bot': bot, 'x': 1}, {'bot': bot, 'x': 'y'}, {'bot': bot, 'name': 3}, None):
            with patch('scripts.published_bot_model_fixture.rpc', return_value=answer), self.assertRaises(ProviderDenied):
                fixture.turn_model(launcher, binding)
        # An assistant bot keeps the company model when another host's turn replaces the
        # kept answers during this turn's read, as a full cache does.
        from uuid import UUID
        from .assistant_contract import KINDS
        def replaced(value):
            launcher._run_bot_answers = {}
            return UUID(value)
        asked.clear()
        with patch('scripts.published_bot_model_fixture.rpc', return_value={'bot': bot, 'kind': sorted(KINDS)[0]}), \
                patch('scripts.published_bot_model_fixture.UUID', side_effect=replaced):
            self.assertEqual(fixture.turn_model(launcher, binding)['endpoint'], LLAMA)
        self.assertEqual(asked, [(None, False)])

    def test_the_scripted_local_tools_fixture_needs_no_company_model(self):
        # ADR 0200 amendment 2026-10-21: the scripted fixture serves its own rounds.
        from .model_protocol import DEFAULT_RUN_SECONDS
        fixture, launcher = self.launcher()
        launcher.local_tools = True
        launcher.turn_model = lambda binding: (_ for _ in ()).throw(AssertionError('no model lookup'))
        owner = {'tenant': str(uuid4()), 'subject': str(uuid4()), 'workspace': str(uuid4())}
        self.assertEqual(fixture.turn_run_seconds(launcher, owner), DEFAULT_RUN_SECONDS)

    def test_admission_builds_each_distinct_bot_model_once(self):
        # 64 bots on two models build two profiles beside the default, not 64.
        fixture, launcher = self.launcher()
        from .test_model_endpoint import ANTHROPIC, endpoint
        from .test_openai_model import ENDPOINT
        qwen = {**ENDPOINT, 'model': 'qwen3.8-flash-next'}
        owner = {'tenant': str(uuid4()), 'subject': str(uuid4()), 'workspace': str(uuid4())}
        pick = lambda registered: {'tenant': owner['tenant'], 'revision': 1, 'transport': 'endpoint',
                                   'local_model': None, 'endpoint': registered}
        launcher.turn_model = lambda binding: fixture.turn_model(launcher, binding)
        launcher.model_selection = lambda tenant, subject, bot=None: pick(endpoint())
        launcher.node_sessions = object()
        picks = {str(uuid4()): pick(qwen if index % 2 else ANTHROPIC) for index in range(64)}
        # A keyed endpoint the launcher cannot serve is left out, not built.
        unserved = {**ANTHROPIC, 'label': 'unserved'}
        launcher.launch = {**launcher.launch, 'anthropic_endpoints': True}
        picks[str(uuid4())] = {**pick(unserved), 'transport': 'unserved'}
        from . import worker_assembly
        with patch('workspaces.node_model_registry.NodeModelRegistry') as registry, \
                patch.object(worker_assembly, 'turn_run_seconds', wraps=worker_assembly.turn_run_seconds) as built:
            registry.return_value.bot_selections.return_value = picks
            self.assertEqual(fixture.turn_run_seconds(launcher, owner), 900)
        self.assertEqual(sorted(call.args[0]['endpoint']['kind'] for call in built.call_args_list),
                         ['anthropic', 'ollama', 'openai'])
