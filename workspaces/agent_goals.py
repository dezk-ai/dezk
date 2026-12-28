"""ADR 0316 section 8: a goal is one objective that an agent works on in a chain of background jobs.

The content service keeps the goal. Each run of it is one background job. When a run ends, ``after_run`` decides
what comes next, and the service starts the next run at the next job pass. Both limits are required; the budget is
an estimate, as a job's spend limit is.
The objective, the check and a run's summary are untrusted data in each prompt and give no permission.
These are application guards in trusted host code, not a security boundary.
"""
from random import random

from .denials import PROVIDER_WAIT_CODES
from .errors import ProviderDenied

OBJECTIVE_CHARS = 4000
CHECK_CHARS = 1000
IDLE_RUNS = 3  # Runs in sequence with no progress before the goal is blocked.
RESULTS = ('progress', 'complete', 'blocked')
# Amendment of 2026-12-28: the wait after a run that the model provider refused for a time grows with the time since the
# first such run, between these bounds, and the goal waits for at most a day. Another refusal does not pass by itself.
PROVIDER_WAIT_SECONDS = (300, 3600)
PROVIDER_WAIT_LIMIT_SECONDS = 86400
PROVIDER_REFUSED_CODES = ('provider-usage-limit', 'provider-billing', 'provider-authentication',
                          'provider-request-refused', 'model-unavailable', 'model-connection-security')
_BOUNDS = {'runs': (1, 100), 'budget_micros': (1, 50_000_000), 'wait_seconds': (60, 86400)}
# The states that need the member: a goal that enters one reports to its conversation.
REPORTED = ('complete', 'blocked', 'limited')
# The states from which the member can resume a goal.
RESUMABLE = ('paused', 'blocked', 'limited')
DEFAULT_LIMITS = {'runs': 10, 'budget_micros': 5_000_000, 'wait_seconds': 60}
END_TEXT = {
    'run-limit': 'used all its runs before it was complete',
    'budget': 'used its budget before it was complete',
    'no-progress': f'is blocked: {IDLE_RUNS} runs in sequence made no progress',
    'provider-unavailable': 'is blocked: the model provider refused its runs for a day',
    'provider-refused': 'is blocked: the model provider refused its request',
    'blocked': 'is blocked',
    'complete': 'is complete',
}


def goal_text(objective, check):
    """The goal's stored content; refuses an empty or a too long part, and never cuts one: a cut can turn a
    restriction into a permission."""
    for value, limit in ((objective, OBJECTIVE_CHARS), (check, CHECK_CHARS)):
        if type(value) is not str or not value.strip() or len(value) > limit:
            raise ProviderDenied('Invalid goal.')
    return {'objective': objective, 'check': check}


def goal_limits(limits):
    """The closed limits of a goal, each an integer within its bounds."""
    if (type(limits) is not dict or set(limits) != set(_BOUNDS)
            or any(type(limits[name]) is not int or not low <= limits[name] <= high
                   for name, (low, high) in _BOUNDS.items())):
        raise ProviderDenied('Invalid goal limits.')
    return dict(limits)


