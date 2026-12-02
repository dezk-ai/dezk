"""Executable call fake for an internal issue; this is not a production enforcement test."""

from copy import deepcopy
from unittest import TestCase

from .firecracker import ProviderDenied


_ABSENT = object()


class CorrectionFinishFake:
    """One trusted run's terminal transaction and exact recovery observation."""

    def __init__(self):
        self.committed = None
        self.effects = 0

    @staticmethod
    def identity(outcome, corrected=_ABSENT):
        value = {'outcome': outcome}
        if corrected is not _ABSENT:
            if outcome != 'round_limit' or type(corrected) is not bool:
                raise ProviderDenied('Invalid correction terminal.')
            value['corrected'] = corrected
        return value

    def finish(self, outcome, *, corrected=_ABSENT, admitted=True,
               reserved=True, commit=True, acknowledged=True):
        value = self.identity(outcome, corrected)
        if not admitted or not reserved:
            raise ProviderDenied('Current owner and independent reservation required.')
        if self.committed is not None:
            if self.committed != value:
                raise ProviderDenied('Conflicting correction terminal.')
            return True
        if not commit:
            raise ProviderDenied('Terminal transaction did not commit.')
        self.committed = deepcopy(value)
        self.effects += 1
        if not acknowledged:
            raise ProviderDenied('Terminal acknowledgement unavailable.')
        return True

    def observe_delivery(self, outcome, *, corrected=_ABSENT):
        value = self.identity(outcome, corrected)
        if self.committed is None:
            return {'found': False}
        if self.committed != value:
            raise ProviderDenied('Committed correction conflicts.')
        return {'found': True, 'result': True}


class PausedDraftCorrectionTests(TestCase):
    def test_explicit_mark_owns_correction_fact_while_legacy_layout_and_exact_text_stay(self):
        from .bot_effects import paused_draft, PAUSED_DRAFT
        records = [{'round': 1, 'origin': 'host-observed',
                    'record': {'type': 'message', 'role': 'assistant', 'content': 'Private draft'}}]
        turn = {'outcome': 'round_limit', 'chunks': ['Private draft']}
        self.assertIsNone(paused_draft(turn, records))
        self.assertEqual(paused_draft({**turn, 'corrected': False}, records), PAUSED_DRAFT + '\n\nPrivate draft')
        called = records + [{'round': 1, 'origin': 'host-observed', 'record': {'type': 'tool_call'}}]
        self.assertEqual(paused_draft(turn, called), PAUSED_DRAFT + '\n\nPrivate draft')
        # A synthetic correction with no earlier text is invisible to the old layout rule.
        self.assertIsNone(paused_draft({**turn, 'corrected': True}, called))
        self.assertIsNone(paused_draft({**turn, 'corrected': False}, []))
        self.assertIsNone(paused_draft({**turn, 'chunks': [], 'corrected': False}, []))
        for bad in (None, 0, 1, 'false'):
            with self.assertRaises(ProviderDenied):
                paused_draft({**turn, 'corrected': bad}, records)
