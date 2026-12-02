"""Real broker discovery against synthetic transport and effect executors."""
import json
from uuid import uuid4

from guest.hermes.catalog import BRIDGE_DECLARATIONS
from .firecracker import ProviderDenied
from testing.model_broker_v2_fixture import ModelBrokerV2Fixture, ToolProfile, BatchTransport, completed, tool_event, text_event
from .tool_catalog import canonical


class CatalogBrokerTests(ModelBrokerV2Fixture):
    async def test_app_publication_guidance_uses_the_eligible_catalog_not_shell_networking(self):
        _, table = self.host_tools(name='app.publish')
        profile = ToolProfile()
        from .model_family import Presentation
        profile.presentation = Presentation('synthetic', 1, host_preload_count=0)
        transport = BatchTransport([completed(text_event('done'))])
        broker = self.broker(transport, profile=profile, host_tools=table)
        broker.turn('trusted')
        await broker.respond_v2('trusted', self.request(tools=list(BRIDGE_DECLARATIONS)),
                                deliver=self.deliver)
        context = transport.calls[0][0]['context']
        self.assertNotIn('app.publish', [tool['function']['name'] for tool in context['tools']])
        self.assertIn('use the built-in app.run tool', context['instructions'])
        self.assertIn('pending request, not a public app', context['instructions'])
        self.assertIn('Guest DNS, outbound access', context['instructions'])


    async def test_invalid_search_shape_returns_bounded_retry_example_without_lookup(self):
        effects, table = self.host_tools(name='browser.navigate')
        ids = [str(uuid4()) for _ in range(2)]
        transport = BatchTransport([
            completed(tool_event(ids[0], 'tool_search',
                                 {'queries': [{'q': 'browser navigate'}], 'limit': 5})),
            completed(tool_event(ids[1], 'tool_search',
                                 {'queries': ['browser navigate'], 'limit': 5})),
        ])
        broker = self.broker(transport, host_tools=table)
        broker.turn('trusted')
        for round_number in (1, 2):
            result = await broker.respond_v2(
                'trusted', self.request(round_number, tools=list(BRIDGE_DECLARATIONS)),
                deliver=self.deliver)
            self.assertEqual(result['outcome'], 'tool_results_required')
        results = [item['record'] for item in self.records
                   if item['record']['type'] == 'tool_result']
        correction = json.loads(results[0]['content'])
        self.assertEqual(correction['error'], 'catalog-query-invalid')
        self.assertEqual(correction['example'], {'queries': ['browser navigate'], 'limit': 5})
        self.assertNotIn('browser.navigate', results[0]['content'])
        self.assertLess(len(results[0]['content'].encode()), 512)
        self.assertEqual(json.loads(results[1]['content'])['results'][0]['matches'][0]['name'],
                         'browser.navigate')
        self.assertEqual(effects, [])

    async def test_invalid_describe_shape_uses_its_own_retry_example(self):
        effects, table = self.host_tools(name='browser.navigate')
        call_id = str(uuid4())
        transport = BatchTransport([completed(tool_event(
            call_id, 'tool_describe', {'names': [{'name': 'browser.navigate'}]}))])
        broker = self.broker(transport, host_tools=table)
        broker.turn('trusted')
        result = await broker.respond_v2(
            'trusted', self.request(tools=list(BRIDGE_DECLARATIONS)),
            deliver=self.deliver)
        self.assertEqual(result['outcome'], 'tool_results_required')
        records = [item['record'] for item in self.records
                   if item['record']['type'] == 'tool_result']
        correction = json.loads(records[0]['content'])
        self.assertEqual(correction['example'], {'names': ['service.action']})
        self.assertEqual(effects, [])


    async def test_candidate_preload_count_bounds_provider_table_and_retains_discovery(self):
        from .model_family import Presentation
        for count in (0, 3, 5):
            fixture = self.subject_fixture()
            table = {}
            for index in range(8):
                _, extra = fixture.host_tools(name=f'files.tool_{index}')
                table.update(extra)
            fixture.prefix['messages'][-1]['content'] = 'Read files.tool_7 and files.tool_6'
            profile = ToolProfile()
            profile.presentation = Presentation('synthetic', 1, host_preload_count=count)
            transport = BatchTransport([completed(text_event('done'))])
            broker = fixture.broker(transport, profile=profile, host_tools=table)
            broker.turn('trusted')
            await broker.respond_v2('trusted', fixture.request(tools=list(BRIDGE_DECLARATIONS)),
                                    deliver=fixture.deliver)
            names = [item['function']['name'] for item in transport.calls[0][0]['context']['tools']]
            self.assertTrue({'tool_search', 'tool_describe', 'tool_call'} <= set(names))
            selected = [name for name in names if name in table]
            self.assertEqual(len(selected), count)
            if count:
                self.assertTrue({'files.tool_7', 'files.tool_6'} <= set(selected))


    async def test_revoked_binding_after_describe_denies_effect(self):
        effects, table = self.host_tools(name='connector.mail.search')
        table['connector.mail.search']['execution'] = 'guest-called'
        call_id = str(uuid4())
        wrapper = {'calls': [{'name': 'connector.mail.search', 'arguments': {'query': 'synthetic'}}]}
        transport = BatchTransport([completed(tool_event(call_id, 'tool_call', wrapper))])
        broker = self.broker(transport, host_tools=table)
        broker.turn('trusted')
        broker._catalog.describe(broker._catalog_owner, {'names': ['connector.mail.search']})
        request = self.request(tools=list(BRIDGE_DECLARATIONS))
        await broker.respond_v2('trusted', request, deliver=self.deliver)
        self.grant['permission_revision'] += 1
        with self.assertRaises(ProviderDenied):
            broker.call_tool('trusted', {
                'operation': 'tool.call', 'schema': 1, 'request': request['request'], 'round': 1,
                'call_id': call_id, 'name': 'tool_call', 'arguments': wrapper})
        self.assertEqual(effects, [])
