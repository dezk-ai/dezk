"""Bounded rendering for a Hermes clarification completed by the host."""

from .firecracker import ProviderDenied


MAX_QUESTIONS = 5
MAX_CHOICES = 4
MAX_CHOICE_BYTES = 256
MAX_RENDERED_BYTES = 8 * 1024
REPLY_ONE = 'Reply with one choice, or type another answer.'
REPLY_MANY = 'Reply with one or more choices, or type another answer.'
# Hermes answers a bad call with an error the model can act on, and this is that answer.
RESEND = ('This clarify call could not be shown. Send clarify again with questions as a list of objects, each '
          'with question text and at most four short choices, or ask in your answer.')


def _text(value, limit):
    try:
        return (isinstance(value, str) and bool(value.strip())
                and len(value.strip().encode('utf-8')) <= limit)
    except UnicodeError:
        return False


def _choices(value):
    """Hermes's own tidying: stripped, no blanks, at most four. A refusal here ended the whole turn
    for a model that offered a fifth source (live run, 2026-11-06, `_normalize_questions` of Hermes 0.22.5)."""
    if type(value) is not list or not all(isinstance(choice, str) for choice in value):
        raise ProviderDenied('Invalid clarification request.')
    cleaned = list(dict.fromkeys(choice.strip() for choice in value if choice.strip()))[:MAX_CHOICES]
    if value and not cleaned or any(not _text(choice, MAX_CHOICE_BYTES) for choice in cleaned):
        raise ProviderDenied('Invalid clarification request.')
    return cleaned or None


def render_clarification(arguments):
    """Validate the closed tool arguments and return the visible Markdown answer."""
    if type(arguments) is not dict:
        raise ProviderDenied('Invalid clarification request.')
    # As Hermes reads a call, unknown fields are ignored. One question also arrives bare, as a model
    # that recalls an older schema sends it (live run, 2026-11-06).
    questions = arguments.get('questions', arguments if 'question' in arguments else None)
    if isinstance(questions, (dict, str)):
        questions = [questions]
    if type(questions) is list:
        questions = [{'question': item} if isinstance(item, str) else item for item in questions]
    if type(questions) is not list or not 1 <= len(questions) <= MAX_QUESTIONS:
        raise ProviderDenied('Invalid clarification request.')
    rendered = []
    for index, item in enumerate(questions, 1):
        if type(item) is not dict or not _text(item.get('question'), MAX_RENDERED_BYTES):
            raise ProviderDenied('Invalid clarification request.')
        item = {**item, 'question': item['question'].strip()}
        choices = None if item.get('choices') is None else _choices(item['choices'])
        item['multi_select'] = bool(item.get('multi_select')) and bool(choices)
        heading = item['question'] if len(questions) == 1 else f'{index}. {item["question"]}'
        parts = [heading]
        if choices:
            parts.extend(f'- {choice}' + (' *(recommended)*' if offset == 0 and len(choices) > 1 else '')
                         for offset, choice in enumerate(choices))
            parts.append(REPLY_MANY if item.get('multi_select') else REPLY_ONE)
        rendered.append('\n\n'.join(parts))
    result = '\n\n'.join(rendered)
    if len(result.encode('utf-8')) > MAX_RENDERED_BYTES:
        raise ProviderDenied('Invalid clarification request.')
    return result
