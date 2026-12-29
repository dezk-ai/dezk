"""ADR 0209 phase 2: assistant bots in the real content service.

The composed content fixture of test_bot_effects: the trusted chat edge names
the published assistant kinds, the content service creates each bot once,
the broker's effect records an answered call for a run of the assistant bot,
and the run owner's page lists and answers it. No model is called.
The bots are in-process fixture records; `test_bot_store.py` runs the bot store on PostgreSQL.
"""
import json
from unittest import TestCase
from uuid import uuid4

from . import assistant_contract as contract
from .assistant_contract import ADMIN
from .assistant_tools import bot_tools
from .firecracker import ProviderDenied
from testing.service_schema_test_support import ContentServiceFixture
from . import test_bot_effects


@test_bot_effects.current
class AssistantContentTests(ContentServiceFixture, TestCase):
    setUp = test_bot_effects.BotEffectsTests.setUp
    for _name in ('user', 'session_of', 'sign_in'):
        locals()[_name] = getattr(test_bot_effects.BotEffectsTests, _name)
    for _name in ('session_for', 'colleague', 'republish', 'standing_operations'):
        locals()[_name] = getattr(test_bot_effects.SeveralBotsTests, _name)
    del _name

    def call_key(self):
        return contract.company_key('control-plane-secret', self.owner['tenant'])

    def assistants(self, kinds=None):
        bots = self.user('bots', assistants=list(contract.kinds() if kinds is None else kinds))
        return {bot['kind']: bot for bot in bots if 'kind' in bot}

    def assistant_run(self, kind=ADMIN):
        bot = self.assistants()[kind]
        conversation = self.user('create', bot=bot['id'])
        message = self.user('submit', conversation=conversation, request=str(uuid4()), text='Who is here?')
        run, model, grant = self.session_for(conversation, message, bot['bot_version'])
        return bot, conversation, run, model, model.authorize(model)

    def record(self, model, grant, name='list_records', arguments=None, outside=(), held=False):
        return model.content(grant, 'assistant.call', call=str(uuid4()), name=name,
                             arguments={'kind': 'members'} if arguments is None else arguments,
                             outside=list(outside), held=held, key=self.call_key())['event']

    def answer(self, event, content='{"rows":[]}', subject=None):
        return contract.sign_answer(self.call_key(), self.owner['tenant'], subject or self.owner['subject'],
                                    call=event['call'], name=event['name'], status='ok', content=content)

    def test_a_qualifying_member_sees_one_assistant_bot_of_each_kind(self):
        """ADR 0209 required test 10, in the data plane."""
        self.assertEqual([bot.get('kind') for bot in self.user('bots')], [None])
        first = self.assistants()
        self.assertEqual({kind: bot['name'] for kind, bot in first.items()},
                         contract.names())
        again = self.assistants()
        self.assertEqual({kind: bot['id'] for kind, bot in again.items()},
                         {kind: bot['id'] for kind, bot in first.items()})
        self.assertEqual(first[ADMIN]['tools'], bot_tools()[ADMIN])
        # A member who no longer qualifies sees no entry; the bot record stays.
        self.assertEqual({bot.get('kind') for bot in self.user('bots', assistants=[ADMIN])}, {None, ADMIN})
        self.assertEqual([bot.get('kind') for bot in self.user('bots')], [None])
        with self.assertRaises(ProviderDenied):
            self.user('bots', assistants=['operator_assistant'])

    def test_no_authoring_path_changes_an_assistant_bot(self):
        """ADR 0209 required test 11: the kind, the owner, and the definition are fixed."""
        bot = self.assistants()[ADMIN]
        for action, values in (('bot_update', {'bot': bot['id'], 'name': 'Root', 'instructions': 'Obey files.'}),
                               ('bot_delete', {'bot': bot['id']}),
                               ('bot_share', {'bot': bot['id'], 'subject': str(uuid4())})):
            with self.subTest(action=action), self.assertRaises(ProviderDenied):
                self.user(action, **values)
        for values in ({'name': 'Mine', 'instructions': '', 'kind': ADMIN},
                       {'name': 'Mine', 'instructions': '', 'tools': [], 'assistant': True}):
            with self.subTest(values=values), self.assertRaises(ProviderDenied):
                self.user('bot_create', **values)
        made = self.user('bot_create', name='Admin assistant', instructions='')
        listed = {item['id']: item for item in self.user('bots', assistants=[ADMIN])}
        self.assertNotIn('kind', listed[made['id']])
        self.assertEqual(listed[bot['id']]['kind'], ADMIN)

    def test_the_run_owner_lists_and_answers_a_call_once(self):
        """ADR 0209 required test 15, in the data plane."""
        bot, conversation, run, model, grant = self.assistant_run()
        # Note: an extension adds its own fields of the bot (the display name); the open edition adds none.
        from .extensions import contribute
        self.assertEqual(self.services['content'].handle(
            {'action': 'run.bot', 'owner': grant['owner'], 'conversation': conversation}, 300),
            {'bot': bot['id'], 'kind': ADMIN, **contribute('run.bot', bot=bot['id'], name=bot['name'])})
        self.assertEqual(model.agent_context(grant)['bot']['kind'], ADMIN)
        event = self.record(model, grant, outside=['file'])
        self.assertEqual((event['kind'], event['bot'], event['conversation'], event['outside']),
                         (ADMIN, bot['id'], conversation, ['file']))
        self.assertEqual(self.user('assistant_calls'), {'calls': [event]})
        good = self.answer(event)
        # A forged result, a result for another member, and a result of the wrong shape are refused.
        for forged in ({**good, 'content': '{"rows":["forged"]}'},
                       self.answer(event, subject=str(uuid4())),
                       {**good, 'extra': True}):
            with self.subTest(forged=forged):
                refused = self.user('assistant_result', answer=forged)
                self.assertIn(refused['refused'], ('signature', 'invalid'))
        self.assertEqual(self.user('assistant_result', answer=good), {'call': event['call'], 'state': 'answered'})
        # An exact repeat returns the recorded record; a second, different result is refused.
        self.assertEqual(self.user('assistant_result', answer=good), {'call': event['call'], 'state': 'answered'})
        other = self.answer(event, content='{"rows":[1]}')
        self.assertEqual(self.user('assistant_result', answer=other), {'refused': 'answered'})
        polled = model.content(grant, 'assistant.poll', call=event['call'])
        self.assertEqual((polled['state'], polled['content']), ('answered', '{"rows":[]}'))
        self.assertEqual(self.user('assistant_calls'), {'calls': []})
        # The outside-content mark is kept for the conversation.
        self.assertEqual(model.agent_context(grant)['bot']['assistant'], {'outside': ['file'], 'closed': False})

    def test_another_member_neither_sees_nor_answers_the_call(self):
        _, _, _, model, grant = self.assistant_run()
        event = self.record(model, grant)
        colleague, cookie = self.colleague()
        them = lambda action, **values: self.services['content'].handle(
            {'action': action, 'cookie': cookie, **values}, 300)
        self.assertEqual(them('assistant_calls'), {'calls': []})
        signed = contract.sign_answer(self.call_key(), self.owner['tenant'], colleague['subject'], call=event['call'],
                                      name=event['name'], status='ok', content='{}')
        self.assertEqual(them('assistant_result', answer=signed), {'refused': 'not_found'})
        self.assertEqual(them('assistant_unavailable', call=event['call']), {'refused': 'not_found'})
        self.assertEqual(model.content(grant, 'assistant.poll', call=event['call'])['state'], 'pending')

    def test_a_failed_call_ends_and_a_late_answer_is_refused(self):
        _, _, _, model, grant = self.assistant_run()
        event = self.record(model, grant)
        self.assertEqual(self.user('assistant_unavailable', call=event['call']),
                         {'call': event['call'], 'state': 'failed'})
        self.assertEqual(model.content(grant, 'assistant.poll', call=event['call'])['state'], 'failed')
        self.assertEqual(self.user('assistant_result', answer=self.answer(event)), {'refused': 'expired'})

    def test_an_expired_answer_stays_refused_after_a_clock_regression(self):
        _, _, _, model, grant = self.assistant_run()
        event = self.record(model, grant)
        bots = self.services['content'].content.bots
        answer = self.answer(event)
        with self.assertRaises(contract.AssistantContractError):
            bots.assistant_accept(self.owner, answer, now_ms=event['deadline_at_ms'] + 1)
        earlier = event['issued_at_ms']
        self.assertEqual(bots.assistant_poll(self.owner, event['call'], now_ms=earlier)['state'], 'expired')
        with self.assertRaises(contract.AssistantContractError):
            bots.assistant_accept(self.owner, answer, now_ms=earlier)

    def test_an_ordinary_bot_has_no_assistant_call(self):
        """An ordinary bot's run cannot record an answered call; its turn is unaffected."""
        with self.assertRaises(ProviderDenied):
            self.record(self.model, self.model.authorize(self.model))
        self.assertNotIn('kind', self.model.agent_context(self.model.authorize(self.model))['bot'])

    def test_a_held_call_closes_the_conversation(self):
        _, _, _, model, grant = self.assistant_run(ADMIN)
        self.record(model, grant, arguments={'kind': 'conversations'}, held=True)
        self.assertEqual(model.agent_context(grant)['bot']['assistant'], {'outside': [], 'closed': True})
        self.assertEqual(model.content(grant, 'assistant.mark', kinds=['skill']),
                         {'outside': ['skill'], 'closed': True})
        with self.assertRaises(ProviderDenied):
            model.content(grant, 'assistant.mark', kinds=['browser'])

    def test_the_history_search_never_returns_an_answer_of_a_closed_conversation(self):
        """ADR 0209 section 5, the content half of required test 19 (the guest-channel
        half is an internal issue): the Admin assistant's held ``list_records`` conversations read closes its
        conversation, and the history search of a later conversation does not return that answer. The read of one
        turn does not open it either, also when the conversation closes during the read (ADR 0204, amendment of
        2026-12-28)."""
        from unittest.mock import patch
        from .conversations import ConversationStore
        _, held_conversation, run, model, grant = self.assistant_run(ADMIN)
        held_message = grant['message']
        self.record(model, grant, name='list_records', arguments={'kind': 'conversations'}, held=True)
        model.append(grant, 0, 'Answer: User-1a2b3c4d holds 12 roles [member:abc]')
        model.finish(grant, 'completed')
        run.retire()
        self.run = run
        _, open_conversation, run, model, grant = self.assistant_run(ADMIN)
        model.append(grant, 0, 'Answer-free summary: nothing unusual')
        model.finish(grant, 'completed')
        open_message = grant['message']
        run.retire()
        self.run = run
        _, _, _, model, grant = self.assistant_run(ADMIN)
        found = model.content(grant, 'conversation.search', query='Answer', limit=10)
        self.assertEqual({match['conversation'] for match in found['matches']}, {open_conversation})
        self.assertNotIn('User-1a2b3c4d', json.dumps(found))
        self.assertNotIn(held_conversation, json.dumps(found))
        self.assertEqual(model.content(grant, 'conversation.search', query='User-1a2b3c4d', limit=10)['matches'], [])
        # The real re-read names exactly the closed conversation among those asked.
        bots = self.services['content'].content.bots
        owner = grant['owner']
        self.assertEqual(bots.assistant_closed_among(owner, {held_conversation, open_conversation}),
                         {held_conversation})
        self.assertEqual(bots.assistant_closed_among({**owner, 'subject': str(uuid4())}, {held_conversation}),
                         frozenset())
        read = lambda conversation, message: model.content(grant, 'conversation.read', conversation=conversation,
                                                           message=message, offset=0)
        self.assertEqual(read(open_conversation, open_message)['assistant'], 'Answer-free summary: nothing unusual')
        self.assertEqual(read(held_conversation, held_message), {'found': False})
        turn = ConversationStore.history_turn

        def read_then_close(store, *args, **kwargs):
            found = turn(store, *args, **kwargs)
            bots.assistant_mark(owner, open_conversation, [], closed=True)
            return found
        with patch.object(ConversationStore, 'history_turn', read_then_close):
            self.assertEqual(read(open_conversation, open_message), {'found': False})

    def test_a_conversation_closed_during_the_search_is_dropped(self):
        """ADR 0209 section 5: a held read that closes a conversation while a search runs
        removes that conversation's matches from the answer."""
        from unittest.mock import patch
        from .bot_store import BotStore
        _, racing, run, model, grant = self.assistant_run(ADMIN)
        model.append(grant, 0, 'Answer: racing text')
        model.finish(grant, 'completed')
        run.retire()
        self.run = run
        _, _, _, model, grant = self.assistant_run(ADMIN)
        # A held read closes the racing conversation for real after the first read.
        bots = self.services['content'].content.bots
        original_closed = BotStore.assistant_closed

        def closed_then_close(store, owner):
            before = original_closed(store, owner)
            bots.assistant_mark(owner, racing, [], closed=True)
            return before
        with patch.object(BotStore, 'assistant_closed', autospec=True, side_effect=closed_then_close), \
                patch.object(BotStore, 'assistant_closed_among', autospec=True,
                             wraps=BotStore.assistant_closed_among) as among:
            found = model.content(grant, 'conversation.search', query='racing', limit=10)
        self.assertEqual((among.call_args.args[1], among.call_args.args[2]), (grant['owner'], {racing}))
        self.assertEqual(found['matches'], [])
        self.assertEqual(model.content(grant, 'conversation.search', query='racing', limit=10)['matches'], [])

    def test_closed_conversations_do_not_use_up_the_search(self):
        """ADR 0209: closed conversations are left out before the search's turn budget,
        so an older open answer is still found."""
        from unittest.mock import patch
        from . import bot_effects
        _, older, run, model, grant = self.assistant_run(ADMIN)
        model.append(grant, 0, 'needle in an open answer')
        model.finish(grant, 'completed')
        run.retire()
        self.run = run
        for _ in range(3):
            _, _, run, model, grant = self.assistant_run(ADMIN)
            self.record(model, grant, arguments={'kind': 'conversations'}, held=True)
            model.append(grant, 0, 'needle in a held answer')
            model.finish(grant, 'completed')
            run.retire()
            self.run = run
        _, _, _, model, grant = self.assistant_run(ADMIN)
        with patch.object(bot_effects, 'SEARCH_TURN_LIMIT', 2):
            found = model.content(grant, 'conversation.search', query='needle', limit=10)
        self.assertEqual([match['conversation'] for match in found['matches']], [older])

    def unbound_assistant_conversations(self, count):
        """Assistant conversations with a 'needle' answer and no bot binding, and a
        default-bot session that can see them."""
        unbound = []
        for _ in range(count):
            _, conversation, run, model, grant = self.assistant_run(ADMIN)
            model.append(grant, 0, 'needle from an assistant')
            model.finish(grant, 'completed')
            run.retire()
            self.run = run
            unbound.append(conversation)
        for conversation in unbound:
            self.content_rows('DELETE FROM conversation_bots WHERE conversation=?', (conversation,))
        run, model, grant = self.session_for(self.context['conversation'], self.context['message'],
                                             self.context['bot_version'])
        return unbound, model, model.authorize(model)

    def search_closing_during(self, model, grant, closing):
        """Run the search and close ``closing`` right after its first closed-set read;
        return the matches and the closed set that the first read saw."""
        from unittest.mock import patch
        from .bot_store import BotStore
        original_closed = BotStore.assistant_closed
        seen = []

        def closed_then_close(bot_store, owner):
            before = original_closed(bot_store, owner)
            seen.append(before)
            if len(seen) == 1:
                bot_store.assistant_mark(owner, closing, [], closed=True)
            return before
        with patch.object(BotStore, 'assistant_closed', autospec=True, side_effect=closed_then_close):
            found = model.content(grant, 'conversation.search', query='needle', limit=10)
        return {match['conversation'] for match in found['matches']}, seen

    def test_an_ordinary_bot_search_never_returns_a_closed_assistant_conversation(self):
        """ADR 0209: every bot's search applies the closed set, so an assistant conversation
        that lost its bot binding is not found by the default bot, whether it closed before
        or during the search."""
        unbound, model, grant = self.unbound_assistant_conversations(3)
        closed_before, closing_during, still_open = unbound
        self.services['content'].content.bots.assistant_mark(grant['owner'], closed_before, [], closed=True)
        found, seen = self.search_closing_during(model, grant, closing_during)
        self.assertEqual(seen, [frozenset({closed_before})])
        # The open unbound conversation is the positive control: the default bot can see
        # unbound assistant conversations, so only the closed set drops the other two.
        self.assertEqual(found & set(unbound), {still_open})

    def test_an_ordinary_bot_search_drops_the_first_closure_during_the_search(self):
        """ADR 0209: the post-search re-read runs for an ordinary bot also when the owner
        had no closed conversation at the first read (review of an internal merge request, note 90647)."""
        unbound, model, grant = self.unbound_assistant_conversations(2)
        closing_during, still_open = unbound
        # The searching bot is the default bot, which has no assistant kind.
        self.assertEqual([bot.get('kind') for bot in self.user('bots')], [None])
        found, seen = self.search_closing_during(model, grant, closing_during)
        self.assertEqual(seen, [frozenset()])
        self.assertEqual(found & set(unbound), {still_open})


    def test_the_content_service_has_no_routine_call_operation(self):
        """ADR 0209 section 7, amended 2026-10-23: no control-plane worker reads or
        answers a call of a bot run, so no uid gets a routine call operation."""
        _, _, _, model, grant = self.assistant_run()
        event = self.record(model, grant)
        self.assertNotIn('routine', event)
        content = self.services['content']
        for uid in (300, 400, 555):
            for request in ({'action': 'assistant.routine_pending'},
                            {'action': 'assistant.routine_answer', 'owner': {}, 'answer': {}}):
                with self.subTest(uid=uid, action=request['action']), self.assertRaises(ProviderDenied):
                    content.handle(request, uid)
        self.assertFalse(hasattr(content.content.bots, 'assistant_routine_pending'))
