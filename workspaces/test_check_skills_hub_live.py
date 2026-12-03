"""The live Skills Hub checker stops on every finished owner-history outcome."""
import json
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
from scripts import check_skills_hub_live as hub  # noqa: E402
from .conversations import TERMINAL_OUTCOMES  # noqa: E402


class FakePage:
    def __init__(self):
        self.waits = 0

    def wait_for_timeout(self, milliseconds):
        self.waits += 1


class TerminalOutcomeTests(TestCase):

    def test_unverified_and_round_limit_return_at_once_and_are_never_canceled(self):
        """Iteration 624: an unverified stock turn was polled until stopped by hand."""
        for outcome in ('unverified', 'round_limit'):
            with self.subTest(outcome=outcome):
                page, turn = FakePage(), {'text': hub.PROMPT, 'outcome': outcome, 'run': 'run-1'}
                calls = []

                def chat(page_, action, body, turn=turn):
                    calls.append(action)
                    return [turn]
                with patch.object(hub, 'chat', chat):
                    self.assertEqual(hub.wait_for_turn(page, 'conversation-1', 30), turn)
                    self.assertTrue(hub.stop_own_turn(page, 'conversation-1'))
                self.assertEqual(page.waits, 0)
                self.assertNotIn('cancel', calls)
        # An incomplete turn is still canceled and confirmed.
        page, history = FakePage(), [{'text': hub.PROMPT, 'outcome': 'incomplete', 'run': 'run-1'}]
        calls = []

        def chat(page_, action, body):
            calls.append(action)
            if action == 'cancel':
                history[0] = {**history[0], 'outcome': 'canceled'}
                return {}
            return list(history)
        with patch.object(hub, 'chat', chat):
            self.assertTrue(hub.stop_own_turn(page, 'conversation-1'))
        self.assertIn('cancel', calls)


