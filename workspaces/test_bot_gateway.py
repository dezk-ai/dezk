from unittest import TestCase
from uuid import uuid4

from .bot_gateway import BotGateway
from .firecracker import ProviderDenied


class BotGatewayTests(TestCase):
    def test_install_preparation_refusal_or_invalid_target_does_not_submit(self):
        from unittest.mock import Mock
        from .skill_install_contract import install_request_text
        content = Mock(side_effect=ProviderDenied('Current policy refused.'))
        gateway = BotGateway(content=content, dispatch=None, history=None)
        body = (self.cookie, self.conversation, str(uuid4()))
        with self.assertRaises(ProviderDenied):
            gateway.skill_install_request(*body, 'skills-sh/anthropics/skills/docx')
        self.assertEqual(content.call_count, 1)
        self.assertEqual(content.call_args.args[0]['action'], 'skill_install_prepare')
        content.reset_mock()
        for value in ('https://example.com/skill', 'name', 'official/../name', 'official/name;tool', 7):
            with self.subTest(identifier=value), self.assertRaises(ProviderDenied):
                gateway.skill_install_request(*body, value)
        content.assert_not_called()
        self.assertIn('"official/skill.name".', install_request_text('official/skill.name'))
        for response in ({}, {'text': 'ok', 'owner': {}}, {'text': 7}):
            content.side_effect = None
            content.return_value = response
            with self.subTest(response=response), self.assertRaises(ProviderDenied):
                gateway.skill_install_request(*body, 'official/name')
        self.assertTrue(all(call.args[0]['action'] == 'skill_install_prepare' for call in content.call_args_list))

    def test_selected_bot_skill_reminder_is_a_normal_owner_turn(self):
        bot = str(uuid4())
        calls = []
        def content(request):
            calls.append(request)
            if request['action'] == 'turn_bot':
                return {'bot': bot, 'bot_version': self.bot_version, 'name': 'Assistant'}
            if request['action'] == 'bot_skills':
                return [{'name': 'pdf', 'description': 'Read PDFs.'}]
            if request['action'] == 'submit':
                return request['request']
            return []
        gateway = BotGateway(content=content,
            dispatch=lambda cookie, conversation, message, bot_version=None: {
                'run': str(uuid4()), 'generation': 2, 'message': message}, history=lambda request: [])
        gateway.skill_remind(self.cookie, self.conversation, str(uuid4()), 'pdf')
        self.assertIn('selected for this agent', next(call['text'] for call in calls if call['action'] == 'submit'))

    def setUp(self):
        self.cookie = 'cookie'
        self.conversation = str(uuid4())
        self.calls = []
        self.bot_version = str(uuid4())
        self.gateway = BotGateway(
            content=self.content,
            dispatch=lambda cookie, conversation, message, bot_version=None: {
                'run': str(uuid4()), 'generation': 2, 'message': message},
            history=lambda request: [],
        )

    def content(self, request):
        self.calls.append(request)
        if request['action'] == 'create':
            return self.conversation
        if request['action'] == 'submit':
            return request['request']
        if request['action'] == 'turn_bot':
            if getattr(self, 'bot_refused', False):
                raise ProviderDenied('Agent not found.')
            return {'bot': str(uuid4()), 'bot_version': self.bot_version, 'name': 'Assistant'}
        return []

    def test_submit_uses_owner_free_content_request_and_dispatch_binding(self):
        request = str(uuid4())
        result = self.gateway.submit(self.cookie, self.conversation, request, 'hello')
        self.assertEqual(result['message'], request)
        self.assertNotIn('owner', self.calls[-1])
        self.assertEqual([call['action'] for call in self.calls], ['turn_bot', 'submit'])
        # An agent without instructions is created and edited; a name stays required.
        self.gateway.bot_create(self.cookie, 'Writer', '')
        self.assertEqual(self.calls[-1], {'action': 'bot_create', 'cookie': self.cookie, 'name': 'Writer', 'instructions': ''})
        self.gateway.bot_update(self.cookie, str(uuid4()), 'Writer', '')
        self.assertEqual(self.calls[-1]['instructions'], '')
        for name, instructions in (('', ''), ('Writer', None), ('Writer', 'x' * 8193)):
            with self.subTest(name=name, instructions=instructions), self.assertRaises(ProviderDenied):
                self.gateway.bot_create(self.cookie, name, instructions)


    def test_feedback_forwards_only_the_closed_owner_free_record(self):
        message = str(uuid4())
        self.assertEqual(self.gateway.feedback(
            self.cookie, self.conversation, message, 'missing-source', 'Needs a citation.'), [])
        self.assertEqual(self.calls[-1], {
            'action': 'feedback', 'cookie': self.cookie, 'conversation': self.conversation,
            'message': message, 'rating': 'missing-source', 'comment': 'Needs a citation.',
        })
        self.assertNotIn('owner', self.calls[-1])


    def test_conversation_search_forwards_only_the_closed_owner_free_record_within_its_limits(self):
        """ADR 0204: the gateway refuses search text or a cursor outside the limits."""
        self.gateway.conversation_search(self.cookie, ' Lisbon ')
        self.assertEqual(self.calls[-1], {'action': 'conversation_search', 'cookie': self.cookie, 'query': ' Lisbon '})
        cursor = f'{self.conversation}:12'
        self.gateway.conversation_search(self.cookie, 'Lisbon', cursor)
        self.assertEqual(self.calls[-1], {'action': 'conversation_search', 'cookie': self.cookie, 'query': 'Lisbon',
                                          'cursor': cursor})
        count = len(self.calls)
        for query, cursor in (('x', None), ('x' * 201, None), (None, None), ('a\u200bb', None),
                              ('Lisbon', 'other'), ('Lisbon', f'{self.conversation}:-2'), ('Lisbon', 7)):
            with self.subTest(query=query, cursor=cursor), self.assertRaises(ProviderDenied):
                self.gateway.conversation_search(self.cookie, query, cursor)
        self.assertEqual(len(self.calls), count)
        self.gateway.routine_inbox(self.cookie)
        self.assertEqual(self.calls[-1], {'action': 'routine_inbox', 'cookie': self.cookie})

    def test_dispatch_binding_mismatch_is_denied(self):
        gateway = BotGateway(content=self.content,
            dispatch=lambda *args, **kw: {'run': str(uuid4()), 'generation': 2, 'message': str(uuid4())},
            history=lambda request: [])
        with self.assertRaises(ProviderDenied):
            gateway.submit(self.cookie, self.conversation, str(uuid4()), 'hello')

    def test_cancel_requires_explicit_host_adapter(self):
        with self.assertRaises(ProviderDenied):
            self.gateway.cancel(self.cookie, str(uuid4()))


class RoomMultiAskGatewayTests(TestCase):
    """ADR 0178: the gateway forwards one to four different bots and a quote only with a bot."""

    def setUp(self):
        self.sent = []
        self.gateway = BotGateway(content=lambda request: self.sent.append(request) or {}, dispatch=None, history=None)
        self.cookie = 'a' * 43

    def post(self, **values):
        return self.gateway.room_post(self.cookie, str(uuid4()), str(uuid4()), 'Compare these.', **values)

    def test_asks_are_bounded_distinct_identifiers_and_a_quote_needs_a_bot(self):
        bots = [str(uuid4()) for _ in range(5)]
        self.post(asks=bots[:4], quote=str(uuid4()))
        self.assertEqual(self.sent[-1]['asks'], bots[:4])
        for asks in (bots, [], [bots[0], bots[0]], 'one', [bots[0], 'not-an-id']):
            with self.subTest(asks=asks), self.assertRaises(ProviderDenied):
                self.post(asks=asks)
        with self.assertRaises(ProviderDenied):
            self.post(quote=str(uuid4()))
        self.assertEqual(len(self.sent), 1)
