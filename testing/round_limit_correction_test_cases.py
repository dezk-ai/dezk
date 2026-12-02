"""Shared behavioral cases for current and historical encrypted stores."""

from unittest.mock import patch

from workspaces.conversation_records import ConversationOperation as Op
from workspaces.firecracker import ProviderDenied


class CorrectionStoreCases:
    def correction_turn(self, **flags):
        message = self.submit()
        self.store.append(self.subject, self.conversation, message, 0, 'Private unfinished draft')
        self.store.finish(self.subject, self.conversation, message, 'round_limit', **flags)
        return message

    def test_correction_mark_is_encrypted_and_reaches_every_history_projection(self):
        for corrected in (False, True):
            message = self.correction_turn(corrected=corrected)
            for details in (False, True):
                with self.subTest(corrected=corrected, details=details):
                    self.assertIs(self.store.history_turn(self.subject, self.conversation, message,
                                                        include_details=details)['corrected'], corrected)
                    history = self.store.history(self.subject, self.conversation, include_details=details)
                    self.assertIs(next(t for t in history if t['message'] == message)['corrected'], corrected)
                    page = self.store.history_page(self.subject, self.conversation, before=None, limit=20)
                    self.assertIs(next(t for t in page['turns'] if t['message'] == message)['corrected'], corrected)
            with self.store.read_snapshot():
                row = self.store.records.execute(Op.READ_SELECT,
                    (self.conversation, self.subject, message, 'correction', 0)).fetchone()
                self.assertIsNotNone(row)
                self.assertNotIn(b'corrected', bytes(row[1]))

    def test_correction_absent_false_true_are_exact_store_replay_and_recovery_identities(self):
        for original in ({}, {'corrected': False}, {'corrected': True}):
            message = self.correction_turn(**original)
            for repeated in ({}, {'corrected': False}, {'corrected': True}):
                with self.subTest(original=original, repeated=repeated):
                    if original == repeated:
                        self.store.finish(self.subject, self.conversation, message, 'round_limit', **repeated)
                        self.assertEqual(self.store.observe_delivery(self.subject, self.conversation, message,
                            outcome='round_limit', **repeated), {'found': True, 'result': True})
                    else:
                        with self.assertRaises(ProviderDenied):
                            self.store.finish(self.subject, self.conversation, message, 'round_limit', **repeated)
                        with self.assertRaises(ProviderDenied):
                            self.store.observe_delivery(self.subject, self.conversation, message,
                                                        outcome='round_limit', **repeated)
            turn = self.store.history_turn(self.subject, self.conversation, message)
            self.assertEqual({k: turn[k] for k in ('corrected',) if k in turn}, original)

    def test_correction_and_terminal_roll_back_together(self):
        message = self.submit()
        write = self.store.write
        def refuse_terminal(cipher, subject, conversation, turn, kind, sequence, value):
            if kind == 'terminal':
                raise ProviderDenied('Synthetic terminal transaction refusal.')
            return write(cipher, subject, conversation, turn, kind, sequence, value)
        with patch.object(self.store, 'write', side_effect=refuse_terminal):
            with self.assertRaises(ProviderDenied):
                self.store.finish(self.subject, self.conversation, message, 'round_limit', corrected=False)
        self.assertEqual(self.store.observe_delivery(self.subject, self.conversation, message,
                                                    outcome='round_limit', corrected=False), {'found': False})
        self.assertNotIn('corrected', self.store.history_turn(self.subject, self.conversation, message))
        self.store.finish(self.subject, self.conversation, message, 'round_limit', corrected=True)
        self.assertIs(self.store.history_turn(self.subject, self.conversation, message)['corrected'], True)

    def test_invalid_correction_inputs_do_not_finish_a_turn(self):
        for outcome, corrected in [('round_limit', None), ('round_limit', 0), ('round_limit', 1),
                                   ('round_limit', 'false'), ('completed', False), ('canceled', True)]:
            with self.subTest(outcome=outcome, corrected=corrected):
                message = self.submit()
                with self.assertRaises(ProviderDenied):
                    self.store.finish(self.subject, self.conversation, message, outcome, corrected=corrected)
                self.assertEqual(self.store.history_turn(self.subject, self.conversation, message)['outcome'],
                                 'incomplete')

    def test_damaged_or_wrong_outcome_correction_refuses_history_and_recovery(self):
        for outcome, value in [('round_limit', {'corrected': 0}), ('round_limit', {}),
                               ('round_limit', {'corrected': False, 'extra': True}),
                               ('failed', {'corrected': False}), ('canceled', {'corrected': True})]:
            with self.subTest(outcome=outcome, value=value):
                message = self.submit()
                self.store.finish(self.subject, self.conversation, message, outcome)
                cipher = self.store.key(self.subject, 'finish', self.conversation, message)
                with self.store.transaction():
                    self.store.write(cipher, self.subject, self.conversation, message, 'correction', 0, value)
                for details in (False, True):
                    with self.assertRaises(ProviderDenied):
                        self.store.history_turn(self.subject, self.conversation, message, include_details=details)
                with self.assertRaises(ProviderDenied):
                    self.store.observe_delivery(self.subject, self.conversation, message, outcome=outcome)

    def test_orphan_correction_cannot_be_adopted_by_a_new_finish(self):
        for flags in ({}, {'corrected': False}, {'corrected': True}):
            with self.subTest(flags=flags):
                message = self.submit()
                cipher = self.store.key(self.subject, 'finish', self.conversation, message)
                with self.store.transaction():
                    self.store.write(cipher, self.subject, self.conversation, message,
                                     'correction', 0, {'corrected': False})
                with self.assertRaises(ProviderDenied):
                    self.store.finish(self.subject, self.conversation, message, 'round_limit', **flags)
                with self.store.read_snapshot():
                    self.assertFalse(self.store.terminal_exists(self.subject, self.conversation, message))
