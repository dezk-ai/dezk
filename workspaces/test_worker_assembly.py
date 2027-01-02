"""Worker composition from closed configuration; fakes qualify no live boundary."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .desktop_authority import sign_envelope
from testing.edition_test_support import as_open_edition
from testing.postgresql_test_support import POSTGRESQL
from .firecracker import ProviderDenied
from testing.model_ledger_test_support import CurrentLedgerSchema, ModelLedgerPostgreSQLFixture
from .anthropic_model import AnthropicCredentialResolver, AnthropicProfileV2, AnthropicTransport
from .test_model_endpoint import ANTHROPIC, KEY, LLAMA
from .model_endpoint_transport import EndpointOllamaProfileV2, EndpointOllamaTransport
from .test_profiles import CAPACITY, ollama_endpoint, ollama_profile

from .model_protocol import MAX_ROUNDS
from testing.policy_fixture_records import fixture_policy_store
from .worker_assembly import (assemble, build_broker, configured_model_credential, extension_host_tools,
                              model_policy_adapter, resolve_statement, select_profile, select_transport,
                              worker_mode)

BEDROCK = {
    'revision': 1, 'label': 'Bedrock', 'kind': 'bedrock',
    'base_url': 'https://bedrock-runtime.us-east-1.amazonaws.com',
    'model': 'us.anthropic.claude-sonnet-4-5-20250929-v1:0',
    'context_tokens': 200000, 'max_output_tokens': 4096, 'digest': None, 'key': KEY,
}


class FakeSession:
    def __init__(self):
        for name in ('authorize', 'context', 'append', 'finish', 'agent_context', 'agent_append', 'agent_answer',
                     'agent_review', 'record_alignment', 'content'):
            setattr(self, name, lambda *args, **kwargs: None)
        self.action_reviewer = None


@skipUnless(POSTGRESQL, 'Requires verified-TLS PostgreSQL.')
class WorkerAssemblyTests(CurrentLedgerSchema, ModelLedgerPostgreSQLFixture, TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.root.chmod(0o700)
        self.tenant = str(uuid4())
        # ADR 0200: every worker serves a registered endpoint; this one is a loopback Ollama endpoint.
        self.config = {'model_protocol_version': 2, 'interactive': False, 'local_tools': False,
                       'model_transport': 'endpoint', 'model_endpoint': ollama_endpoint(),
                       'binding': {'owner': {'tenant': self.tenant}},
                       'company_statement': {'published': True, 'version': 1, 'guidance': 'Protect trust.'}}
        # Sized as published_model_worker sizes it.
        self.ledger = self.model_ledger(tenant=self.tenant, budget=CAPACITY * (MAX_ROUNDS + 2),
                                        attempts=MAX_ROUNDS + 2)
        self.addCleanup(self.ledger.close)
        self.policy_store = fixture_policy_store(capacity=8)
        self.addCleanup(self.policy_store.close)
        self.gate = SimpleNamespace(db=None)
        self.audit = lambda request: None

    def assemble(self, **changes):
        return assemble({**self.config, **changes}, session=FakeSession(), ledger=self.ledger,
                        audit=self.audit, gate=self.gate, policy_store=self.policy_store)


    def test_an_assistant_worker_drops_every_other_host_tool_and_takes_no_browser(self):
        """ADR 0209 required tests 12, 29, and 32 at the worker: with schedule,
        alert, egress, app, instruction, and personal-skill tools turned on,
        an assistant worker serves only the shared and the answered tools, has no
        context preload, and refuses browser tools."""
        from . import assistant_contract as contract
        from .assistant_tools import SHARED_HOST_TOOLS
        from .firecracker import ProviderDenied
        from .test_assistant_broker import kind_summaries, tool_names
        flags = {name: True for name in ('host_schedule_tools', 'host_desktop_alert_tools',
                                          'host_egress_tools', 'host_app_tools', 'host_bot_instruction_tools',
                                          'host_personal_skill_tools', 'host_file_show_tools',
                                          'host_conversation_history_tools', 'host_voice_status_tools',
                                          'host_attached_skill_tools')}
        owner = {**self.config['binding']['owner'], 'subject': str(uuid4()), 'workspace': str(uuid4())}
        flags['binding'] = {**self.config['binding'], 'owner': owner, 'generation': 3, 'run': str(uuid4())}
        for kind, summary in kind_summaries().items():
            with self.subTest(kind=kind):
                assistant = {'kind': kind, 'key': contract.company_key('secret', self.tenant), 'summary': summary}
                broker = self.assemble(interactive=True, assistant=assistant, host_loop_image=True, **flags).broker
                self.assertLessEqual(set(broker.host_tools), SHARED_HOST_TOOLS | set(tool_names(kind)))
                # ADR 0243 slice 10: an assistant bot's turn can take the host loop.
                self.assertIs(broker.host_loop_image, True)
                self.assertFalse({name for name in broker.host_tools
                                  if name.startswith(('schedule', 'cronjob', 'web', 'browser', 'connector.', 'egress'))})
                self.assertFalse(broker.context_preload)
                with self.assertRaisesRegex(ProviderDenied, 'no browser tools'):
                    assemble({**self.config, 'interactive': True, 'assistant': assistant, **flags},
                             session=FakeSession(), ledger=self.ledger, audit=self.audit, gate=self.gate,
                             policy_store=self.policy_store, host_tools={'browser.navigate': {}})

    def endpoint_mode(self, endpoint=None, **changes):
        return worker_mode({'model_protocol_version': 2, 'model_transport': 'endpoint',
                            'model_endpoint': endpoint or ollama_endpoint(), **changes})

    def test_mode_flags_are_closed_and_cross_checked(self):
        mode = self.endpoint_mode()
        self.assertEqual((mode.protocol_version, mode.interactive, mode.local_tools, mode.delivery_checkpoint,
                          mode.transport), (2, False, False, False, 'endpoint'))
        scripted = worker_mode({'model_protocol_version': 2, 'local_tools': True})
        self.assertEqual((scripted.transport, scripted.endpoint), ('scripted', None))
        for invalid in ({}, {'model_protocol_version': 3}, {'model_protocol_version': '2'},
                        {'interactive': 1}, {'local_tools': 'yes'}, {'delivery_checkpoint': None},
                        {'local_tools': True, 'model_protocol_version': 1},
                        {'local_tools': True, 'model_protocol_version': 2, 'delivery_checkpoint': True}):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                worker_mode(invalid)

    def test_the_local_mode_and_protocol_one_are_removed(self):
        """ADR 0200 amendment 2026-10-21: no worker serves a pinned resident, a
        missing transport, or protocol 1; the scripted fixture names no model."""
        for invalid in ({'model_protocol_version': 2},
                        {'model_protocol_version': 2, 'model_transport': 'local'},
                        {'model_protocol_version': 1, 'model_transport': 'endpoint', 'model_endpoint': ollama_endpoint()},
                        {'model_protocol_version': 2, 'model_transport': 'endpoint', 'model_endpoint': ollama_endpoint(),
                         'local_model': 'qwen3.8:27b-mtp-q4_K_M'},
                        {'model_protocol_version': 2, 'local_tools': True, 'model_transport': 'endpoint',
                         'model_endpoint': ollama_endpoint()},
                        {'model_protocol_version': 2, 'local_tools': True, 'model_transport': 'local'}):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                worker_mode(invalid)
        with self.assertRaises(ProviderDenied):
            self.assemble(model_protocol_version=1)

    def test_profile_selection_matrix(self):
        self.assertIsInstance(select_profile(self.endpoint_mode()), EndpointOllamaProfileV2)
        self.assertIsInstance(select_profile(self.endpoint_mode(interactive=True)), EndpointOllamaProfileV2)
        self.assertIsInstance(select_profile(self.endpoint_mode(ANTHROPIC)), AnthropicProfileV2)
        # ADR 0200: the built-in transports are gone from the worker.
        for removed in ('anthropic-direct', 'default', 'local'):
            with self.subTest(removed=removed), self.assertRaises(ProviderDenied):
                worker_mode({'model_protocol_version': 2, 'model_transport': removed})
        from .bedrock_model import BedrockProfileV2
        self.assertIsInstance(select_profile(self.endpoint_mode(BEDROCK)), BedrockProfileV2)
        scripted = object()
        local = worker_mode({'model_protocol_version': 2, 'local_tools': True})
        self.assertIs(select_profile(local, scripted=scripted), scripted)
        with self.assertRaises(ProviderDenied):
            select_profile(local)


    def test_transport_uses_scripted_fixture_or_checkpoint_only_when_configured(self):
        local = worker_mode({'model_protocol_version': 2, 'local_tools': True})
        from .bedrock_model import BedrockProfileV2
        self.assertIsInstance(select_profile(self.endpoint_mode(BEDROCK)), BedrockProfileV2)
        scripted = object()
        self.assertIs(select_transport(local, object(), gate=self.gate, scripted=scripted), scripted)
        with self.assertRaises(ProviderDenied):
            select_transport(local, object(), gate=self.gate)
        plain = self.endpoint_mode()
        transport = select_transport(plain, select_profile(plain), gate=self.gate)
        self.assertIsInstance(transport, EndpointOllamaTransport)
        self.assertIs(transport.gate, self.gate)
        wrapped = []
        checkpointed = self.endpoint_mode(delivery_checkpoint=True)
        result = select_transport(checkpointed, select_profile(checkpointed), gate=self.gate,
                                  checkpoint=lambda inner: wrapped.append(inner) or 'checkpoint')
        self.assertEqual((result, type(wrapped[0])), ('checkpoint', EndpointOllamaTransport))
        with self.assertRaises(ProviderDenied):
            select_transport(checkpointed, select_profile(checkpointed), gate=self.gate)
        # The delivery fixture proves completion by the host gate: a loopback Ollama endpoint only.
        from .bedrock_model import BedrockTransport
        for endpoint in (ANTHROPIC, LLAMA, BEDROCK, ollama_endpoint(base_url='https://ollama.example.test')):
            with self.subTest(endpoint=endpoint['kind']), self.assertRaises(ProviderDenied):
                self.endpoint_mode(endpoint, delivery_checkpoint=True)
        anthropic = self.endpoint_mode(ANTHROPIC)
        self.assertIsInstance(
            select_transport(anthropic, select_profile(anthropic), gate=self.gate),
            AnthropicTransport,
        )
        bedrock = self.endpoint_mode(BEDROCK)
        self.assertIsInstance(
            select_transport(bedrock, select_profile(bedrock), gate=self.gate),
            BedrockTransport,
        )

    def anthropic_endpoint(self):
        return {'model_transport': 'endpoint', 'model_endpoint': ANTHROPIC}

    def test_anthropic_assembly_requires_and_keeps_the_trusted_resolver(self):
        resolver = lambda grant, request: {'api_key': 'secret', 'provider_workspace': 'ws',
                                           'key_id': 'key', 'key_version': 1}
        assembly = assemble(
            {**self.config, **self.anthropic_endpoint()},
            session=FakeSession(), ledger=self.ledger, audit=self.audit,
            gate=self.gate, policy_store=self.policy_store, credential=resolver,
        )
        self.assertIs(assembly.broker.credential, resolver)
        self.assertIsInstance(assembly.profile, AnthropicProfileV2)
        with self.assertRaises(ProviderDenied):
            self.assemble(**self.anthropic_endpoint())
        with self.assertRaises(ProviderDenied):
            assemble(self.config, session=FakeSession(), ledger=self.ledger,
                     audit=self.audit, gate=self.gate, policy_store=self.policy_store,
                     credential=resolver)

    def test_anthropic_credential_config_uses_only_the_pinned_custody_route(self):
        handle = KEY['handle']
        requests = []
        config = {**self.config, **self.anthropic_endpoint(),
                  'anthropic_credential': {
                      'socket': '/run/model-custody.sock', 'uid': 1234,
                      'api_key_handle': 'custody://' + handle,
                      'provider_workspace': KEY['provider_workspace'], 'key_id': KEY['key_id'],
                      'key_version': KEY['key_version']}}

        def resolve(path, request, *, expected_uid):
            requests.append((path, request, expected_uid))
            import base64
            return base64.b64encode(b'sk-ant-secret').decode()

        credential = configured_model_credential(
            config, worker_mode(config), resolve=resolve)
        run, request_id = str(uuid4()), str(uuid4())
        result = credential({'owner': {'tenant': self.tenant}, 'run': run,
                             'generation': 3},
                            {'request': request_id, 'round': 1})
        self.assertEqual(result['api_key'], 'sk-ant-secret')
        self.assertEqual((requests[0][0], requests[0][2]),
                         ('/run/model-custody.sock', 1234))
        self.assertEqual(requests[0][1], {
            'action': 'resolve', 'handle': handle,
            'binding': {'class': 'model-provider-key',
                        'owner': {'tenant': self.tenant}, 'provider': 'anthropic',
                        'provider_workspace': KEY['provider_workspace'], 'key_id': KEY['key_id'],
                        'key_version': KEY['key_version']},
            'dispatch': run, 'generation': 3, 'request': request_id, 'round': 1,
            'reason': 'model.respond'})
        assembly = assemble(config, session=FakeSession(), ledger=self.ledger,
                            audit=self.audit, gate=self.gate,
                            policy_store=self.policy_store)
        self.assertIsInstance(assembly.broker.credential, AnthropicCredentialResolver)
        for changed in (
                {**config, 'anthropic_credential': {**config['anthropic_credential'],
                                                    'api_key_handle': 'custody://not-a-uuid'}},
                {**self.config, 'anthropic_credential': config['anthropic_credential']},
                {**config, 'model_credential': config['anthropic_credential']},
        ):
            with self.subTest(changed=changed), self.assertRaises(ProviderDenied):
                configured_model_credential(changed, worker_mode(changed), resolve=resolve)

        from .bedrock_model import BedrockCredentialResolver
        import json
        bedrock_secret = json.dumps({
            'mode': 'access_key',
            'access_key_id': 'TESTBEDROCKKEY000001',
            'secret_access_key': 'test-secret',
        }, separators=(',', ':')).encode()
        bedrock_cfg = {
            **self.config, 'model_transport': 'endpoint', 'model_endpoint': BEDROCK,
            'model_credential': config['anthropic_credential'],
        }

        def resolve_bedrock(path, request, *, expected_uid):
            requests.append((path, request, expected_uid))
            import base64
            return base64.b64encode(bedrock_secret).decode()

        bedrock_cred = configured_model_credential(bedrock_cfg, worker_mode(bedrock_cfg), resolve=resolve_bedrock)
        self.assertIsInstance(bedrock_cred, BedrockCredentialResolver)
        resolved_bedrock = bedrock_cred({'owner': {'tenant': self.tenant}, 'run': run, 'generation': 3},
                                        {'request': str(uuid4()), 'round': 1})
        self.assertEqual((resolved_bedrock['access_key_id'], requests[-1][1]['binding']['provider']),
                         ('TESTBEDROCKKEY000001', 'aws-bedrock'))
        with self.assertRaises(ProviderDenied):
            configured_model_credential({**bedrock_cfg, 'anthropic_credential': config['anthropic_credential']},
                                        worker_mode(bedrock_cfg), resolve=resolve_bedrock)

    def test_a_registered_endpoint_key_refuses_a_registry_route(self):
        """ADR 0199: an endpoint resolves exactly the key version it binds."""
        credential_config = {'socket': '/run/model-custody.sock', 'uid': 1234,
                             'api_key_handle': 'custody://' + KEY['handle'],
                             'provider_workspace': KEY['provider_workspace'], 'key_id': KEY['key_id'],
                             'key_version': KEY['key_version'],
                             'registry': {'socket': '/run/model-key-registry.sock', 'uid': 1000}}
        config = {**self.config, **self.anthropic_endpoint(), 'anthropic_credential': credential_config}
        with self.assertRaises(ProviderDenied):
            configured_model_credential(config, worker_mode(config), resolve=lambda *a, **k: None)

    def test_statement_prefers_the_signed_envelope_and_binds_the_tenant(self):
        self.assertEqual(resolve_statement(self.config), self.config['company_statement'])
        key = Ed25519PrivateKey.generate()
        issued = 1_800_000_000.0
        envelope = sign_envelope(key, {
            'kind': 'company-statement', 'schema': 1, 'issuer_incarnation': str(uuid4()),
            'tenant': self.tenant, 'statement': str(uuid4()), 'version': 4, 'authority_revision': 2,
            'guidance': 'Signed guidance.', 'issued_at': issued, 'expires_at': issued + 60})
        public = key.public_key().public_bytes_raw().hex()
        config = {**self.config, 'company_statement_envelope': envelope, 'issuer_public_key': public}
        self.assertEqual(resolve_statement(config, now=issued + 1),
                         {'published': True, 'version': 4, 'guidance': 'Signed guidance.'})
        with self.assertRaises(ProviderDenied):
            resolve_statement({**config, 'binding': {'owner': {'tenant': str(uuid4())}}}, now=issued + 1)
        with self.assertRaises(ProviderDenied):
            resolve_statement({**config, 'issuer_public_key': 'zz'}, now=issued + 1)
        with self.assertRaises(ProviderDenied):
            resolve_statement({k: v for k, v in config.items() if k != 'issuer_public_key'}, now=issued + 1)
        with self.assertRaises(ProviderDenied):
            resolve_statement({'binding': self.config['binding']})

    def test_policy_adapter_emits_closed_published_source_context(self):
        adapter = model_policy_adapter(wall=lambda: 1000.0)
        grant = {'run': str(uuid4()), 'expires_at': 1030.0, 'run_deadline': 1020.0, 'permission_revision': 3}
        context = adapter(grant, {'model': 'synthetic'})
        self.assertEqual(set(context), {
            'dispatch', 'destination', 'ceiling', 'required_capability', 'restriction_revision',
            'current_restriction_revision', 'policy_revisions', 'current_policy_revisions',
            'policy_effect', 'evaluated_at', 'expires_at', 'reevaluate_at'})
        self.assertEqual((context['dispatch'], context['expires_at'], context['reevaluate_at'],
                          context['restriction_revision'], context['policy_revisions']),
                         (grant['run'], 1020.0, 1020.0, 4, {'published-source': 4}))
        self.assertEqual(context['destination'], {'provider': 'host-local', 'model': 'synthetic'})

    def test_broker_attaches_v2_collaborators_only_for_protocol_two(self):
        v2 = self.assemble()
        self.assertIsNotNone(v2.broker.agent_context)
        self.assertIs(v2.broker.policy_store, self.policy_store)
        self.assertIsNotNone(v2.broker.record_alignment)
        self.assertIsInstance(v2.profile, EndpointOllamaProfileV2)
        with self.assertRaises(ProviderDenied):
            build_broker(self.endpoint_mode(), session=FakeSession(),
                         ledger=self.ledger, profile=ollama_profile(), transport=object(), audit=self.audit)

    def test_schedule_tools_are_off_by_default_and_reviewed_automation_when_enabled(self):
        """The launcher enables the schedule tools explicitly; the model
        broker then sees them as guest-called automation, and the required
        reviewer refuses a table without a reviewer at call time as it does for
        connector reads."""
        self.assertEqual(set(self.assemble().broker.host_tools), {'message_agent'})
        self.assertEqual(set(self.assemble(host_schedule_tools=False).broker.host_tools), {'message_agent'})
        # ADR 0316 section 8: the goal report is there where the host runs background jobs, never in a room turn.
        self.assertEqual(set(self.assemble(background_jobs=True).broker.host_tools), {'message_agent', 'goal'})
        self.assertEqual(set(self.assemble(background_jobs=True, room_turn=str(uuid4())).broker.host_tools), {'message_agent'})
        for invalid in ('yes', 1, {'enabled': True}):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                self.assemble(host_schedule_tools=invalid)
        # ADR 0230 slice 8: a private turn schedules with Hermes's cronjob_manage name;
        # a room turn (ADR 0133) keeps the schedule.* tools of its room routines.
        # ADR 0313: routine.report_problem is registered alongside schedule tools and stripped on non-scheduled turns.
        self.assertEqual(set(self.assemble(host_schedule_tools=True).broker.host_tools),
                         {'cronjob_manage', 'message_agent', 'routine.report_problem'})
        tools = self.assemble(host_schedule_tools=True, room_turn=str(uuid4())).broker.host_tools
        self.assertEqual(set(tools), {'message_agent', 'routine.report_problem', 'schedule.propose', 'schedule.list', 'schedule.cancel'})
        tools = {**tools, **self.assemble(host_schedule_tools=True).broker.host_tools}
        self.assertTrue(all(entry['action_class'] == 'automation' and entry['execution'] == 'guest-called'
                            for entry in tools.values()))

    def test_conversation_history_search_is_v2_only_and_can_be_disabled(self):
        tools = self.assemble(host_conversation_history_tools=True, host_voice_status_tools=True).broker.host_tools
        self.assertEqual({name: (tool['action_class'], tool['execution']) for name, tool in tools.items()
                          if name != 'message_agent'},
                         {**{f'conversation_history.{name}': ('connector', 'guest-called') for name in ('read', 'search')},
                          'voice.status': ('connector', 'guest-called')})
        self.assertEqual(set(self.assemble(host_conversation_history_tools=False,
                                           host_voice_status_tools=False).broker.host_tools), {'message_agent'})
        for invalid in ('yes', 1, {}):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                self.assemble(host_conversation_history_tools=invalid)
            with self.subTest(invalid=invalid, tool='voice.status'), self.assertRaises(ProviderDenied):
                self.assemble(host_voice_status_tools=invalid)

    def test_attached_skills_are_v2_only_and_can_be_disabled(self):
        tools = self.assemble(host_attached_skill_tools=True).broker.host_tools
        self.assertEqual(set(tools) - {'message_agent'}, {'attached_skills.list', 'attached_skills.view',
                                      'catalog_skills.search', 'catalog_skills.view'})
        for name, tool in tools.items():
            if name == 'message_agent':
                continue
            self.assertEqual((tool['action_class'], tool['execution'], tool['programmatic_read']),
                             ('connector', 'guest-called', True))
        self.assertEqual(set(self.assemble(host_attached_skill_tools=False).broker.host_tools), {'message_agent'})
        for invalid in ('yes', 1, {}):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                self.assemble(host_attached_skill_tools=invalid)

    def test_a_real_model_starts_new_conversations_from_the_workspace_context(self):
        """ADR 0024 amendment 2026-10-07: only scripted profiles keep their own round one."""
        self.assertTrue(self.assemble().broker.context_preload)
        scripted = assemble({**self.config, 'local_tools': True, 'model_transport': None, 'model_endpoint': None},
                            session=FakeSession(), ledger=self.ledger, audit=self.audit, gate=self.gate,
                            policy_store=self.policy_store, scripted_profile=ollama_profile(),
                            scripted_transport=object())
        self.assertFalse(scripted.broker.context_preload)

    def test_bot_instruction_proposals_are_offered_only_when_enabled(self):
        """ADR 0052 amendment 2026-10-08."""
        self.assertEqual(set(self.assemble(host_bot_instruction_tools=False).broker.host_tools), {'message_agent'})
        tools = self.assemble(host_bot_instruction_tools=True).broker.host_tools
        for key in ('bot.propose_instructions', 'bot.propose_create'):
            self.assertEqual((tools[key]['action_class'], tools[key]['execution']), ('automation', 'guest-called'))
        for invalid in ('yes', 1, {}):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                self.assemble(host_bot_instruction_tools=invalid)

    def test_personal_skill_drafts_are_offered_only_when_enabled(self):
        """ADR 0202 /learn: personal_skills.draft is reviewed automation; no save tool exists."""
        self.assertEqual(set(self.assemble(host_personal_skill_tools=False).broker.host_tools), {'message_agent'})
        tools = self.assemble(host_personal_skill_tools=True).broker.host_tools
        self.assertEqual(set(tools), {'message_agent', 'personal_skills.draft'})
        self.assertEqual((tools['personal_skills.draft']['action_class'], tools['personal_skills.draft']['execution']),
                         ('automation', 'guest-called'))
        for invalid in ('yes', 1, {}):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                self.assemble(host_personal_skill_tools=invalid)


    def test_desktop_alert_tool_is_offered_only_when_enabled(self):
        self.assertEqual(set(self.assemble(host_desktop_alert_tools=False).broker.host_tools), {'message_agent'})
        tool = self.assemble(host_desktop_alert_tools=True).broker.host_tools['desktop.alert']
        self.assertEqual((tool['action_class'], tool['execution']), ('automation', 'guest-called'))
        for invalid in ('yes', 1, {}):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                self.assemble(host_desktop_alert_tools=invalid)
        # docs/editions.md: device tools come from a tool kind. Without one a run whose configuration names a device
        # broker gets no device tool.
        from testing.edition_test_support import no_extensions
        service = {'socket': '/run/device-file-broker.sock', 'uid': 0}
        config = {'host_device_file_tools': service, 'host_device_ssh_tools': service, 'node_dispatch': {},
                  'binding': {'ceiling': ['device:file:read', 'device:ssh:run'], 'run_deadline': 1}}
        mode = SimpleNamespace(protocol_version=2)
        with no_extensions():
            self.assertIsNone(extension_host_tools(config, session=FakeSession(), mode=mode))

    def test_egress_tools_are_off_by_default_and_reviewed_automation_when_enabled(self):
        """ADR 0120: the launcher enables egress.propose and egress.list explicitly; the
        broker sees them as guest-called automation beside the schedule lane."""
        self.assertEqual(set(self.assemble().broker.host_tools), {'message_agent'})
        self.assertEqual(set(self.assemble(host_egress_tools=False).broker.host_tools), {'message_agent'})
        for invalid in ('yes', 1, {'enabled': True}, None):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                self.assemble(host_egress_tools=invalid)
        tools = self.assemble(host_egress_tools=True).broker.host_tools
        self.assertEqual(set(tools) - {'message_agent'}, {'egress.propose', 'egress.list'})
        self.assertTrue(all(tools[name]['action_class'] == 'automation'
                            and tools[name]['execution'] == 'guest-called' for name in tools))
        both = self.assemble(host_egress_tools=True, host_schedule_tools=True).broker.host_tools
        self.assertEqual(set(both), {'egress.propose', 'egress.list', 'cronjob_manage', 'routine.report_problem', 'message_agent'})
        # ADR 0230: the chat host's flag for an image that runs delegate_task;
        # a room turn never delegates.
        self.assertIs(self.assemble().broker.delegation, False)
        self.assertIs(self.assemble(guest_delegation=True).broker.delegation,
                      self.assemble().mode.protocol_version == 2)
        self.assertIs(self.assemble(guest_delegation=True, room_turn=str(uuid4())).broker.delegation, False)
        with self.assertRaises(ProviderDenied):
            self.assemble(guest_delegation='yes')


class HostCatalogFitTests(TestCase):
    """Registry capacity is independent of the model request budget.

    Eligible connectors remain available when the registry exceeds 32 KiB.
    """

    @staticmethod
    def table(prefix, count, size):
        return {f'{prefix}.t{i}': {'declaration': {'type': 'function', 'function': {
            'name': f'{prefix}.t{i}', 'description': 'x' * size,
            'parameters': {'type': 'object', 'properties': {}, 'required': [], 'additionalProperties': False}}},
            'execute': lambda *args: None} for i in range(count)}


    def test_every_published_connector_declaration_passes_the_registry(self):
        """Every Example read with the longest account names, and an MCP
        connector, as the worker publishes them. Long operation descriptions
        once passed 2048 bytes and every turn of such a bot stopped as
        catalog-schema-invalid (iteration 1051)."""
        reads = ['mail.search', 'drive.read']
        from .mcp_tools import DESCRIPTION_LIMIT, tool_record
        from .tool_catalog import validate_registry

        class Session:
            def record_source(self, grant, sequence, record):
                pass

        owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        binding = {'owner': owner, 'generation': 3, 'run': str(uuid4())}
        # The longest label a tool name holds, with the longest address, and
        # labels the name rule refuses as they are (2026-10-21): an
        # address, 60 characters, another script, and two labels whose slugs
        # agree. Each gets its own stable token.
        accounts = [('personal', 'synthetic@example.test'), ('w' * 39, 'c' * 64 + '@' + 'd' * 255),
                    ('ann@example.org', 'ann@example.org'), ('l' * 60, 'long@example.test'),
                    ('Søren-日本', 'soren@example.test'), ('ann+example.org', 'other@example.test'),
                    # The default label from an address keeps its dot (2026-10-21).
                    ('jane.doe', 'jane.doe@example.test')]
        entries = [{'enabled': True, 'provider': 'example', 'socket': '/run/connector.sock', **binding,
                    'operations': reads, 'grant_handle': str(uuid4()),
                    'grant_version': 1, 'account': account, 'account_address': address}
                   for account, address in accounts]
        record = tool_record({'name': 'search', 'description': 'x' * DESCRIPTION_LIMIT,
                              'inputSchema': {'type': 'object', 'properties': {'query': {'type': 'string'}}}})
        entries.append({'enabled': True, 'provider': 'mcp', 'label': 'docs', 'socket': '/run/mcp.sock',
                        **binding, 'grant_handle': None, 'grant_version': None, 'tools': [record],
                        'effects': {'search': 'read'}})
        # ADR 0230: a registered MCP server declares no host tools on any turn.
        from .worker_assembly import native_mcp_labels
        native = {'binding': binding, 'host_connector_tools': entries, 'guest_native_mcp': ['docs', 'other']}
        v2 = SimpleNamespace(protocol_version=2)
        # The guest reaches it with its own client through the route proxy; a label that is not
        # offered names nothing.
        self.assertEqual(native_mcp_labels(native, v2), {'docs'})
        self.assertEqual(native_mcp_labels(native, SimpleNamespace(protocol_version=1)), frozenset())
        with self.assertRaises(ProviderDenied):
            native_mcp_labels({**native, 'guest_native_mcp': ['Docs!']}, v2)
        # The broker admits Hermes's name of each offered operation, declared as the host would.
        from .mcp_tools import declaration as mcp_declaration
        from .worker_assembly import native_mcp_tool_table
        table = native_mcp_tool_table(native, v2)
        self.assertEqual(set(table), {'mcp__docs__search'})
        self.assertEqual(table['mcp__docs__search']['host_name'], 'connector.docs.search')
        self.assertEqual(table['mcp__docs__search']['declaration']['function']['parameters'],
                         mcp_declaration('docs', record)['function']['parameters'])
        self.assertEqual(native_mcp_tool_table(native, SimpleNamespace(protocol_version=1)), {})
        with self.assertRaisesRegex(ProviderDenied, 'binding denied'):
            native_mcp_tool_table({**native, 'binding': {**binding, 'run': str(uuid4())}}, v2)
        declarations = [entry['declaration'] for entry in table.values()]
        # The chat host names the labels only for a generation that booted an image whose revision
        # carries the label; an older guest refuses the field and reaches no MCP server.
        from .worker_assembly import native_mcp_image
        self.assertTrue(native_mcp_image('fc-1.16.1:hermes-native-mcp-v1:hermes-tool-batches-v1:hermes-proxy-mcp-tools-v1'))
        # An image before the bridge accepted proxy MCP tools gets no labels.
        for revision in ('fc-1.16.1:hermes-chat-gmail-v1', 'fc-1.16.1:hermes-native-mcp-v1:ubuntu-2604-v1',
                         'fc-1.16.1:hermes-proxy-mcp-tools-v10', None):
            self.assertFalse(native_mcp_image(revision))
        # ADR 0259: the host's web tools, never under ADR 0194 protection; an unknown provider fails closed.
        from unittest import mock
        from .worker_assembly import native_web_provider
        web = {'guest_web_search': {'provider': 'tavily', 'socket': '/run/web.sock'}}
        self.assertEqual(native_web_provider(web, v2), 'tavily')
        self.assertIsNone(native_web_provider(web, SimpleNamespace(protocol_version=1)))
        self.assertIsNone(native_web_provider({}, v2))
        # docs/editions.md amendment of 2026-11-26: a turn that a model.restrict hook refuses gets no host web search.
        from . import extensions
        with mock.patch.object(extensions, 'required_veto', return_value='restricted') as restricted:
            self.assertIsNone(native_web_provider(web, v2))
        restricted.assert_called_once_with('model.restrict', config=web)
        from .model_class import model_calls
        for refused in ('tavily', {'provider': 'keenable', 'socket': '/run/web.sock'}, {'provider': 'tavily'}):
            with self.subTest(refused=refused), self.assertRaises(ProviderDenied):
                native_web_provider({'guest_web_search': refused}, v2)
        # docs/editions.md: the turn's routing policy comes from a round.admit hook. Community has none: a turn has
        # no route and no model class, and a configuration that names a routing entry refuses.
        from .extensions import NotOffered
        from .worker_assembly import round_settings

        def turn_route(config, mode):
            return round_settings(config, mode)['turn_route']
        endpoint = {'revision': 4, 'kind': 'openai', 'base_url': 'https://lab.example.test'}
        entry = {'schema': 1, 'protection': 'on', 'sovereign_endpoints': [4], 'sovereign_pins': {},
                 'ordinary_sources': []}
        mode = SimpleNamespace(transport='endpoint', endpoint=endpoint)
        external = SimpleNamespace(transport='endpoint', endpoint={**endpoint, 'kind': 'anthropic'})
        with as_open_edition():
            self.assertIsNone(model_calls())
            self.assertEqual((turn_route({}, mode), turn_route({}, external)), (None, None))
            for named in (entry, {**entry, 'extra': 1}):
                with self.subTest(named=named), self.assertRaises(NotOffered):
                    turn_route({'sovereign': named}, mode)
        from . import worker_assembly
        recorded, grant = [], {'owner': {'tenant': 't', 'subject': 's', 'workspace': 'w'}, 'run': 'r'}
        # ADR 0259: the host's web tools keep the Hermes shapes, and each result URL is a source.
        import json
        # A round.admit hook can name further headers of the turn: they go to the model's transport and to each search.
        further = {'X-Further': 'one'}
        with mock.patch('workspaces.extensions.required_contribution', return_value={'request_headers': further}):
            broker = SimpleNamespace(transport=SimpleNamespace(request_headers={}))
            worker_assembly.set_round_settings(broker, {}, mode)
        self.assertEqual((broker.transport.request_headers, broker.request_headers), (further, further))
        with mock.patch('workspaces.extensions.required_contribution',
                        return_value={'request_headers': {'Host': 'x'}}), self.assertRaises(ProviderDenied):
            round_settings({}, mode)
        with mock.patch.object(worker_assembly, 'rpc', return_value={'outcome': 'failed'}) as asked:
            worker_assembly.host_web_tools_factory(web, None, further)().run(grant, 'web_search', {'query': 'q'})
        self.assertEqual(asked.call_args.args[1]['headers'], further)
        tools = worker_assembly.host_web_tools_factory(web, lambda _grant, source: recorded.append(source))()
        found = {'title': 'A', 'url': 'https://a.example.com/x', 'description': 'd', 'position': 1}
        # The source keeps the cleaned title and snippet as plain text; an empty one is left out.
        marked = {'title': '<b>Bold</b> &lt;i&gt;page', 'url': 'https://b.example.com/y',
                  'description': 'Line\u202e one\x00 two', 'position': 2}
        bare = {'title': '<img src=x>', 'url': 'https://c.example.com/z', 'description': '', 'position': 3}
        with mock.patch.object(worker_assembly, 'rpc', return_value={
                'outcome': 'read', 'result': {'data': {'web': [found, marked, bare]}}}) as asked:
            self.assertEqual(json.loads(tools.run(grant, 'web_search', {'query': 'q'})),
                             {'success': True, 'data': {'web': [found, marked, bare]}})
            self.assertEqual(asked.call_args.args[1]['arguments'], {'query': 'q', 'limit': 5})
            self.assertNotIn('headers', asked.call_args.args[1])
            self.assertIn('Nothing ran.', tools.run(grant, 'web_search', {'query': ''}))
            self.assertIn('Nothing ran.', tools.run(grant, 'web_extract', {'urls': ['http://user:pw@a.example.com/']}))
            self.assertEqual(asked.call_count, 1)
        web_source = {'provider': 'web-search', 'operation': 'web.search', 'dispatch': 'r'}
        self.assertEqual(recorded, [{'citation': found['url'], **web_source, 'title': 'A', 'snippet': 'd'},
                                    {'citation': marked['url'], **web_source, 'title': 'Bold page',
                                     'snippet': 'Line one two'},
                                    {'citation': bare['url'], **web_source}])
        page = {'url': 'https://d.example.com/', 'title': 'Page', 'content': 'text', 'error': None}
        with mock.patch.object(worker_assembly, 'rpc', return_value={
                'outcome': 'read', 'result': {'data': {'results': [page]}}}):
            self.assertEqual(json.loads(tools.run(grant, 'web_extract', {'urls': [page['url']]})), {'results': [page]})
        # A read page has a title and no snippet.
        self.assertEqual(recorded[-1], {'citation': page['url'], **web_source, 'title': 'Page'})
        with mock.patch.object(worker_assembly, 'rpc', return_value={'outcome': 'throttled'}):
            self.assertIs(json.loads(tools.run(grant, 'web_search', {'query': 'q'}))['success'], False)
        # Searches and page reads have separate turn budgets of 16 each.
        tools.calls = 16
        with mock.patch.object(worker_assembly, 'rpc') as asked:
            self.assertIs(json.loads(tools.run(grant, 'web_search', {'query': 'q'}))['success'], False)
            asked.assert_not_called()
        with mock.patch.object(worker_assembly, 'rpc', return_value={
                'outcome': 'read', 'result': {'data': {'results': [page]}}}):
            self.assertEqual(json.loads(tools.run(grant, 'web_extract', {'urls': [page['url']]})), {'results': [page]})
        tools.reads = 16
        with mock.patch.object(worker_assembly, 'rpc') as asked:
            self.assertIn('16 web_extract calls', tools.run(grant, 'web_extract', {'urls': [page['url']]}))
            asked.assert_not_called()
        # Concurrent web tool calls enforce the turn budget atomically without overshooting.
        from concurrent.futures import ThreadPoolExecutor
        import threading
        tools.calls = 14
        barrier = threading.Barrier(8)

        def slow_rpc(_sock, _req, **_kw):
            return {'outcome': 'read', 'result': {'data': {'web': [found]}}}

        def run_search(_idx):
            barrier.wait(timeout=2)
            return json.loads(tools.run(grant, 'web_search', {'query': 'concurrent'}))

        with mock.patch.object(worker_assembly, 'rpc', side_effect=slow_rpc) as asked:
            with ThreadPoolExecutor(max_workers=8) as pool:
                outcomes = list(pool.map(run_search, range(8)))
            self.assertEqual(sum(1 for item in outcomes if item.get('success') is True), 2)
            self.assertEqual(sum(1 for item in outcomes if item.get('success') is False), 6)
            self.assertEqual((asked.call_count, tools.calls), (2, 16))
        for declaration in declarations:
            with self.subTest(declaration['function']['name']):
                validate_registry([declaration])
        validate_registry(declarations)


class PromptCacheTenantTests(TestCase):
    def test_the_model_setting_turns_caching_on_with_or_without_thinking_replay(self):
        """ADR 0289: the model's own setting replaced the host's tenant list. A Claude family
        without the old presentation flag caches too, and so does a profile that replays its thinking."""
        from .anthropic_model import AnthropicProfileV2
        from .worker_assembly import model_prompt_cache
        haiku = AnthropicProfileV2(model='claude-haiku-5-5')
        self.assertEqual([model_prompt_cache(haiku, None), model_prompt_cache(haiku, {'kind': 'anthropic'}),
                          model_prompt_cache(haiku, {'kind': 'anthropic', 'prompt_cache': True})], [False, False, True])
        replay = AnthropicProfileV2(model='claude-haiku-5-5')
        replay.preserves_thinking = True
        self.assertTrue(model_prompt_cache(replay, {'kind': 'anthropic', 'prompt_cache': True}))


class SourceRangeTests(TestCase):
    """ADR 0080: one turn sequence; web results are capped and deduplicated inside it."""

    def test_web_results_never_crowd_out_connector_reads(self):
        from .worker_assembly import SOURCE_LIMIT, WEB_SOURCE_CAP, turn_source_recorders

        class Session:
            def __init__(self):
                self.numbers = []

            def record_source(self, grant, number, record):
                self.numbers.append((number, record['provider']))
                self.records.append(record)

        session = Session()
        session.records = []
        connector, web = turn_source_recorders(session, lambda: 1.0)

        def source(provider, citation):
            return {'citation': citation, 'provider': provider, 'operation': 'x', 'dispatch': str(uuid4())}
        # A web source keeps its title and snippet, and gets its read time.
        web({}, {**source('web-search', 'https://example.org/a'), 'title': 'T', 'snippet': 'S', 'other': 1})
        self.assertEqual({key: session.records[0][key] for key in ('title', 'snippet', 'read_at')},
                         {'title': 'T', 'snippet': 'S', 'read_at': 1.0})
        self.assertNotIn('other', session.records[0])
        web({}, source('web-search', 'https://example.org/a'))  # a repeated URL takes no number
        for n in range(80):
            web({}, source('web-search', f'https://example.org/{n}'))
        for n in range(40):
            connector({}, source('example', f'gmail:message/{n}'))
        providers = [provider for _number, provider in session.numbers]
        self.assertEqual(providers.count('web-search'), WEB_SOURCE_CAP)
        self.assertEqual(providers.count('example'), SOURCE_LIMIT - WEB_SOURCE_CAP)
        self.assertEqual([number for number, _ in session.numbers], list(range(1, SOURCE_LIMIT + 1)))
        # Concurrent web source writes assign strictly monotonic unique numbers up to WEB_SOURCE_CAP.
        from concurrent.futures import ThreadPoolExecutor
        concurrent_session = Session()
        concurrent_session.records = []
        _conn, concurrent_web = turn_source_recorders(concurrent_session, lambda: 1.0)
        urls = [f'https://concurrent.example.org/{i % 40}' for i in range(120)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda url: concurrent_web({}, source('web-search', url)), urls))
        self.assertEqual([number for number, _ in concurrent_session.numbers],
                         list(range(1, len(concurrent_session.numbers) + 1)))
        self.assertEqual(len(concurrent_session.numbers), min(40, WEB_SOURCE_CAP))
        self.assertEqual(len({r['citation'] for r in concurrent_session.records}), len(concurrent_session.numbers))
        # Per-turn host MCP session reuse isolates by (tenant, subject, run, label) and evicts on denial.
        from unittest import mock
        from . import worker_assembly
        turn_mcp = worker_assembly._turn_host_mcp_call()
        rpc_calls = []
        replies = [
            {'result': 'r1', 'waiting': False, 'opened': ['s1', '2025-03-26']},
            {'result': 'r2', 'waiting': False, 'opened': ['s1', '2025-03-26']},
            {'result': 'r3', 'waiting': False, 'opened': ['s2', '2025-03-26']},
            {'result': 'r4', 'waiting': False, 'opened': ['s3', '2025-03-26']},
            {'result': 'r5', 'waiting': False, 'opened': [None, None]},
            {'result': 'r6', 'waiting': False, 'opened': ['s4', '2025-03-26']},
            ProviderDenied('boom'),
            {'result': 'r7', 'waiting': False, 'opened': ['s5', '2025-03-26']},
        ]
        def fake_rpc(_sock, req, **_kw):
            rpc_calls.append(dict(req))
            out = replies.pop(0)
            if isinstance(out, Exception):
                raise out
            return out
        grant_a = {'owner': {'tenant': 't1', 'subject': 'u1', 'workspace': 'w1'}, 'run': 'run1'}
        grant_b = {'owner': {'tenant': 't1', 'subject': 'u1', 'workspace': 'w1'}, 'run': 'run2'}
        tool_x = {'socket': '/tmp/mcp.sock', 'label': 'jira', 'tool': 'search'}
        tool_y = {'socket': '/tmp/mcp.sock', 'label': 'linear', 'tool': 'search'}
        with mock.patch('workspaces.service_rpc.rpc', side_effect=fake_rpc):
            self.assertEqual(turn_mcp(grant_a, tool_x, {}, check=lambda: None), 'r1')
            self.assertNotIn('opened', rpc_calls[0])
            self.assertEqual(turn_mcp(grant_a, tool_x, {}, check=lambda: None), 'r2')
            self.assertEqual(rpc_calls[1]['opened'], ['s1', '2025-03-26'])
            # Distinct run and label do not share cached sessions.
            self.assertEqual(turn_mcp(grant_b, tool_x, {}, check=lambda: None), 'r3')
            self.assertNotIn('opened', rpc_calls[2])
            self.assertEqual(turn_mcp(grant_a, tool_y, {}, check=lambda: None), 'r4')
            self.assertNotIn('opened', rpc_calls[3])
            # [None, None] never overwrites or caches a usable session.
            tool_z = {'socket': '/tmp/mcp.sock', 'label': 'empty', 'tool': 'search'}
            self.assertEqual(turn_mcp(grant_a, tool_z, {}, check=lambda: None), 'r5')
            self.assertEqual(turn_mcp(grant_a, tool_z, {}, check=lambda: None), 'r6')
            self.assertNotIn('opened', rpc_calls[5])
            # ProviderDenied evicts cached session so the next call re-opens fresh.
            with self.assertRaises(ProviderDenied):
                turn_mcp(grant_a, tool_x, {}, check=lambda: None)
            self.assertEqual(rpc_calls[6]['opened'], ['s1', '2025-03-26'])
            self.assertEqual(turn_mcp(grant_a, tool_x, {}, check=lambda: None), 'r7')
            self.assertNotIn('opened', rpc_calls[7])
        # Compare-and-delete on ProviderDenied and [None, None] does not clobber a newer session,
        # while [None, None] still evicts a matching stale cached session.
        import threading
        shared_sessions, shared_lock = {}, threading.Lock()
        key_a = ('t1', 'u1', 'run1', 'jira')
        shared_sessions[key_a] = ('s_old', '2025-03-26')
        cas_calls = []

        def cas_rpc(_sock, req, **_kw):
            cas_calls.append(dict(req))
            if len(cas_calls) == 1:
                shared_sessions[key_a] = ('s_fresh', '2025-03-26')
                raise ProviderDenied('boom')
            if len(cas_calls) == 2:
                shared_sessions[key_a] = ('s_newer', '2025-03-26')
                return {'result': '503', 'waiting': False, 'opened': [None, None]}
            return {'result': '503', 'waiting': False, 'opened': [None, None]}

        with mock.patch('workspaces.service_rpc.rpc', side_effect=cas_rpc):
            with self.assertRaises(ProviderDenied):
                worker_assembly.host_mcp_call(grant_a, tool_x, {}, check=lambda: None,
                                              sessions=shared_sessions, sessions_lock=shared_lock)
            self.assertEqual(shared_sessions[key_a], ('s_fresh', '2025-03-26'))
            worker_assembly.host_mcp_call(grant_a, tool_x, {}, check=lambda: None,
                                          sessions=shared_sessions, sessions_lock=shared_lock)
            self.assertEqual(shared_sessions[key_a], ('s_newer', '2025-03-26'))
            worker_assembly.host_mcp_call(grant_a, tool_x, {}, check=lambda: None,
                                          sessions=shared_sessions, sessions_lock=shared_lock)
            self.assertNotIn(key_a, shared_sessions)
