"""Closed host configuration for mandatory governed action review.

These adapters grant no dispatch, connector, browser, or automation authority.
The injected current-authority check remains specific to the admitting broker.
"""
import time

from .alignment import ActionReviewer
from .firecracker import ProviderDenied
from .reviewer_execution import GovernedReviewerEvaluator
from .reviewer_transport import UnixActionChecker

SUPPORTED_CLASSES = frozenset({'shell', 'connector', 'computer-use', 'automation'})


def action_class_checked(action_class):
    if type(action_class) is not str or action_class not in SUPPORTED_CLASSES:
        raise ProviderDenied('Mandatory action review class unsupported.')
    return action_class


def action_classes_checked(action_classes):
    """One reviewer may serve several classes: a bot with shell tools and connector
    reads has both reviewed by the same required reviewer. A string is one class;
    a list is a closed, non-empty set of distinct supported classes."""
    if isinstance(action_classes, str):
        return frozenset({action_class_checked(action_classes)})
    if (not isinstance(action_classes, (list, tuple, frozenset, set)) or not action_classes
            or len(set(action_classes)) != len(action_classes)):
        raise ProviderDenied('Mandatory action review class unsupported.')
    return frozenset(action_class_checked(item) for item in action_classes)


def governed_action_evaluator(ledger, *, action_class, authorize, transport):
    classes = action_classes_checked(action_class)
    if not callable(authorize):
        raise ProviderDenied('Current action authority unavailable.')
    def current(request):
        # ADR 0083: an advisory request is judged the same way; the broker, from
        # trusted policy, decides whether a result may stop the call.
        return (request['mode'] in ('required', 'advisory')
                and request['content']['class'] in classes
                and authorize(request) is True)
    return GovernedReviewerEvaluator(ledger, transport=transport, authorize=current)


# A review the independent reviewer could not answer is asked again for this
# long: its own authority check re-verifies every consumer, and a restriction
# barrier lapses that freshness for a publisher cycle or two (seed 31 on
# iteration 41, 2026-09-19: two turns held as "checker unavailable" during a
# thirty-second barrier). The bound matches the worker's other host calls.
REVIEW_FRESHNESS_WAIT_SECONDS = 60
REVIEW_RETRY_SECONDS = 2


class GovernedActionReviewer(ActionReviewer):
    """Identifiable host adapter; this type check is an application guard."""

    def __init__(self, statement, *, action_class, path, service_uid, binding, timeout=5,
                 freshness_wait=REVIEW_FRESHNESS_WAIT_SECONDS, retry_interval=REVIEW_RETRY_SECONDS,
                 clock=time.monotonic, sleep=time.sleep, mode='required'):
        if mode not in ('required', 'advisory'):
            raise ProviderDenied('Mandatory action review mode unsupported.')
        self.action_classes = action_classes_checked(action_class)
        client = UnixActionChecker(path, service_uid=service_uid, binding=binding, timeout=timeout)
        def checker(statement, *, subject, content, operation, mode):
            if (mode != self.mode or operation != 'action.propose'
                    or content.get('class') not in self.action_classes):
                raise ProviderDenied('Mandatory action review class conflicts.')
            # A verified result, pass or not, is final. No answer (the reviewer
            # closed the connection or timed out because its authority check
            # met a freshness lapse) is asked again within the bound; past it
            # the review is unavailable and the required check holds. A refused
            # request or an answer that fails verification is deterministic
            # (ValueError, ProviderDenied) and holds at once, not after the
            # bound.
            deadline = clock() + freshness_wait
            while True:
                try:
                    return client(statement, subject=subject, content=content, operation=operation, mode=mode)
                except OSError:
                    if clock() >= deadline:
                        raise
                    sleep(retry_interval)
        self._configured_checker = checker
        super().__init__(statement, checker=checker, mode=mode)

    @property
    def action_class(self):
        """The single class when there is one; a multi-class reviewer has none."""
        return next(iter(self.action_classes)) if len(self.action_classes) == 1 else None


def required_action_reviewer(statement, **configuration):
    return GovernedActionReviewer(statement, **configuration)


def require_broker_reviewer(reviewer, action_class, *, governed=False):
    if type(governed) is not bool:
        raise ProviderDenied('Invalid governed review requirement.')
    if (not isinstance(reviewer, ActionReviewer) or reviewer.mode != 'required'
            or not callable(reviewer.checker)):
        raise ProviderDenied('Required broker action reviewer unavailable.')
    if governed and (not isinstance(reviewer, GovernedActionReviewer)
                     or action_class not in reviewer.action_classes
                     or reviewer.checker is not reviewer._configured_checker):
        raise ProviderDenied('Required governed broker reviewer unavailable.')
