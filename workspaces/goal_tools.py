"""The ``goal`` host tool (ADR 0316 section 8).

On a turn that a member's own message started, an agent proposes a goal. The host stores the proposal, and nothing
runs before the member starts it on the card; the model cannot start, resume or change a goal.

On a goal's run, the run says how it ended with one closed result. The host takes the goal and the run from the turn's grant, so the
model names neither, and the content service stores the result only for a run that has not ended. The run's summary
is its answer. These are application guards, not a security boundary.
"""
import json

from .agent_goals import CHECK_CHARS, DEFAULT_LIMITS, OBJECTIVE_CHARS, RESULTS, goal_limits, goal_text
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
PROPOSE_DECLARATION = {'type': 'function', 'function': {
    'name': TOOL_NAME,
    'description': (
        'Propose a goal: one objective that you work on in many background runs, with no new message, until a check '
        'proves that it is done. Use it only when the user asks you to keep working until something is done. First '
        'agree on the objective and the check with the user. The user sees a card and starts the goal there; nothing '
        'runs before that, so do not say that it started. An agent has one goal at a time.'),
    'parameters': {'type': 'object', 'properties': {
        'action': {'type': 'string', 'enum': ['propose']},
        'objective': {'type': 'string', 'description': (
            f'The whole objective, at most {OBJECTIVE_CHARS} characters. A run does not see this chat, so give each '
            'path, name and limit that it needs.')},
        'check': {'type': 'string', 'description': (
            f'What must be true in the current state when the goal is done, at most {CHECK_CHARS} characters.')},
        'runs': {'type': 'integer', 'description': 'The most runs, 1 to 100. 10 if the user does not say.'},
        'budget_usd': {'type': 'number', 'description': 'The most cost in US dollars, up to 50. 5 if the user does not say.'},
        'wait_minutes': {'type': 'integer', 'description': 'The wait between runs, 1 to 1440 minutes. 1 if the user does not say.'}},
        'required': ['action', 'objective', 'check'], 'additionalProperties': False}}}
REFUSALS = {
    'invalid-arguments': 'Nothing was proposed. Correct the arguments: each text has a maximum length and each limit a range.',
    'not-a-member-turn': 'Nothing was proposed. Only a turn that the user\'s own message started can propose a goal.',
    'busy': 'Nothing was proposed. This agent has a goal that has not ended. The user can clear or resume it in the agent panel.',
    'unavailable': 'Nothing was proposed. Goals are not available now.'}
PROPOSED_NOTE = ('The user now sees a card with this goal. Nothing runs until the user selects Start goal on it. '
                 'Tell the user that in one sentence, and do not do the work in this turn.')
GUIDANCE = (
    '\n\nGoal run: this background job is one run of a goal. Another run can follow it and sees only your answer and '
    'the files. Do a useful part of the work, then test the check against the current state. Before your answer, call '
    'the goal tool with the action report. Report complete only when you proved every part of the check, and never '
    'because the runs or the budget are near their end. In your answer, say what is done, what is left, and the exact '
    'paths that the next run needs.')


def proposal(arguments):
    """The checked content and limits of a ``propose`` call, or None. The defaults are the host's."""
    given = {name: value for name, value in arguments.items() if name != 'action'}
    if not {'objective', 'check'} <= set(given) <= {'objective', 'check', 'runs', 'budget_usd', 'wait_minutes'}:
        return None
    budget, wait = given.get('budget_usd', 5), given.get('wait_minutes', 1)
    if type(budget) not in (int, float) or not 0 < budget <= 50 or type(wait) is not int:
        return None
    try:
        return goal_text(given['objective'], given['check']), goal_limits({
            'runs': given.get('runs', DEFAULT_LIMITS['runs']), 'budget_micros': round(budget * 1_000_000),
            'wait_seconds': wait * 60})
    except ProviderDenied:
        return None


class GoalToolExecutor:
    """Send a proposal, or a run's result, to the content service under the turn's own grant."""

    def __init__(self, content):
        if not callable(content):
            raise ProviderDenied('Goal content effect unavailable.')
        self.content = content

    def execute(self, grant, request, call):
        if type(call) is not dict or call.get('name') != TOOL_NAME:
            raise ProviderDenied('Invalid goal call.')
        arguments = call.get('arguments')
        if type(arguments) is dict and arguments.get('action') == 'propose':
            return json.dumps(self.propose(grant, request, call), separators=(',', ':'), sort_keys=True)
        if (type(arguments) is not dict or set(arguments) != {'action', 'result'}
                or arguments['action'] != 'report' or arguments['result'] not in RESULTS):
            result = {'recorded': False, 'reason': 'invalid-arguments'}
        else:
            result = self.content(grant, 'agent.goal', schema=1, result=arguments['result'], cost=None)
            if result not in ({'recorded': True}, {'recorded': False, 'reason': 'not-a-goal-run'}):
                raise ProviderDenied('Invalid goal result.')
        return json.dumps(result, separators=(',', ':'), sort_keys=True)

    def propose(self, grant, request, call):
        checked = proposal(call['arguments'])
        if checked is None:
            result = {'status': 'refused', 'reason': 'invalid-arguments'}
        else:
            content, limits = checked
            result = self.content(grant, 'agent.goal.propose', schema=1, round=request['round'], call=call['id'],
                                  goal=content, limits=limits)
            if type(result) is dict and set(result) == {'status', 'goal'} and result['status'] == 'proposed':
                return {**result, 'note': PROPOSED_NOTE}
        if (type(result) is not dict or set(result) != {'status', 'reason'} or result['status'] != 'refused'
                or result['reason'] not in REFUSALS):
            raise ProviderDenied('Invalid goal result.')
        return {**result, 'note': REFUSALS[result['reason']]}


def goal_host_tools(executor):
    """The closed host tool entry. The broker declares the report on a goal's run and the proposal on a member's own
    turn (``proposing``), and nothing on another turn."""
    if not isinstance(executor, GoalToolExecutor):
        raise ProviderDenied('Goal tool executor unavailable.')
    return {TOOL_NAME: {'declaration': json.loads(json.dumps(DECLARATION)), 'execute': executor.execute,
                        'action_class': 'automation', 'execution': 'guest-called'}}


def proposing(table):
    """``table`` with the goal tool's declaration for a member's own turn."""
    return {name: {**entry, 'declaration': json.loads(json.dumps(PROPOSE_DECLARATION))} if name == TOOL_NAME else entry
            for name, entry in table.items()}
