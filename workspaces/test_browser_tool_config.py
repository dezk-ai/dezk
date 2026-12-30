"""The published browser-tool seam grants nothing before exclusive activation."""
from copy import deepcopy
from unittest import TestCase, mock
from uuid import uuid4

from .browser_tool_config import browser_tool_configuration, published_browser_tools, worker_entry
from .browser_tool_contract import browser_features
from .firecracker import ProviderDenied


class BrowserToolConfigurationTests(TestCase):
    def setUp(self):
        self.binding = {'owner': {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')},
                        'generation': 3, 'run': str(uuid4()), 'schema': 2,
                        'ceiling': ['bot:dispatch', 'browser:automate', 'model:respond']}
        self.service = {'socket': '/run/agent-platform/browser-tools.sock', 'uid': 0}
        self.enabled = worker_entry(self.binding, self.service)

    def test_default_and_explicit_off_declare_no_tools(self):
        for value in (None, {'enabled': False}):
            self.assertIsNone(published_browser_tools(value, self.binding, protocol_version=2))
        self.assertEqual(browser_tool_configuration(), {'enabled': False})


    def test_closed_schema_rejects_coercion_and_injected_fields(self):
        invalid = [True, {}, {'enabled': 1}, {'enabled': False, 'window': str(uuid4())},
                   {**self.enabled, 'window': str(uuid4())},
                   {**self.enabled, 'reviewer': {'decision': 'pass'}},
                   {**self.enabled, 'hostname_document': {}},
                   {**self.enabled, 'generation': True},
                   {**self.enabled, 'generation': 0},
                   {**self.enabled, 'service': {'socket': 'relative.sock', 'uid': 0}},
                   {**self.enabled, 'service': {'socket': '/s.sock', 'uid': -1}},
                   {**self.enabled, 'service': {'socket': '/s.sock', 'uid': 0, 'window': 'x'}},
                   {**self.enabled, 'owner': {**self.binding['owner'], 'extra': 'field'}}]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                browser_tool_configuration(value)

    def test_relay_features_are_closed_and_select_the_declared_tools(self):
        five = ['browser.click', 'browser.find', 'browser.navigate', 'browser.read', 'browser.type']
        self.assertEqual(browser_features(None), [])
        no_image = worker_entry(self.binding, self.service, features=browser_features(None))
        self.assertEqual(sorted(published_browser_tools(no_image, self.binding, protocol_version=2)), five)
        self.assertNotIn('features', self.enabled)
        self.assertEqual(sorted(published_browser_tools(self.enabled, self.binding, protocol_version=2)),
                         five)
        v2 = worker_entry(self.binding, self.service, features=['browser-console-v2'])
        tools = published_browser_tools(v2, self.binding, protocol_version=2)
        self.assertEqual(sorted(set(tools) - set(five)), ['browser.back', 'browser.dialog', 'browser.press',
                                                          'browser.reload', 'browser.scroll', 'browser.select',
                                                          'browser.snapshot', 'browser.tab', 'browser.tabs'])
        read = tools['browser.read']['declaration']['function']['parameters']
        self.assertEqual(sorted(read['properties']), ['part'])
        press = tools['browser.press']['declaration']['function']['parameters']['properties']['key']
        self.assertEqual(press['enum'][:3], ['Enter', 'Tab', 'Shift+Tab'])
        self.assertEqual(len(press['enum']), 15)
        combined = worker_entry(self.binding, self.service,
                                features=browser_features('fc:browser-console-v3:browser-console-v2'))
        combined_tools = published_browser_tools(combined, self.binding, protocol_version=2)
        self.assertEqual(set(combined_tools), set(tools))
        self.assertIn('ref', combined_tools['browser.type']['declaration']['function']['parameters']['properties'])
        for entry in tools.values():
            self.assertEqual((entry['action_class'], entry['review']), ('computer-use', 'executor'))
        from .model_broker import ModelBroker
        self.assertEqual(sorted(ModelBroker._host_tools_checked(tools)), sorted(tools))
        # Every tool whose result can carry page content gets a provenance source.
        from .tool_provenance import BROWSER_PAGE_CONTENT_TOOLS
        self.assertEqual(set(tools) - BROWSER_PAGE_CONTENT_TOOLS, {'browser.navigate'})
        # ADR 0230 slice 10: browser-hermes-names-v1 renames the tools with a Hermes equivalent.
        hermes = worker_entry(self.binding, self.service,
                              features=['browser-console-v2', 'browser-hermes-names-v1'])
        renamed = published_browser_tools(hermes, self.binding, protocol_version=2)
        self.assertEqual(len(renamed), len(tools))
        self.assertEqual(sorted(name for name in renamed if '_' in name), [
            'browser_back', 'browser_click', 'browser_dialog', 'browser_find', 'browser_navigate', 'browser_press',
            'browser_read', 'browser_reload', 'browser_scroll', 'browser_select', 'browser_snapshot', 'browser_tab',
            'browser_tabs', 'browser_type'])
        self.assertEqual(sorted(ModelBroker._host_tools_checked(renamed)), sorted(renamed))
        self.assertEqual(set(renamed) - BROWSER_PAGE_CONTENT_TOOLS, {'browser_navigate'})
        # An unknown, empty, unsorted or repeated feature list fails closed.
        for features in (['browser-console-v9'], ['browser-console-v3'], ['browser-hermes-names-v1'], [], ['browser-console-v2', 'browser-console-v2'],
                         'browser-console-v2', [7]):
            with self.subTest(features=features), self.assertRaises(ProviderDenied):
                browser_tool_configuration({**self.enabled, 'features': features})


    def test_foreign_owner_generation_or_run_denied(self):
        for key in ('owner', 'generation', 'run'):
            foreign = deepcopy(self.binding)
            foreign[key] = ({**foreign['owner'], 'subject': str(uuid4())} if key == 'owner'
                            else 4 if key == 'generation' else str(uuid4()))
            with self.subTest(key=key), self.assertRaisesRegex(ProviderDenied, 'binding denied'):
                published_browser_tools(self.enabled, foreign, protocol_version=2)
        with self.assertRaisesRegex(ProviderDenied, 'binding denied'):
            published_browser_tools(self.enabled, self.binding, protocol_version=1)

    def test_tools_are_declared_only_for_an_owner_bound_bot_dispatch(self):
        for ceiling in (None, [], ['browser:automate', 'model:respond'], 'browser:automate'):
            binding = {**self.binding, 'ceiling': ceiling}
            if ceiling is None:
                binding.pop('ceiling')
            with self.subTest(ceiling=ceiling):
                self.assertIsNone(published_browser_tools(self.enabled, binding, protocol_version=2))
        tools = published_browser_tools(self.enabled, self.binding, protocol_version=2)
        self.assertEqual(set(tools), {'browser.navigate', 'browser.read', 'browser.find',
                                      'browser.click', 'browser.type'})
        without_legacy_entitlement = {**self.binding, 'ceiling': ['bot:dispatch', 'model:respond']}
        self.assertEqual(set(published_browser_tools(self.enabled, without_legacy_entitlement,
                                                      protocol_version=2)), set(tools))


class BrowserToolActivationTests(TestCase):
    """Legacy paths/static policy cannot activate any published browser tool."""

    setUp = BrowserToolConfigurationTests.setUp

    def test_complete_legacy_dependencies_never_declare_tools_or_contact_paths(self):
        # The fields of the former dependency form (formerly DEPENDENCY_FIELDS of browser_tool_config.py).
        dependencies = {key: mock.Mock() for key in (
            'guardian_socket', 'vsock_path', 'audit_socket', 'review_store', 'policy_store',
            'policy_context', 'action_reviewer', 'hostname_document')}
        dependencies.update(guardian_socket='/trusted/guard.sock',
                            audit_socket='/trusted/audit.sock', vsock_path='/trusted/browser.vsock')
        for document in (None, {}, {'decision': 'allow'}):
            with self.subTest(document=document), mock.patch('workspaces.service_rpc.rpc') as rpc, \
                    mock.patch('workspaces.browser_console.BrowserConsole') as console:
                with self.assertRaisesRegex(ProviderDenied, 'activation dependencies unavailable'):
                    published_browser_tools(self.enabled, self.binding, protocol_version=2,
                        dependencies={**dependencies, 'hostname_document': document})
                rpc.assert_not_called()
                console.assert_not_called()
