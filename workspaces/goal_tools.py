"""The ``goal`` host tool of a goal's run (ADR 0316 section 8).

A run says how it ended with one closed result. The host takes the goal and the run from the turn's grant, so the
model names neither, and the content service stores the result only for a run that has not ended. The run's summary
is its answer. These are application guards, not a security boundary.
"""
import json

from .agent_goals import RESULTS
from .errors import ProviderDenied

TOOL_NAME = 'goal'
DECLARATION = {'type': 'function', 'function': {
    'name': TOOL_NAME,
    'description': (
        'Report how this run of the goal ended. Call it once, just before your answer. complete: you proved the whole '
        'check from the current state in this run. blocked: you cannot go on without the user. progress: the goal '
        'needs one more run. A run with no report counts as a run with no progress.'),
    'parameters': {'type': 'object', 'properties': {
        'action': {'type': 'string', 'enum': ['report']},
        'result': {'type': 'string', 'enum': list(RESULTS)}},
        'required': ['action', 'result'], 'additionalProperties': False}}}
GUIDANCE = (
    '\n\nGoal run: this background job is one run of a goal. Another run can follow it and sees only your answer and '
    'the files. Do a useful part of the work, then test the check against the current state. Before your answer, call '
    'the goal tool with the action report. Report complete only when you proved every part of the check, and never '
    'because the runs or the budget are near their end. In your answer, say what is done, what is left, and the exact '
    'paths that the next run needs.')


class GoalToolExecutor:
    """Send a run's result to the content service under the run's own grant."""

    def __init__(self, content):
        if not callable(content):
            raise ProviderDenied('Goal content effect unavailable.')
        self.content = content

    def execute(self, grant, _request, call):
        if type(call) is not dict or call.get('name') != TOOL_NAME:
            raise ProviderDenied('Invalid goal call.')
        arguments = call.get('arguments')
        if (type(arguments) is not dict or set(arguments) != {'action', 'result'}
                or arguments['action'] != 'report' or arguments['result'] not in RESULTS):
            result = {'recorded': False, 'reason': 'invalid-arguments'}
        else:
            result = self.content(grant, 'agent.goal', schema=1, result=arguments['result'], cost=None)
            if result not in ({'recorded': True}, {'recorded': False, 'reason': 'not-a-goal-run'}):
                raise ProviderDenied('Invalid goal result.')
        return json.dumps(result, separators=(',', ':'), sort_keys=True)


def goal_host_tools(executor):
    """The closed host tool entry. The broker declares it only on a goal's run."""
    if not isinstance(executor, GoalToolExecutor):
        raise ProviderDenied('Goal tool executor unavailable.')
    return {TOOL_NAME: {'declaration': json.loads(json.dumps(DECLARATION)), 'execute': executor.execute,
                        'action_class': 'automation', 'execution': 'guest-called'}}
