import json
from unittest import TestCase
from uuid import uuid4

from .conversation_history_tools import (ConversationHistoryToolExecutor)
from .firecracker import ProviderDenied


class ConversationHistoryToolTests(TestCase):
    def setUp(self):
        self.calls = []
        self.executor = ConversationHistoryToolExecutor(self.content)
        self.grant = {'run': str(uuid4())}
        self.request = {'operation': 'model.respond'}

    def content(self, grant, action, **values):
        self.calls.append((grant, action, values))
        return {'query': values['query'], 'matches': [], 'truncated': False, 'untrusted': True}

    def call(self, arguments, name='conversation_history.search'):
        return self.executor.execute(self.grant, self.request, {
            'id': str(uuid4()), 'name': name, 'arguments': arguments})


    def test_invalid_queries_and_foreign_arguments_fail_closed(self):
        # Invalid arguments search nothing and give a refusal the model can correct.
        for arguments in ({}, {'query': ''}, {'query': 'x', 'limit': 0},
                          {'query': 'x', 'limit': 11}, {'query': 'x', 'extra': True},
                          {'query': 'x' * 257}, ['x'], {'query': 'x', 'kind': 'files'}):
            with self.subTest(arguments=arguments):
                refusal = json.loads(self.call(arguments))
                self.assertEqual((refusal['ran'], refusal['refused']), (False, 'tool-arguments-invalid'))
                self.assertIn('at most 256 bytes', refusal['guidance'])
        self.assertEqual(self.calls, [])
        # dezk-ai/dezk#363: a search reads messages and work log entries; a kind names one of them, and the default sends none.
        for arguments, sent in (({'query': ' x '}, {}), ({'query': 'x', 'kind': 'all'}, {}),
                                ({'query': 'x', 'kind': 'work', 'limit': 2}, {'kind': 'work'})):
            self.call(arguments)
            self.assertEqual(self.calls.pop()[2], {'query': 'x', 'limit': arguments.get('limit', 5), **sent})
        with self.assertRaises(ProviderDenied):
            self.call({'query': 'x'}, name='conversation_history.delete')
