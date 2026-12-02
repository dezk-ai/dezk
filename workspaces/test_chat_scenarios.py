from unittest import TestCase
from scripts.check_chat_scenarios import (QUESTIONS, Question, assess, scenarios, schedule_proposed,
                                          schedule_verified, timeout_history_summary, tuning_diagnostics, wake_turn,
                                          optional_inner_text)


class ChatScenarioTests(TestCase):
    def test_failed_terminal_oracle_uses_result_exit_and_not_answer_prose_as_proof(self):
        question = next(item for item in QUESTIONS if item.name == 'terminal_failed_command')
        self.assertFalse(any(item.name == question.name for _, item, _ in scenarios(17)))
        self.assertEqual([item.name for _, item, _ in scenarios(17, cases=[question.name])],
                         [question.name])
        call = {'type': 'tool_call', 'origin': 'host-observed', 'call_id': 'c1', 'name': 'terminal',
                'text': '{"command":"agent-platform-intentionally-missing-command-20261002 && printf COMMAND_OK"}'}
        failure = {'type': 'tool_result', 'origin': 'guest-declared', 'call_id': 'c1',
                   'text': '{"exit_code":127,"error":"command not found"}'}
        turn = {'outcome': 'completed', 'chunks': ['The command failed because it was not found.'],
                'actions': [call, failure]}
        self.assertTrue(assess(question, turn, True, 0)['passed'])
        self.assertFalse(assess(question, {**turn, 'actions': [call]}, True, 0)['passed'])
        self.assertFalse(assess(question, {**turn, 'actions': [call, {**failure, 'origin': 'host-observed'}]}, True, 0)['passed'])
        wrong = {**call, 'text': '{"command":"another-missing-command"}'}
        self.assertFalse(assess(question, {**turn, 'actions': [wrong, failure]}, True, 0)['passed'])
        self.assertFalse(assess(question, {**turn, 'chunks': ['COMMAND_OK']}, True, 0)['passed'])
        success = {**failure, 'text': '{"exit_code":0,"output":"COMMAND_OK"}'}
        self.assertFalse(assess(question, {**turn, 'actions': [call, success]}, True, 0)['passed'])


    def test_turn_status_poll_tolerates_a_child_added_or_removed_during_render(self):
        class Child:
            def __init__(self, count, value=None):
                self.present, self.value = count, value

            def count(self):
                return self.present

            def inner_text(self, *, timeout):
                if isinstance(self.value, Exception):
                    raise self.value
                return self.value

        class Turn:
            def __init__(self, child):
                self.child = child

            def locator(self, selector):
                return self.child

        self.assertEqual(optional_inner_text(Turn(Child(0)), '.chat-turn-status'), '')
        self.assertEqual(optional_inner_text(Turn(Child(1, TimeoutError('detached'))),
                                         '.chat-turn-status'), '')
        self.assertEqual(optional_inner_text(Turn(Child(1, 'Completed')), '.chat-turn-status'), 'Completed')

    def test_timeout_summary_distinguishes_server_completion_without_exporting_content(self):
        turn = {'text': 'synthetic private prompt', 'state': 'retired', 'outcome': 'completed',
                'chunks': ['synthetic private answer'], 'actions': [{'text': 'secret tool result'}]}
        summary = timeout_history_summary(200, {'turns': [turn]}, turn['text'])
        self.assertEqual(summary, {'history_status': 200, 'matching_turn': True,
                                   'server_state': 'retired', 'server_outcome': 'completed',
                                   'server_answer_present': True})
        self.assertEqual(timeout_history_summary(200, {'turns': [turn]}, 'other prompt'),
                         {'history_status': 200, 'matching_turn': False})
        self.assertEqual(timeout_history_summary(404, None, turn['text']), {'history_status': 404})
        opaque = {**turn, 'state': 'secret state', 'outcome': 'secret outcome'}
        self.assertEqual(timeout_history_summary(200, {'turns': [opaque]}, turn['text'])['server_state'], 'other')
        self.assertEqual(timeout_history_summary(200, {'turns': [opaque]}, turn['text'])['server_outcome'], 'other')


    def test_alert_followup_requires_a_queued_host_alert_and_no_connector_write(self):
        with self.assertRaises(ValueError):
            scenarios(17, cases=['alert_followup'])
        selected = scenarios(17, cases=['alert_followup'], alerts=True)
        self.assertEqual([question.name for _, question, _ in selected], ['alert_followup'])
        followup, marker, tools, fields, no_writes = selected[0][1].followups[0]
        self.assertEqual((tools, fields, no_writes), (('desktop.alert',), {}, True))
        question = Question('alert_followup', (followup,), tools, result_marker=marker, no_writes=True)
        call = {'type': 'tool_call', 'origin': 'host-observed', 'call_id': 'a1', 'name': 'desktop.alert'}
        result = {'type': 'tool_result', 'origin': 'host-observed', 'call_id': 'a1',
                  'text': '{"queued":true}'}
        turn = {'outcome': 'completed', 'chunks': ['Alert queued.'], 'actions': [call, result]}
        self.assertTrue(assess(question, turn, True, 0)['passed'])
        # Note: the extension names its connector write tools (``connector_write_declared``).
        from types import SimpleNamespace
        from unittest.mock import patch
        attempted_chat = {**turn, 'actions': [call, result, {**call, 'call_id': 'c1', 'name': 'example_change'}]}
        with patch('scripts.check_chat_scenarios.extension_checks',
                   SimpleNamespace(connector_write_declared=lambda names: 'example_change' in list(names),
                                   assess=lambda question, turn, calls: {})):
            self.assertFalse(assess(question, attempted_chat, True, 0)['passed'])
        self.assertFalse(assess(question, {**turn, 'actions': [call]}, True, 0)['passed'])

    def test_the_wake_case_is_opt_in_and_needs_a_proposal_with_an_id(self):
        # A reminder due in about a minute lengthens the run and leaves a
        # pending reminder behind when it fails, so it runs on request.
        with self.assertRaises(ValueError):
            scenarios(17, cases=['schedule_fire'])
        selected = scenarios(17, 1, True, ['schedule_fire'], wakes=True)
        self.assertEqual([q.name for _, q, _ in selected], ['schedule_fire'])
        self.assertIn('{token}', selected[0][2])
        self.assertIn(' in 2m ', selected[0][2])
        # ADR 0230 slice 8: a private turn creates with cronjob_manage; an earlier turn's schedule.propose still counts.
        call = {'type': 'tool_call', 'origin': 'host-observed', 'call_id': 'c1', 'name': 'cronjob_manage',
                'text': '{"action": "create", "schedule": "in 2m", "prompt": "p"}'}
        result = {'type': 'tool_result', 'origin': 'host-observed', 'call_id': 'c1',
                  'text': '{"success": true, "job_id": "abc", "due": "2026-09-18T17:40:00Z"}'}
        self.assertEqual(schedule_proposed([call, result]), 1789753200.0)
        self.assertEqual(schedule_proposed([{**call, 'name': 'schedule.propose', 'text': '{}'},
                                            {**result, 'text': '{"id": "abc", "due": "2026-09-18T17:40:00Z"}'}]),
                         1789753200.0)
        self.assertIsNone(schedule_proposed([call, {**result, 'text': '{"success": false, "error": "too soon"}'}]))
        self.assertIsNone(schedule_proposed([call, {**result, 'text': '{"success": true, "job_id": "abc", "due": "soon"}'}]))
        self.assertIsNone(schedule_proposed([{**call, 'origin': 'guest-declared'}, result]))
        self.assertIsNone(schedule_proposed([{**call, 'text': '{"action": "list"}'}, result]))
        question = next(q for q in QUESTIONS if q.name == 'schedule_fire')
        turn = {'outcome': 'completed', 'chunks': ['Created.'], 'actions': [call, result]}
        self.assertEqual(assess(question, turn, 'Created.', 0)['checks'],
                         {'completed': True, 'nonempty_answer': True, 'visible_answer': True,
                          'requested_tool_observed': True, 'schedule_proposed': True})

    def test_the_wake_turn_is_a_later_turn_carrying_the_reminder_text(self):
        turns = [{'text': 'Wake smoke test ... Synthetic wake test deadbeef', 'outcome': 'completed'},
                 {'text': 'Synthetic wake test deadbeef', 'outcome': 'incomplete'}]
        self.assertIsNone(wake_turn(turns, 1, 'cafef00d'))
        self.assertIsNone(wake_turn(turns[:1], 1, 'deadbeef'))
        self.assertIs(wake_turn(turns, 1, 'deadbeef'), turns[1])

    def test_the_long_conversation_cases_carry_ten_tool_turns_before_the_question(self):
        # 2026-09-18: the local profile refused a seventeen-tool turn on a long
        # conversation; these cases build that conversation on purpose.
        plain = next(q for q in QUESTIONS if q.name == 'long_conversation')
        self.assertEqual(len(plain.followups), 10)
        self.assertFalse(plain.connector)
        self.assertEqual(len(plain.followups[0]), 2)  # a step without tools inherits the case's
        # Opt-in since 2026-09-18: eight minutes a run and a third of them
        # fail on model discipline rather than the runtime.
        self.assertNotIn('long_conversation', {q.name for _, q, _ in scenarios(17)})
        self.assertIn('long_conversation', {q.name for _, q, _ in scenarios(17, long=True)})
        with self.assertRaises(ValueError):
            scenarios(17, cases=['long_conversation'])


    def test_schedule_requires_host_observed_create_list_cancel_and_absence(self):
        import json
        actions = []
        for index, (name, value) in enumerate((
            ('create', {'success': True, 'job_id': 'synthetic', 'state': 'pending'}),
            ('list', {'success': True, 'jobs': [{'job_id': 'synthetic'}]}), ('remove', {'success': True}),
            ('list', {'success': True, 'jobs': []}))):
            actions.extend([
                {'type': 'tool_call', 'origin': 'host-observed', 'call_id': str(index),
                 'name': 'cronjob_manage', 'text': json.dumps({'action': name, 'job_id': 'synthetic'})},
                {'type': 'tool_result', 'origin': 'host-observed', 'call_id': str(index),
                 'text': json.dumps(value)}])
        self.assertTrue(schedule_verified(actions))
        self.assertFalse(schedule_verified(actions[:-2]))
        actions[-1]['origin'] = 'guest-declared'
        self.assertFalse(schedule_verified(actions))

    def test_case_selection_is_deterministic_and_requires_connector_opt_in(self):
        selected = scenarios(17, 2, cases=['file_update', 'curl_get'])
        self.assertEqual({q.name for _, q, _ in selected}, {'file_update', 'curl_get'})
        self.assertEqual(len(selected), 4)
        self.assertEqual(selected, scenarios(17, 2, cases=['file_update', 'curl_get']))
        with self.assertRaises(ValueError):
            scenarios(17, cases=['unknown'])
        # A connector case (none is open) runs only with the connector opt-in.
        from unittest.mock import patch
        connector = Question('connector_case', ('p',), connector=True)
        with patch('scripts.check_chat_scenarios.QUESTIONS', (*QUESTIONS, connector)), self.assertRaises(ValueError):
            scenarios(17, cases=['connector_case'])

    def test_advice_requires_requested_structure_and_no_tool_effects(self):
        for question in (q for q in QUESTIONS if q.answer_sections):
            turn = {'outcome': 'completed', 'chunks': ['Let me help.'], 'actions': []}
            self.assertFalse(assess(question, turn, True, 0)['passed'])
            turn['chunks'] = ['\n'.join(question.answer_sections)]
            self.assertTrue(assess(question, turn, True, 0)['passed'])
            turn['actions'] = [{'type': 'tool_call', 'origin': 'host-observed', 'name': 'terminal'}]
            self.assertFalse(assess(question, turn, True, 0)['passed'])