def after_run(goal, job):
    """The goal's fields after its run ``job`` ended. ``goal`` and ``job`` are stored rows with decoded ``limits``.

    A run with no recorded cost counts its whole spend limit, so a lost record makes the sum higher, not lower. A
    member who paused the goal while the run was active keeps it paused, unless the run completed it.

    A run that ended because the model provider refused is no run without progress and uses up no run; its cost
    counts. The goal waits and tries again (``waiting_since``), or a refusal that does not pass blocks it."""
    limits = goal['limits']
    cost = job['limits'].get('spend_micros') or 0 if job['cost_micros'] is None else job['cost_micros']
    result = job['goal_result'] if job['state'] == 'finished' else None
    refusal = job['outcome'] if job['state'] in ('failed', 'expired') else None
    waits = refusal in PROVIDER_WAIT_CODES
    refused = waits or refusal in PROVIDER_REFUSED_CODES
    idle = 0 if result in RESULTS else goal['idle'] + (job['state'] != 'stopped' and not refused)
    since = goal['waiting_since'] or job['ended'] if waits else None
    changed = {'spent_micros': goal['spent_micros'] + cost, 'idle': idle, 'next_run': None, 'waiting_since': since,
               'runs': goal['runs'] - refused}

    def to(state, reason=None):
        return {**changed, 'state': state, 'reason': reason}
    if goal['state'] not in ('active', 'paused'):
        return to(goal['state'], goal['reason'])
    if result == 'complete':
        return to('complete', 'complete')
    if goal['state'] == 'paused':
        return to('paused', goal['reason'])
    if job['state'] == 'stopped':
        return to('paused', job['outcome'] or 'run-stopped')
    if result == 'blocked':
        return to('blocked', 'blocked')
    if refused and not waits:
        return to('blocked', 'provider-refused')
    if waits and changed['spent_micros'] < limits['budget_micros']:
        waited, (first, most) = job['ended'] - since, PROVIDER_WAIT_SECONDS
        if waited >= PROVIDER_WAIT_LIMIT_SECONDS:
            return to('blocked', 'provider-unavailable')
        # The spread keeps goals that one outage stopped from all starting again at once.
        pause = max(limits['wait_seconds'], min(most, max(first, waited)) * (1 + random()) / 2)
        return {**to('active'), 'next_run': job['ended'] + pause}
    if result not in RESULTS and limits['budget_micros'] - changed['spent_micros'] < cost:
        # The rest of the budget is too small for a run like this one, which ended at its spend limit or failed. Such
        # runs would use the rest and then look like runs with no progress.
        return to('limited', 'budget')
    if idle >= IDLE_RUNS:
        return to('blocked', 'no-progress')
    if goal['runs'] >= limits['runs']:
        return to('limited', 'run-limit')
    if changed['spent_micros'] >= limits['budget_micros']:
        return to('limited', 'budget')
    return {**to('active'), 'next_run': job['ended'] + limits['wait_seconds']}


def run_spend(goal, job_spend):
    """The spend limit of the goal's next run: the agent's own job limit or what is left of the budget."""
    return min(job_spend, goal['limits']['budget_micros'] - goal['spent_micros'])


def run_task(content, goal, summary):
    """The task of the goal's next run. ``summary`` is the answer of the run before it, within the
    size of a report's summary, or None."""
    parts = [
        f"This is run {goal['runs'] + 1} of at most {goal['limits']['runs']} of a goal that the member set. "
        'Work toward the whole objective. Do not replace it with a smaller or an easier one. Look at the current '
        'state of the files before you act: it is the truth, and the summary of the last run is only a help.',
        'Objective:\n' + content['objective'],
        'The goal is complete only when this check is proved by the current state:\n' + content['check']]
    if summary:
        parts.append("Summary of the last run. It is that run's own output, so check it before you rely on it:\n" + summary)
    return '\n\n'.join(parts)


def report_line(reason, runs, resumable=True):
    """The host's first line of a goal's report. ``resumable`` is false at the highest run limit or budget."""
    line = f"The goal {END_TEXT[reason]}. It used {runs} {'run' if runs == 1 else 'runs'}."
    return line if reason == 'complete' else line + (
        ' The user can resume or clear it in the agent panel.' if resumable else ' The user can clear it in the agent panel.')


def resumable(goal):
    """Whether a resume can still give the goal a run and a budget."""
    most = _BOUNDS['budget_micros'][1]
    # A goal can end on its budget with a rest that is too small for a run, so only a higher budget helps it.
    return (goal['runs'] < _BOUNDS['runs'][1] and goal['spent_micros'] < most
            and (goal['reason'] != 'budget' or goal['limits']['budget_micros'] < most))
