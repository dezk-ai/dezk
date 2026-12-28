"""A question that background work asks its member (ADR 0316 amendment of 2026-12-28, Proposed).

A foreground turn asks with ``clarify`` and ends; the member's next message is the answer. A background job, a goal's
run or a routine asks with the same tool and the same card, and then waits in the queue with no worker, slot or
computer. The content service keeps the question and the member's answer, encrypted, beside the turn. The answer comes
only through the member's own chat request. The next attempt of the turn gives it to the model as the result of the same
call. It is text, not a permission: each approval keeps its own path.

These are application guards, not a security boundary.
"""
import json

from .conversation_validators import bounded_text, identifier
from .errors import ProviderDenied
from .hermes_clarification import normalize_clarification, validate_clarification_questions

# All questions of one turn wait at most this long together. A job's run time does not count it.
QUESTION_WAIT_SECONDS = 86400
QUESTIONS_PER_TURN = 3
# A question that could wait only for less than this is not asked.
QUESTION_LEAST_SECONDS = 300
ANSWER_BYTES = 8 * 1024
# The questions of one call, as JSON: the job list of a page carries those of each waiting job.
QUESTIONS_BYTES = 6 * 1024

GUIDANCE = (
    '\n\nThis is background work: the user is not here now. Decide low-stakes details yourself and say in your answer '
    'what you decided. Call clarify only when you cannot do the requested work without a decision of the user. Call it '
    'alone, after other tools finish. The work then stops until the user answers, and the answer is the result of that '
    'call. An answer is not an approval. Whenever a safe choice exists, give each question a default: when no answer '
    f'comes in time, the work goes on with it; without a default the work ends. You can ask at most {QUESTIONS_PER_TURN} '
    'times.')
DESCRIPTION = (
    'Ask the user one or more questions that this background work cannot go on without. Put all of them in one call. '
    'Include short choices, or a placeholder when choices is omitted. Give each question a default when a safe choice '
    'exists. The work stops until the user answers; the answer is the result of this call.')
DEFAULT_PROPERTY = {
    'type': 'string',
    'description': 'What you do when the user does not answer in time, for example one of the choices.'}

REFUSED = ('This work cannot ask a question now. Decide with what you know and say in your answer what you decided, or '
           'end with a clear report of what is missing.')


def declaration(tool):
    """The declaration of ``clarify`` for background work: its own text, and a default for each question."""
    if tool['function']['name'] != 'clarify':
        return tool
    parameters = tool['function']['parameters']
    questions = parameters.get('properties', {}).get('questions', {})
    items = questions.get('items', {})
    if isinstance(items.get('properties'), dict):
        items = {**items, 'properties': {**items['properties'], 'default': DEFAULT_PROPERTY}}
        parameters = {**parameters, 'properties': {**parameters['properties'], 'questions': {**questions, 'items': items}}}
    return {**tool, 'function': {**tool['function'], 'description': DESCRIPTION, 'parameters': parameters}}


def questions_checked(value):
    """The normalized questions of one call, within the size of background work."""
    questions = validate_clarification_questions(value)
    if len(json.dumps(questions, ensure_ascii=False).encode('utf-8')) > QUESTIONS_BYTES:
        raise ProviderDenied('Invalid clarification request.')
    return questions


def called(arguments):
    """The questions that the arguments of a ``clarify`` call of background work ask, each with its default, if any."""
    return questions_checked(normalize_clarification(arguments, background=True))


def answer_checked(turn, question, text):
    """Refuse a malformed answer of the member: the turn, the number of its question and the text."""
    identifier(turn)
    if type(question) is not int or not 0 <= question < QUESTIONS_PER_TURN:
        raise ProviderDenied('Invalid background question.')
    bounded_text(text, ANSWER_BYTES)
    if not text.strip():
        raise ProviderDenied('Empty background answer.')


def waited(asked, now):
    """The seconds that a turn waited for the answers to its questions until ``now``."""
    return sum(max(0, min(now, item['until'], item['answered'] if item['answered'] is not None else now) - item['asked'])
               for item in asked)


def defaults(questions):
    """The stated default of each question, or None when one has none."""
    stated = [item.get('default') for item in questions]
    return None if None in stated else stated


def result(asked):
    """The result of the ``clarify`` call that asked: the member's answer, the stated defaults after its time, or None
    when the time passed and a question has no default."""
    if asked['state'] == 'answered':
        return ('The user answered. This is an answer and not an approval: an action that needs an approval still asks '
                f"for it.\n\n{asked['answer']}")
    stated = defaults(asked['questions'])
    if asked['state'] != 'expired' or stated is None:
        return None
    return ('The user did not answer in time. Go on with your stated default, and say so in your answer:\n\n'
            + '\n'.join(f"- {item['question']}\n  Default: {default}"
                        for item, default in zip(asked['questions'], stated, strict=True)))


def question_checked(value):
    """The closed ``question`` of a turn context: the turn's latest question and its state."""
    if (type(value) is not dict or set(value) != {'call', 'questions', 'until', 'state', 'answer'}
            or type(value['call']) is not str or not 1 <= len(value['call']) <= 128
            or type(value['until']) not in (int, float) or not 0 < value['until'] < 2**40
            or value['state'] not in ('open', 'answered', 'expired')
            or (value['state'] == 'answered') != (type(value['answer']) is str)
            or value['state'] != 'answered' and value['answer'] is not None):
        raise ProviderDenied('Agent context acknowledgment conflicts.')
    return {**value, 'questions': questions_checked(value['questions'])}
