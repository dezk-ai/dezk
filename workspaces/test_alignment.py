from django.test import SimpleTestCase

from .alignment import (ACTION_CLASSES, ActionReviewer, RequiredCheckDenied,
                        action_proposal, check, default_context,
                        managed_agent_context, managed_context, review, verify_result)


class AlignmentTests(SimpleTestCase):
    statement = {'published': True, 'version': 3, 'guidance': 'Protect customer trust.'}


    def test_unpublished_statement_is_rejected(self):
        with self.assertRaises(ValueError):
            default_context({**self.statement, 'published': False})


    def test_required_action_reviewer_is_host_configured_and_fails_closed(self):
        for checker in (None, False, 'checker'):
            with self.subTest(checker=checker), self.assertRaisesRegex(
                    ValueError, 'reviewer unavailable|Invalid .* reviewer'):
                ActionReviewer(self.statement, checker=checker, mode='required')

        reviewer = ActionReviewer(
            self.statement, checker=lambda *args, **kwargs: None, mode='required')
        with self.assertRaises(RequiredCheckDenied) as denied:
            reviewer.review(
                subject='u1', action_class='shell', operation='terminal.run',
                arguments={'command': 'pwd'}, authority={'run': 'r1'})
        self.assertEqual(denied.exception.result['decision'], 'hold')


    def test_malformed_result_fails_closed(self):
        self.assertFalse(verify_result(None, self.statement, subject='u1', content='summarize'))
        self.assertFalse(verify_result({}, self.statement, subject='u1', content='summarize'))


    def test_checker_input_is_bounded_before_checker_runs(self):
        # Work over the bound is not given to a checker and says so; advisory goes on and required holds,
        # instead of a ValueError that ended the turn (browser snapshots in a live run). The result covers the exact work.
        from workspaces.alignment import CHECK_INPUT_LIMIT, TOO_LONG_REASON
        called = []
        content = 'x' * CHECK_INPUT_LIMIT  # The bound follows MAX_CONTEXT_BYTES
        for mode, decision in (('advisory', 'unavailable'), ('required', 'hold')):
            with self.subTest(mode=mode):
                result = review(self.statement, subject='u1', content=content, operation='model.respond', mode=mode,
                                checker=lambda *args, **kwargs: called.append(True))
                self.assertEqual((result['decision'], result['reason']), (decision, TOO_LONG_REASON))
                self.assertTrue(verify_result(result, self.statement, subject='u1', content=content,
                                              operation='model.respond'))
        self.assertEqual(called, [])
