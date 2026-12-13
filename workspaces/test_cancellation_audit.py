"""In-memory cancellation receipt failure semantics; no live authority."""
from unittest import TestCase

from .cancellation_audit import CancellationAudit, CancellationReportError


class CancellationAuditTests(TestCase):
    def test_flags_are_latched_before_an_invalid_commit_report_is_checked(self):
        class InterruptedState:
            def __eq__(self, other):
                raise AssertionError("Untrusted report object must not be compared")
        receipt = CancellationAudit(None, {})
        receipt.attempting()
        with self.assertRaises(CancellationReportError):
            receipt.committed(InterruptedState(), True, False)
        self.assertTrue(receipt.attempted)
        self.assertTrue(receipt.acknowledged)
        self.assertIsNone(receipt.effect)
        self.assertEqual(receipt.outcome, 'unknown')

    def test_missing_duplicate_or_out_of_order_callbacks_cannot_prove_success(self):
        for report in ('missing', 'commit-first', 'duplicate-attempt', 'duplicate-commit'):
            with self.subTest(report=report):
                receipt = CancellationAudit(None, {})
                with self.assertRaises(CancellationReportError):
                    if report == 'commit-first':
                        receipt.committed('canceled', True, True)
                    elif report == 'duplicate-attempt':
                        receipt.attempting()
                        receipt.attempting()
                    elif report == 'duplicate-commit':
                        receipt.attempting()
                        receipt.committed('canceled', True, True)
                        receipt.committed('canceled', True, True)
                    receipt.require_committed()
                self.assertEqual(receipt.outcome, 'unknown')
                self.assertIsNone(receipt.effect)

    def test_a_write_error_or_interrupt_never_causes_a_second_attempt(self):
        for error in (OSError, KeyboardInterrupt):
            with self.subTest(error=error):
                calls = []
                class Audit:
                    _calls = calls
                    _error = error
                    def reserve(self, record):
                        self._calls.append('reserve')
                        return 'reserved'
                    def outcome(self, record, reservation, outcome):
                        self._calls.append((reservation, outcome))
                        raise self._error('uncertain audit acknowledgement')
                receipt = CancellationAudit(Audit(), {'target': 'test'})
                receipt.attempting()
                with self.assertRaises(error):
                    receipt.write()
                receipt.write()
                self.assertEqual(calls, ['reserve', ('reserved', 'unknown')])