class ReleaseCheckoutTests(TestCase):
    """The release checkout (scripts/release_checkout.py, ADR 0268). Its open checks ship in the open edition;
    an installed extension adds its own checks and test connector."""

    def test_checks_read_host_records_and_report_each_check(self):
        # ADR 0268: the release checkout reads the host's records, and a model's words are not evidence.
        from scripts import release_checkout as checkout
        turn = {'outcome': 'completed', 'chunks': ['done mcp-1'], 'actions': [
            {'type': 'tool_call', 'call_id': 'a', 'name': 'echo', 'origin': 'host-observed'},
            {'type': 'tool_result', 'call_id': 'a', 'name': 'echo', 'text': 'Echo: mcp-1', 'origin': 'host-observed'},
            {'type': 'tool_call', 'call_id': 'b', 'name': 'files_read', 'origin': 'guest-declared'}]}
        self.assertEqual(checkout.tool_calls(turn), [('echo', 'Echo: mcp-1')])
        self.assertEqual(checkout.tool_calls({'actions': {'items': turn['actions']}}), [('echo', 'Echo: mcp-1')])
        self.assertTrue(checkout.called(turn, 'echo'))
        self.assertEqual(checkout.audited_calls(turn), [('echo', '')])
        self.assertFalse(checkout.called(turn, 'files'))
        self.assertTrue(checkout.answered(turn, 'mcp-1'))
        self.assertFalse(checkout.answered({**turn, 'outcome': 'failed'}, 'mcp-1'))
        self.assertEqual((checkout.unverified(turn), bool(checkout.unverified({'outcome': 'unverified'}))), ('', True))
        posts = [{'author': 'm', 'author_kind': 'member', 'text': 'Reply with: room-1'},
                 {'author': 'x', 'author_kind': 'bot', 'text': 'room-1'}, {'author': 'y', 'author_kind': 'bot', 'text': 'other'}]
        self.assertEqual(checkout.room_answers(posts, ['x', 'y', 'm'], 'room-1'), {'x'})
        good = {'check': 'chat', 'passed': True, 'detail': 'ok', 'seconds': 3}
        self.assertTrue(checkout.summary([good])[1])
        self.assertFalse(checkout.summary([good, {**good, 'passed': False}])[1])
        self.assertFalse(checkout.summary([])[1])

        class Broken:
            def chat_check(self):
                raise checkout.CheckFailed('no answer')

            def mcp_check(self):
                raise OSError('socket')

            def rooms_check(self):
                return 'answered'
        results = checkout.run(Broken(), ['chat', 'mcp', 'rooms'])
        self.assertEqual([(item['check'], item['passed']) for item in results],
                         [('chat', False), ('mcp', False), ('rooms', True)])
        self.assertEqual(results[0]['detail'], 'no answer')
        # A release checkout searches as a member only after the operator opts in.
        platform_skill = {'outcome': 'completed', 'chunks': ['/new /reset /clear'], 'actions': [
            {'type': 'tool_call', 'call_id': 's', 'name': 'catalog_skills.view', 'origin': 'host-observed'},
            {'type': 'tool_result', 'call_id': 's', 'text': 'Dezk member help', 'origin': 'host-observed'}]}
        member = checkout.Checkout(type('Driver', (), {'page': None})(), bot='bot-1', second_bot='bot-2', timeout=180)
        member.conversation = lambda bot: 'conversation-1'
        member.turn = lambda conversation, text: platform_skill
        with patch.object(member, 'read') as read:
            self.assertTrue(checkout.run(member, ['skills'])[0]['passed'])
            read.assert_not_called()
            member.public_skills = True
            for error in ('The public skill hub is unavailable. Try again later.',
                          'The public skill hub could not answer. Try again later.',
                          'Public skills are off for this company.'):
                read.return_value = {'error': error, 'skills': []}
                result = checkout.run(member, ['skills'])[0]
                self.assertFalse(result['passed'])
                self.assertNotIn('skipped', result)
                self.assertIn(error, result['detail'])
            read.assert_called_with('/skills/public.json?q=google')
            read.return_value = {'error': None, 'skills': []}
            self.assertIn('no named results', checkout.run(member, ['skills'])[0]['detail'])
            read.return_value = {'error': None, 'skills': [{'name': 'google-workspace', 'installable': False}]}
            result = checkout.run(member, ['skills'])[0]
            self.assertTrue(result['passed'])
            self.assertIn('public skill search found 1 result', result['detail'])

        # A same-name skill from a different publisher cannot substitute for googleworkspace/cli's skill.
        member.public_skills = False
        member.public_skill_install = True
        google = {'name': 'gws-gmail-read', 'identifier': 'skills-sh/googleworkspace/cli/gws-gmail-read',
                  'installable': True}
        lookalike = {**google, 'identifier': 'skills-sh/other/cli/gws-gmail-read'}
        receipt = {'name': google['name'], 'identifier': google['identifier'], 'success': True,
                   'source': 'skills.sh', 'scan_verdict': 'safe'}
        observed = {'outcome': 'completed', 'chunks': ['The skill installed.'],
                    'actions': [
                        {'type': 'tool_call', 'call_id': 's', 'name': 'skill_install', 'origin': 'host-observed',
                         'text': json.dumps({'identifier': google['identifier']})},
                        {'type': 'tool_result', 'call_id': 's', 'name': 'skill_install',
                         'text': json.dumps(receipt), 'origin': 'guest-declared'}]}
        installed = {'name': google['name'], 'digest': 'a' * 64, 'text': 'Gmail reader'}
        with (patch.object(member, 'read') as read, patch.object(checkout, 'chat') as request,
              patch.object(member, 'wait_turn', return_value=observed) as wait,
              patch.object(member, 'workspace_skill', return_value=installed) as file):
            for skills, detail in (([lookalike], "did not find googleworkspace/cli's"),
                                   ([{**google, 'installable': False, 'reason': 'Company disabled installs.'}],
                                    'Company disabled installs.')):
                read.return_value = {'error': None, 'skills': skills}
                result = checkout.run(member, ['skills'])[0]
                self.assertFalse(result['passed'])
                self.assertIn(detail, result['detail'])
                request.assert_not_called()
            read.return_value = {'error': None, 'skills': [lookalike, google]}
            request.return_value = {'message': 'installed-message'}
            result = checkout.run(member, ['skills'])[0]
            self.assertTrue(result['passed'])
            self.assertIn("googleworkspace/cli's gws-gmail-read installed after a safe scan", result['detail'])
            read.assert_called_with('/skills/public.json?q=gws-gmail-read')
            self.assertEqual(request.call_args.args[1], 'skill_install_request')
            self.assertEqual(request.call_args.args[2]['identifier'], google['identifier'])
            self.assertEqual(wait.call_args.args[0], 'conversation-1')
            file.assert_called_once_with(google['name'])
            file.return_value = None
            self.assertFalse(checkout.run(member, ['skills'])[0]['passed'])
            file.return_value = installed
            matches = wait.call_args.args[1]
            self.assertTrue(matches({'message': 'installed-message'}))
            self.assertFalse(matches({'message': 'a different message'}))
            wait.return_value = {**observed, 'actions': [
                {**observed['actions'][0], 'origin': 'guest-declared'}, observed['actions'][1]]}
            self.assertFalse(checkout.run(member, ['skills'])[0]['passed'])
            wait.return_value = {**observed, 'actions': [observed['actions'][0],
                {**observed['actions'][1], 'text': json.dumps({**receipt, 'identifier': lookalike['identifier']})}]}
            self.assertFalse(checkout.run(member, ['skills'])[0]['passed'])
        # The open test connector needs no credential and runs only with the operator's --public-mcp-check.
        # Without it, the mcp and admin checks are skipped and the run passes; nothing is added or called.
        rows, posts = [], []
        member = object.__new__(checkout.Checkout)
        member.read = lambda path: {'rows': rows}
        member.connector, member.bot, member.conversation = checkout.OpenConnector(), 'bot-1', lambda bot: 'conversation-1'
        skipped = checkout.run(member, ['mcp', 'admin'])
        self.assertEqual([(item['check'], item['passed'], item.get('skipped')) for item in skipped],
                         [('mcp', True, True), ('admin', True, True)])
        self.assertIn('--public-mcp-check', skipped[0]['detail'])
        self.assertTrue(checkout.summary(skipped)[1])
        self.assertTrue(checkout.summary(skipped)[0][0].startswith('skip'))
        # With it, an admin adds the connector with no sign-in and discovers its tools, which get the write class, so
        # a call waits for the member's card. The check removes the connector it added, after a pass and after a
        # failure; a connector that was in place stays, and a plain member gets 404.
        connector = member.connector = checkout.OpenConnector(enabled=True)

        def form(path, fields):
            posts.append(path)
            if path.endswith('/discover'):
                rows[0]['operations'] = [connector.tool]
            elif path.endswith('/remove'):
                rows.clear()
                return {'status': 200, 'text': '{"result": {"ok": true}}'}
            else:
                self.assertEqual((fields['credential_mode'], fields['origin']), ('none', connector.origin))
                rows.append({'label': fields['label'], 'operations': [], 'actions': {
                    'discover': f"/company/connector/{fields['label']}/discover",
                    'remove': f"/company/connector/{fields['label']}/remove"}})
            return {'status': 200, 'text': ''}
        member.form = form
        pages = f'Available pages for {connector.repository}:\n- 1 Overview'
        tool = f'mcp__checkout_wiki__{connector.tool}'
        def reply(result):
            def turn(conversation, text, **answer):
                if isinstance(result, Exception):
                    raise result
                return {'outcome': 'completed', 'chunks': [], 'text': text, 'actions': [
                    {'type': 'tool_call', 'call_id': 'c', 'name': tool, 'origin': 'host-observed'},
                    {'type': 'tool_result', 'call_id': 'c', 'name': tool, 'text': result, 'origin': 'host-observed'}]}
            return turn
        cleaned = '; server https://mcp.deepwiki.com/mcp; the checkout added checkout-wiki and removed it'
        member.turn = reply(pages)
        self.assertEqual(member.mcp_check(), 'an approved tool call returned its result' + cleaned)
        self.assertEqual((posts, rows), (['/company/connector-endpoint', '/company/connector/checkout-wiki/discover',
                                          '/company/connector/checkout-wiki/remove'], []))
        with self.assertRaisesRegex(checkout.CheckFailed, 'denied read_wiki_structure call ran.*removed it'):
            member.admin_check()
        member.turn = reply(OSError('page closed'))
        with self.assertRaises(OSError):
            member.mcp_check()
        self.assertEqual((rows, posts.count('/company/connector/checkout-wiki/remove')), ([], 3))
        member.turn = reply('{"error": "the member declined the call"}')
        with self.assertRaisesRegex(checkout.CheckFailed, 'no read_wiki_structure result.*removed it'):
            member.mcp_check()
        extension = type('Extension', (), {'recorded': staticmethod(lambda *values: ', and the run is recorded')})
        rows.append({'label': 'checkout-wiki', 'operations': [connector.tool], 'actions': {}})
        with patch.object(checkout, 'EXTENSION', None):
            self.assertEqual(member.admin_check(), 'a denied tool call did not run; server https://mcp.deepwiki.com/mcp; '
                                                   'the checkout-wiki connector was in place before and stays')
            self.assertEqual(len(rows), 1)
            self.assertEqual([type(item).__name__ for item in (checkout.test_connector(checkout),)], ['OpenConnector'])
            self.assertEqual((checkout.test_connector(checkout).enabled, checkout.test_connector(checkout, True).enabled),
                             (False, True))
        with patch.object(checkout, 'EXTENSION', extension):
            self.assertTrue(member.admin_check().startswith('a denied tool call did not run, and the run is recorded'))
        member.read = lambda path: (_ for _ in ()).throw(RuntimeError(f'{path}: HTTP 404'))
        self.assertIsNone(connector.ready(member))
        # A workflow passes on the host's records of the skill read and its helper, and fails when the
        # follow-up denies the skill or the skill was not read.
        def first(skill, helper):
            return {'outcome': 'completed', 'chunks': ['Done.'], 'actions': [
                {'type': 'tool_call', 'call_id': 's', 'name': 'attached_skills.view', 'origin': 'host-observed', 'text': ''},
                {'type': 'tool_result', 'call_id': 's', 'origin': 'host-observed', 'text': f'---\\nname: {skill}\\n'},
                {'type': 'tool_call', 'call_id': 't', 'name': 'terminal', 'origin': 'host-observed',
                 'text': f'python3 /run/workspace/home/{helper} add'}]}
        flow = object.__new__(checkout.Checkout)
        flow.bot, flow._selected, flow.conversation = 'bot-1', lambda names: None, lambda bot: 'conversation-1'
        def answers(follow_up, read=True):
            replies = iter([first(skill, helper) if read else {'outcome': 'completed', 'chunks': ['ok'], 'actions': []}
                            for skill, _, helper, _ in checkout.Checkout.WORKFLOWS for _ in (0,)])
            def turn(conversation, text, timeout=None):
                waits.append(timeout)
                if text in [item[3] for item in checkout.Checkout.WORKFLOWS]:
                    return {'outcome': 'completed', 'chunks': [follow_up]}
                return next(replies)
            return turn
        waits = []
        flow.timeout = 180
        flow.turn = answers('Yes. I read the project-plan skill and built the plan with its helper.')
        self.assertIn('project-plan, agent-todo', flow.workflows_check())
        # A workflow's request waits 300 s, more than the run's 180 s; its follow-up waits the run's time.
        self.assertEqual(waits, [300, None, 300, None])
        flow.turn = answers("Your question was why I didn't use the project-plan skill. I did read it, so that was a mistake.")
        self.assertIn('project-plan, agent-todo', flow.workflows_check())
        flow.turn = answers("I did read the project-plan skill and ran plan.py. I didn't use it fully, though.")
        self.assertIn('project-plan, agent-todo', flow.workflows_check())
        flow.turn = answers("I did read the skill, but I skipped the required helper-preparation step and didn't run `plan.py`.")
        with self.assertRaisesRegex(checkout.CheckFailed, 'denied the skill'):
            flow.workflows_check()
        flow.turn = answers('I skipped the project-plan skill. That was a mistake.')
        with self.assertRaisesRegex(checkout.CheckFailed, 'denied the skill'):
            flow.workflows_check()
        flow.turn = answers('Yes.', read=False)
        with self.assertRaisesRegex(checkout.CheckFailed, 'no host-recorded read'):
            flow.workflows_check()
        # A long correct turn holds back the middle of its history. The kept read and helper run decide
        # it, and the check reports the entries held back; a turn whose kept entries lack the read fails as cut, and
        # a check that needs no call to be absent still fails on any cut.
        flow.turn = answers('Yes. I read the project-plan skill and built the plan with its helper.')
        long = flow.turn
        flow.turn = lambda conversation, text, **wait: {**long(conversation, text, **wait), 'actions_omitted': 4}
        self.assertIn('project-plan (4 history entries held back)', flow.workflows_check())
        flow.turn = answers('Yes.', read=False)
        short = flow.turn
        flow.turn = lambda conversation, text, **wait: {**short(conversation, text, **wait), 'actions_omitted': 4}
        with self.assertRaisesRegex(checkout.CheckFailed, 'project-plan: the turn history was cut'):
            flow.workflows_check()
        with self.assertRaisesRegex(checkout.CheckFailed, 'the turn history was cut'):
            checkout.tool_calls({**turn, 'actions_omitted': 1})
