"""ADR 0052 amendment 2026-10-08: the bot.propose_instructions host tool."""
import json
from unittest import TestCase
from uuid import uuid4

from .bot_tools import BotToolExecutor, bot_host_tools
from .firecracker import ProviderDenied


class BotToolTests(TestCase):
    def setUp(self):
        self.calls = []
        self.answer = {'id': str(uuid4()), 'state': 'pending'}

        def content(grant, action, **values):
            self.calls.append((grant, action, values))
            return self.answer
        self.tool = bot_host_tools(BotToolExecutor(content))['bot.propose_instructions']

    def run_tool(self, arguments):
        return json.loads(self.tool['execute']({'run': 'r'}, {}, {'name': 'bot.propose_instructions',
                                                                  'arguments': arguments}))

    def test_the_tool_is_reviewed_automation_that_only_proposes(self):
        self.assertEqual((self.tool['action_class'], self.tool['execution']), ('automation', 'guest-called'))
        self.assertIn('changes nothing', self.tool['declaration']['function']['description'])
        self.assertEqual(self.run_tool({'mode': 'append', 'text': 'Be brief.', 'reason': 'Asked.'}), self.answer)
        self.assertEqual(self.calls, [({'run': 'r'}, 'bot.propose_instructions',
                                       {'mode': 'append', 'text': 'Be brief.', 'reason': 'Asked.'})])

    def test_bad_arguments_are_refused_before_the_host(self):
        for arguments in ({'mode': 'append', 'text': 'x'}, {'mode': 'append', 'text': 'x', 'reason': 'y', 'tools': []},
                          {'mode': 'append', 'text': 'x' * 9000, 'reason': 'y'}, {'mode': 'merge', 'text': 'x', 'reason': 'y'},
                          {'mode': 'replace', 'text': 1, 'reason': 'y'}):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.run_tool(arguments), {'refused': 'invalid-arguments'})
        self.assertEqual(self.calls, [])

    def test_a_malformed_host_answer_fails_closed(self):
        for answer in ({'id': 'x', 'state': 'pending'}, {'refused': 'whatever'}, {'state': 'approved'}, []):
            self.answer = answer
            with self.subTest(answer=answer), self.assertRaises(ProviderDenied):
                self.run_tool({'mode': 'append', 'text': 'Be brief.', 'reason': 'Asked.'})
