"""Reply metadata is bounded, content-free, and cannot grant authority."""
from types import SimpleNamespace
from unittest import TestCase
from .conversations import ANSWER_LIMIT
from .model_reply_observation import reply_observation


class ReplyObservationTests(TestCase):


    def test_local_counts_and_rounds_are_bounded(self):
        for values in ((True, 9, 9), (0, 9, 9), (1, -1, 9), (1, 9, ANSWER_LIMIT+1)):
            with self.assertRaises(ValueError):
                reply_observation(values[0], object(), *values[1:])