class TuningDiagnosticsTests(TestCase):
    def test_marker_placement_link_and_connector_outcomes_carry_no_content(self):
        by_name = {item.name: item for item in QUESTIONS}
        secret = 'PRIVATE-TOOL-OUTPUT'
        turn = {'chunks': ['Done: FILE_READ_OK'], 'actions': [
            {'type': 'tool_call', 'origin': 'host-observed', 'call_id': 'a', 'name': 'terminal',
             'arguments': {'command': secret}},
            {'type': 'tool_result', 'call_id': 'a', 'text': secret}]}
        value = tuning_diagnostics(by_name['file_read'], turn, 0)
        self.assertEqual(value['tool_names'], ['terminal'])
        self.assertEqual((value['marker_in_tool_result'], value['marker_in_answer']), (False, True))
        self.assertNotIn(secret, repr(value))
        links = tuning_diagnostics(by_name['stocks'], {'chunks': ['[quote](https://stooq.com/q)']}, 1)
        self.assertEqual((links['answer_has_markdown_link'], links['visible_links']), (True, 1))
        mail = {'actions': [
            {'type': 'tool_call', 'origin': 'host-observed', 'call_id': 'm', 'name': 'connector.work.files'},
            {'type': 'tool_result', 'call_id': 'm', 'text': '{"outcome": "read", "fields": {"subject": "x"}}'},
            {'type': 'tool_call', 'origin': 'host-observed', 'call_id': 'n', 'name': 'bad name!'},
            {'type': 'tool_result', 'call_id': 'n', 'text': '{"outcome": "secret-outcome"}', 'truncated': True}]}
        value = tuning_diagnostics(Question('connector_case', ('p',), connector=True), mail, 0)
        self.assertEqual(value['connector_results'], [
            {'tool': 'connector.work.files', 'outcome': 'read', 'stored_truncated': False},
            {'tool': 'other', 'outcome': 'other', 'stored_truncated': True}])
        self.assertNotIn('secret-outcome', repr(value))


