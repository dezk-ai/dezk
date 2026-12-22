"""Real node socket and custody authority guards; no external provider calls."""
from dataclasses import asdict
import os
from pathlib import Path
import tempfile
import threading
import time
from unittest import TestCase
from uuid import uuid4

from .service_rpc import rpc, serve
from .firecracker import ProviderDenied
from .node_authority import (
    AtomicNodeAuthority, NodeAuthorityBinding, NodeAuthorityDocument,
    SubjectAuthority, _canonical,
)
from .node_authority_runtime import NodeAuthorityReadService
from .node_model_registry import NodeModelRegistry, settings_checked
from .model_provider_key_runtime import ModelProviderKeyAuthority
from .test_node_authority import Enforcer


def endpoint(label, model, revision=1, kind='openai', key=None):
    """ADR 0200: a registered endpoint answer; no built-in transport remains."""
    return {'revision': revision, 'label': label, 'kind': kind,
            'base_url': 'https://api.anthropic.com' if kind == 'anthropic' else f'https://{label}.example.test',
            'model': model, 'context_tokens': 131072, 'max_output_tokens': 4096, 'digest': None, 'key': key}


class NodeModelRegistryTests(TestCase):
    def selected(self, label='gpu-vllm', model='qwen3.8-flash-next'):
        return {'tenant': self.binding.tenant, 'revision': 1, 'transport': 'endpoint', 'local_model': None,
                'endpoint': endpoint(label, model)}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.binding = NodeAuthorityBinding(str(uuid4()), str(uuid4()), str(uuid4()))
        self.node = AtomicNodeAuthority(self.binding)
        self.path = str(Path(self.tmp.name) / 'node.sock')
        self.server = serve(self.path, NodeAuthorityReadService(self.node, reader_uids=frozenset({os.getuid()})), os.getgid())
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01})
        self.thread.start()
        self.addCleanup(self.stop)
        self.config = {'socket': self.path, 'server_uid': os.getuid(), 'binding': asdict(self.binding)}
        self.reader = NodeModelRegistry(self.config)
        self.key = {'handle': str(uuid4()), 'binding': {'class': 'model-provider-key',
            'owner': {'tenant': self.binding.tenant}, 'provider': 'anthropic',
            'provider_workspace': 'test', 'key_id': 'test', 'key_version': 1}}
        self.settings = {'selection': None, 'key': {'state': 'never-registered', 'current': None}}
        self.revision = 0
        self.install()

    def stop(self):
        self.server.shutdown()
        self.thread.join(2)
        self.server.server_close()

    def install(self, *, legacy=False):
        self.revision += 1
        now = time.time_ns() // 1_000_000
        self.document = NodeAuthorityDocument(self.binding, self.revision, 0, now, now + 30000, (), (),
            None if legacy else _canonical(self.settings))
        self.node.install(self.document.encode(), Enforcer())

    def test_roundtrip_and_default_are_explicit(self):
        self.assertEqual(NodeAuthorityDocument.decode(self.document.encode()), self.document)
        self.assertIsNone(self.reader.selection(self.binding.tenant))
        self.assertIsNone(self.reader.key(self.binding.tenant))
        self.install(legacy=True)
        with self.assertRaises(ProviderDenied):
            self.reader.key(self.binding.tenant)


    def test_pre_subject_settings_fall_back_to_the_company_selection(self):
        subject = str(uuid4())
        selection = self.selected()
        self.settings['selection'] = selection
        self.revision += 1
        now = time.time_ns() // 1_000_000
        self.document = NodeAuthorityDocument(
            self.binding, self.revision, 0, now, now + 30000,
            (SubjectAuthority(subject, (), (), (), ()),), (), _canonical(self.settings))
        raw = self.document.encode()

        self.node.install(raw, Enforcer())

        self.assertEqual(NodeAuthorityDocument.decode(raw).encode(), raw)
        self.assertEqual(self.reader.selection(self.binding.tenant, subject), selection)

    def test_explicit_subject_map_remains_complete_and_fail_closed(self):
        subject = str(uuid4())
        self.settings['subjects'] = {}
        self.install()
        with self.assertRaises(ProviderDenied):
            self.reader.selection(self.binding.tenant, subject)
        policy = SubjectAuthority(subject, (), (), (), ())
        with self.assertRaisesRegex(ProviderDenied, 'subjects do not match'):
            NodeAuthorityDocument(
                self.binding, self.revision + 1, 0, time.time_ns() // 1_000_000,
                time.time_ns() // 1_000_000 + 30000, (policy,), (),
                _canonical(self.settings))

    def install_subject(self, subject, entry):
        self.install_subjects({subject: entry})

    def install_subjects(self, entries):
        self.settings['subjects'] = entries
        self.revision += 1
        now = time.time_ns() // 1_000_000
        self.document = NodeAuthorityDocument(
            self.binding, self.revision, 0, now, now + 30000,
            tuple(SubjectAuthority(subject, (), (), (), ()) for subject in sorted(entries)),
            (), _canonical(self.settings))
        self.node.install(self.document.encode(), Enforcer())

    def test_a_bot_reads_its_own_pick_and_other_bots_the_subject_default(self):
        # ADR 0083 amendment 2026-10-11: picks are published per bot under the subject.
        subject, bot, other = str(uuid4()), str(uuid4()), str(uuid4())
        default = self.selected()
        pick = self.selected('lab', 'gemma4-26b')
        self.install_subject(subject, {'state': 'selected', 'selection': default, 'bots': {bot: pick}})
        self.assertEqual(self.reader.selection(self.binding.tenant, subject, bot), pick)
        self.assertEqual(self.reader.selection(self.binding.tenant, subject, other), default)
        self.assertEqual(self.reader.selection(self.binding.tenant, subject), default)
        self.assertEqual(self.reader.bot_selections(self.binding.tenant, subject), {bot: pick})
        # ADR 0316: a bot's background jobs use their own pick, then the bot's own pick, then the default.
        third, job_pick = str(uuid4()), self.selected('lab', 'job-model')
        self.install_subject(subject, {'state': 'selected', 'selection': default, 'bots': {bot: pick, other: pick},
                                       'jobs': {bot: job_pick}})
        read = lambda *run, **options: self.reader.selection(self.binding.tenant, subject, *run, **options)
        self.assertEqual([read(bot, job=True), read(other, job=True), read(third, job=True), read(bot)],
                         [job_pick, pick, default, pick])
        # A malformed, empty, unselected or foreign-tenant bot map is refused when published.
        for entry in ({'state': 'selected', 'selection': default, 'jobs': {}},
                      {'state': 'selected', 'selection': default, 'jobs': {bot: {**pick, 'tenant': str(uuid4())}}},
                      {'state': 'unavailable', 'selection': None, 'jobs': {bot: pick}},
                      {'state': 'selected', 'selection': default, 'bots': {}},
                      {'state': 'selected', 'selection': default, 'bots': {'not-a-uuid': pick}},
                      {'state': 'selected', 'selection': default, 'bots': {bot: 'default'}},
                      {'state': 'selected', 'selection': default, 'bots': {bot: {**pick, 'tenant': str(uuid4())}}},
                      {'state': 'unavailable', 'selection': None, 'bots': {bot: pick}}):
            with self.assertRaises(ProviderDenied):
                settings_checked({**self.settings, 'subjects': {subject: entry}}, self.binding.tenant)


    def test_subject_review_model_is_read_by_subject_and_legacy_means_none(self):
        from workspaces.review_model import profile_digest
        subject = str(uuid4())
        published = {'endpoint_revision': str(uuid4()), 'model': 'claude-haiku-4-5-20251001',
                     'profile_digest': profile_digest('claude-haiku-4-5-20251001'),
                     'key': {'handle': str(uuid4()), 'provider_workspace': 'workspace',
                             'key_id': 'first', 'key_version': 1}}
        modes = {'connector': 'required', 'shell': 'advisory'}
        self.install_subject(subject, {'state': 'selected', 'selection': None, 'review': modes,
                                       'review_model': published})
        self.assertEqual(self.reader.turn_settings(self.binding.tenant, subject)['review_model'], published)
        with self.assertRaises(ProviderDenied):
            self.reader.turn_settings(self.binding.tenant, str(uuid4()))
        self.install_subject(subject, {'state': 'selected', 'selection': None, 'review': modes,
                                       'review_model': None})
        self.assertIsNone(self.reader.turn_settings(self.binding.tenant, subject)['review_model'])
        self.install_subject(subject, {'state': 'selected', 'selection': None, 'review': modes})
        self.assertIsNone(self.reader.turn_settings(self.binding.tenant, subject)['review_model'])
        # docs/editions.md decision 2g: the open edition's company prices reach the turn only when the document has them.
        # Without an extension the turn gets no further entry (R9-S).
        from testing.edition_test_support import as_open_edition
        with as_open_edition('hooks'):
            self.assertEqual(list(self.reader.turn_settings(self.binding.tenant, subject)),
                             ['review_modes', 'review_model'])
        own = {'qwen3.8-flash-next': {'input': 1, 'output': 2, 'cache_read': 0, 'cache_write': 1}}
        self.settings['prices'] = own
        self.install_subject(subject, self.settings['subjects'][subject])
        self.assertEqual(self.reader.turn_settings(self.binding.tenant, subject)['prices'], own)
        for bad in ({'prices': {}}, {'prices': {'m': {'input': 1}}},
                    {'prices': own, 'spend': {'revision': 1, 'organization_monthly': None}}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                settings_checked({**self.settings, **bad}, self.binding.tenant)
        del self.settings['prices'], self.settings['subjects']
        self.install()
        self.assertIsNone(self.reader.turn_settings(self.binding.tenant, subject)['review_model'])


    def test_foreign_tenant_epoch_uid_and_unknown_request_deny(self):
        with self.assertRaises(ProviderDenied):
            self.reader.key(str(uuid4()))
        foreign = NodeModelRegistry({**self.config, 'binding': {**asdict(self.binding), 'tenant_epoch': str(uuid4())}})
        with self.assertRaises(ProviderDenied):
            foreign.selection(self.binding.tenant)
        wrong = NodeModelRegistry({**self.config, 'server_uid': os.getuid() + 10000})
        with self.assertRaises(ProviderDenied):
            wrong.key(self.binding.tenant)
        service = NodeAuthorityReadService(self.node, reader_uids=frozenset({os.getuid()}))
        with self.assertRaises(ProviderDenied):
            service.handle({'action': 'node.models', 'minimum_revision': 0}, os.getuid() + 1)
        with self.assertRaises(ProviderDenied):
            rpc(self.path, {'action': 'node.models', 'minimum_revision': 0, 'tenant': self.binding.tenant})

    def test_malformed_states_and_foreign_key_cannot_be_published(self):
        for key in ({'state': 'active', 'current': None}, {'state': 'retired', 'current': self.key},
                    {'state': 'unknown', 'current': None},
                    {'state': 'active', 'current': {**self.key, 'binding': {**self.key['binding'], 'owner': {'tenant': str(uuid4())}}}}):
            with self.subTest(key=key), self.assertRaises(ProviderDenied):
                settings_checked({**self.settings, 'key': key}, self.binding.tenant)
        # An entry of the settings that only an extension's policy.reading hook reads (docs/editions.md amendment of
        # 2026-11-26) is not a key in Community, so it refuses (fail closed); a node reads the open document
        # of its next publication. The suite of an extension reads its entries.
        from testing.edition_test_support import as_open_edition
        with as_open_edition(), self.assertRaises(ProviderDenied):
            settings_checked({**self.settings, 'routing': {'schema': 1}}, self.binding.tenant)


    def test_openai_api_key_is_read_from_its_own_entry_and_never_from_the_bearer(self):
        self.assertIsNone(self.reader.key(self.binding.tenant, 'openai-api'))
        bearer = {'handle': str(uuid4()), 'binding': {**self.key['binding'], 'provider': 'openai', 'key_id': 'bearer'}}
        api = {'handle': str(uuid4()), 'binding': {**self.key['binding'], 'provider': 'openai-api', 'key_id': 'gpt'}}
        self.settings['openai_key'] = {'state': 'active', 'current': bearer}
        self.install()
        # An OpenAI-compatible bearer does not answer for the OpenAI API key.
        self.assertIsNone(self.reader.key(self.binding.tenant, 'openai-api'))
        self.settings['openai_api_key'] = {'state': 'active', 'current': api}
        self.install()
        self.assertEqual(self.reader.key(self.binding.tenant, 'openai-api'), api)
        self.assertEqual(self.reader.key(self.binding.tenant, 'openai'), bearer)
        authority = ModelProviderKeyAuthority(lambda run: {}, tenant=self.binding.tenant,
            allowed_uid=os.getuid(), registry=self.reader.key)
        request = {'operation': 'resolve', 'binding': api['binding'], 'reason': 'model.test'}
        self.assertEqual(authority.handle(request, os.getuid())['profile'], 'registered')
        # The bearer's binding under the OpenAI API provider name is not current.
        with self.assertRaises(ProviderDenied):
            authority.handle({**request, 'binding': {**bearer['binding'], 'provider': 'openai-api'}}, os.getuid())
        self.settings['openai_api_key'] = {'state': 'retired', 'current': None}
        self.install()
        with self.assertRaises(ProviderDenied):
            authority.handle(request, os.getuid())
        self.assertEqual(self.reader.key(self.binding.tenant, 'openai'), bearer)
        with self.assertRaises(ProviderDenied):
            self.reader.key(self.binding.tenant, 'openai-compatible')

    def named(self, version, key_id, *, default=False, state='active', provider='openai'):
        current = {'handle': str(uuid4()), 'binding': {**self.key['binding'], 'provider': provider,
                                                       'key_id': key_id, 'key_version': version}}
        return {'key': str(uuid4()), 'provider': provider, 'default': default, 'state': state,
                'current': current if state == 'active' else None}

    def test_each_named_keys_current_version_is_admitted_over_the_node_socket(self):
        """ADR 0199: the authority admits any named key's current version and
        nothing else; the legacy entry still answers the default key."""
        spark, lab = self.named(1, 'spark', default=True), self.named(2, 'lab')
        self.settings['openai_key'] = {'state': 'active', 'current': spark['current']}
        self.settings['model_keys'] = [spark, lab]
        self.install()
        authority = ModelProviderKeyAuthority(lambda run: {}, tenant=self.binding.tenant, allowed_uid=os.getuid(),
                                              registry=self.reader.key, current_for=self.reader.key_for)
        request = {'operation': 'resolve', 'reason': 'model.test'}
        for item in (spark, lab):
            with self.subTest(key=item['current']['binding']['key_id']):
                self.assertEqual(authority.handle({**request, 'binding': item['current']['binding']},
                                                  os.getuid())['profile'], 'registered')
        self.assertEqual(self.reader.key(self.binding.tenant, 'openai'), spark['current'])
        # An earlier version of a rotated key, and a binding altered in any field, fail closed.
        rotated = self.named(3, 'lab')
        self.settings['model_keys'] = [spark, {**rotated, 'key': lab['key']}]
        self.install()
        for binding in (lab['current']['binding'], {**rotated['current']['binding'], 'key_id': 'other'},
                        {**spark['current']['binding'], 'provider': 'openai-api'}):
            with self.subTest(binding=binding), self.assertRaises(ProviderDenied):
                authority.handle({**request, 'binding': binding}, os.getuid())
        # Without `current_for` the authority keeps the stricter single-key rule.
        legacy = ModelProviderKeyAuthority(lambda run: {}, tenant=self.binding.tenant, allowed_uid=os.getuid(),
                                           registry=self.reader.key)
        with self.assertRaises(ProviderDenied):
            legacy.handle({**request, 'binding': rotated['current']['binding']}, os.getuid())

    def test_a_document_without_named_keys_answers_from_the_legacy_entry_only(self):
        spark = self.named(1, 'spark', default=True)
        self.settings['openai_key'] = {'state': 'active', 'current': spark['current']}
        self.install()
        self.assertEqual(self.reader.key_for(self.binding.tenant, 'openai', 1), spark['current'])
        self.assertIsNone(self.reader.key_for(self.binding.tenant, 'openai-api', 1))

    def test_malformed_named_key_lists_cannot_be_published(self):
        spark, lab = self.named(1, 'spark', default=True), self.named(2, 'lab')
        retired = self.named(3, 'old', state='retired')
        foreign = self.named(4, 'foreign')
        foreign['current']['binding']['owner'] = {'tenant': str(uuid4())}
        cases = {
            'duplicate key': [spark, {**lab, 'key': spark['key']}],
            'duplicate version': [spark, {**lab, 'current': spark['current']}],
            'two defaults': [spark, {**lab, 'default': True}],
            'active without current': [{**lab, 'current': None}],
            'retired with current': [{**retired, 'current': lab['current']}],
            'foreign tenant': [foreign],
            'provider mismatch': [{**lab, 'provider': 'openai-api'}],
            'extra field': [{**lab, 'name': 'lab'}],
            'not a uuid': [{**lab, 'key': 'lab'}],
            'too many': [self.named(n, f'k{n}') for n in range(1, 66)],
        }
        for name, value in cases.items():
            with self.subTest(case=name), self.assertRaises(ProviderDenied):
                settings_checked({**self.settings, 'model_keys': value}, self.binding.tenant)
        self.assertEqual(len(settings_checked({**self.settings, 'model_keys': [spark, lab, retired]},
                                              self.binding.tenant)['model_keys']), 3)