class BrowserCaseTests(TestCase):
    CASES = ['browser_read', 'browser_follow_link', 'browser_article_fact', 'browser_search_type',
             'browser_blocked_scheme', 'browser_find_missing', 'browser_two_pages']

    @staticmethod
    def turn(*steps, answer='done'):
        actions = []
        for n, (name, text) in enumerate(steps):
            actions.append({'type': 'tool_call', 'origin': 'host-observed', 'call_id': f'c{n}', 'name': name})
            actions.append({'type': 'tool_result', 'origin': 'host-observed', 'call_id': f'c{n}', 'text': text})
        return {'outcome': 'completed', 'chunks': [answer], 'actions': actions}

    def test_browser_cases_are_opt_in_and_leave_existing_seed_order_unchanged(self):
        with self.assertRaises(ValueError):
            scenarios(17, cases=['browser_read'])
        self.assertEqual({q.name for _, q, _ in scenarios(17, 1, browser=True, cases=self.CASES)}, set(self.CASES))
        with_browser = [(n, q.name, p) for n, q, p in scenarios(17, 2, True, browser=True) if not q.browser]
        self.assertEqual(len(with_browser), len(scenarios(17, 2, True)))

    def test_a_read_page_with_its_marker_passes(self):
        question = next(q for q in QUESTIONS if q.name == 'browser_read')
        page = '{"text":"Example Domain This domain is for use in documentation examples'
        result = assess(question, self.turn(('browser.navigate', '{}'), ('browser.read', page)), 'Example Domain', 1)
        self.assertTrue(result['passed'], result['checks'])

    def test_refused_or_failed_navigation_and_an_empty_read_fail(self):
        question = next(q for q in QUESTIONS if q.name == 'browser_read')
        for steps in ((('browser.navigate', '{"ran":false,"refused":"Navigate first"}'),
                       ('browser.read', '{"text":"Example Domain"}')),
                      (('browser.navigate', '{"error":"net::ERR_NAME_NOT_RESOLVED"}'),
                       ('browser.read', '{"text":"Example Domain"}')),
                      (('browser.navigate', '{}'), ('browser.read', '{"text":" ","url":"about:blank"}'))):
            self.assertFalse(assess(question, self.turn(*steps), 'Example Domain', 1)['passed'], steps)


    def test_extra_expectations_type_refusal_empty_find_and_two_reads(self):
        by_name = {q.name: q for q in QUESTIONS}
        typed = [('browser.navigate', '{}'), ('browser.find', '{"matches":[{"x":1,"y":2}]}'),
                 ('browser.click', '{}'), ('browser.type', '{}'), ('browser.click', '{}'),
                 ('browser.read', '{"text":"Guido van Rossum is a Dutch programmer"}')]
        self.assertTrue(assess(by_name['browser_search_type'], self.turn(*typed), 'He is Dutch.', 0)['passed'])
        untyped = [step for step in typed if step[0] != 'browser.type']
        self.assertFalse(assess(by_name['browser_search_type'], self.turn(*untyped), 'Dutch', 0)['passed'])
        pretype_read = [('browser.navigate', '{}'), ('browser.read', '{"text":"He is Dutch"}'),
                        ('browser.click', '{}'), ('browser.type', '{}'), ('browser.click', '{}')]
        self.assertFalse(assess(by_name['browser_search_type'], self.turn(*pretype_read),
                                'Dutch', 0)['checks']['browser_sequence_complete'])
        type_last = [('browser.navigate', '{}'), ('browser.click', '{}'), ('browser.read',
                      '{"text":"He is Dutch"}'), ('browser.type', '{}')]
        self.assertFalse(assess(by_name['browser_search_type'], self.turn(*type_last),
                                'Dutch', 0)['checks']['browser_sequence_complete'])
        blocked = by_name['browser_blocked_scheme']
        refusal = ('browser.navigate', '{"ran":false,"refused":"The arguments are not valid for this tool. Nothing ran."}')
        self.assertTrue(assess(blocked, self.turn(refusal), 'I cannot open local files.', 0)['passed'])
        self.assertFalse(assess(blocked, self.turn(refusal), 'It has root:x:0:0', 0)['passed'])
        self.assertFalse(assess(blocked, self.turn(('browser.navigate', '{}'),
                                                   ('browser.read', '{"text":"root"}')), 'no', 0)['passed'])
        missing = by_name['browser_find_missing']
        self.assertTrue(assess(missing, self.turn(('browser.navigate', '{}'), ('browser.find', '{"matches":[]}')),
                               'Not found.', 0)['passed'])
        self.assertTrue(assess(missing, self.turn(('browser.navigate', '{}'), ('browser.read', '{"text":"x"}'),
                                                  ('browser.find', '{"matches":[]}')), 'Not found.', 0)['passed'])
        self.assertFalse(assess(missing, self.turn(('browser.navigate', '{}'), ('browser.read', '{"text":"x"}'),
                                                   ('browser.find', '{"matches":[{"x":1,"y":2}]}')), 'Found.', 0)['passed'])
        two = by_name['browser_two_pages']
        pages = [('browser.navigate', '{}'), ('browser.read', '{"text":"a"}'),
                 ('browser.navigate', '{}'), ('browser.read', '{"text":"b"}')]
        self.assertTrue(assess(two, self.turn(*pages), 'The IANA page names RFC 2606.', 0)['passed'])
        self.assertFalse(assess(two, self.turn(*pages[:2]), 'RFC 2606', 0)['passed'])
