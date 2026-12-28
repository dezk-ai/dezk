"""Bounded rendering for a Hermes clarification completed by the host."""

from .errors import ProviderDenied


MAX_QUESTIONS = 5
MAX_CHOICES = 6
MAX_CHOICE_BYTES = 256
MAX_PLACEHOLDER_BYTES = 128
MAX_DEFAULT_BYTES = 512
MAX_RENDERED_BYTES = 8 * 1024
REPLY_ONE = 'Reply with one choice, or type another answer.'
REPLY_MANY = 'Reply with one or more choices, or type another answer.'
# Hermes answers a bad call with an error the model can act on, and this is that answer.
RESEND = ('This clarify call could not be shown. Send clarify again with questions as a list of objects, each '
          'with question text and at most six short choices, or ask in your answer.')


def _text(value, limit):
    try:
        return (isinstance(value, str) and bool(value.strip())
                and len(value.strip().encode('utf-8')) <= limit)
    except UnicodeError:
        return False


def _choices(value):
    """Tidy choices (stripped, no blanks, capped at ``MAX_CHOICES``) because the host completes
    ``clarify`` directly before Hermes runs; a refusal ended the whole turn for a model that
    offered extra choices (live run, 2026-11-06, ``_normalize_questions`` of Hermes 0.22.5)."""
    if type(value) is not list or not all(isinstance(choice, str) for choice in value):
        raise ProviderDenied('Invalid clarification request.')
    cleaned = list(dict.fromkeys(choice.strip() for choice in value if choice.strip()))[:MAX_CHOICES]
    if value and not cleaned or any(not _text(choice, MAX_CHOICE_BYTES) for choice in cleaned):
        raise ProviderDenied('Invalid clarification request.')
    return cleaned or None


def _render_questions(questions):
    rendered = []
    for index, item in enumerate(questions, 1):
        heading = item['question'] if len(questions) == 1 else f'{index}. {item["question"]}'
        parts = [heading]
        choices = item['choices']
        if choices:
            parts.extend(f'- {choice}' + (' *(recommended)*' if offset == 0 and len(choices) > 1 else '')
                         for offset, choice in enumerate(choices))
            parts.append(REPLY_MANY if item['multi_select'] else REPLY_ONE)
        rendered.append('\n\n'.join(parts))
    result = '\n\n'.join(rendered)
    if len(result.encode('utf-8')) > MAX_RENDERED_BYTES:
        raise ProviderDenied('Invalid clarification request.')
    return result


def _hint(value, limit):
    if isinstance(value, str) and _text(value, limit):
        return value.strip()
    return None


def normalize_clarification(arguments, *, background=False):
    """Validate tool arguments and return the closed list of normalized question dicts. A question of ``background``
    work (ADR 0316) keeps its ``default``, for the case that nobody answers in time."""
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
    normalized = []
    for item in questions:
        if type(item) is not dict or not _text(item.get('question'), MAX_RENDERED_BYTES):
            raise ProviderDenied('Invalid clarification request.')
        choices = [] if item.get('choices') is None else (_choices(item['choices']) or [])
        placeholder = None if choices else _hint(item.get('placeholder'), MAX_PLACEHOLDER_BYTES)
        default = _hint(item.get('default'), MAX_DEFAULT_BYTES) if background else None
        entry = {
            'question': item['question'].strip(),
            'choices': choices,
            'multi_select': bool(item.get('multi_select')) and bool(choices),
        }
        if placeholder is not None:
            entry['placeholder'] = placeholder
        if default is not None:
            entry['default'] = default
        normalized.append(entry)
    _render_questions(normalized)
    return normalized


def validate_clarification_questions(value):
    """Validate the closed normalized clarification list shape and return a clean copy."""
    if type(value) is not list or not 1 <= len(value) <= MAX_QUESTIONS:
        raise ProviderDenied('Invalid clarification request.')
    validated = []
    required = {'question', 'choices', 'multi_select'}
    allowed = required | {'placeholder', 'default'}
    for item in value:
        if type(item) is not dict or not (required <= set(item) <= allowed):
            raise ProviderDenied('Invalid clarification request.')
        if not _text(item['question'], MAX_RENDERED_BYTES):
            raise ProviderDenied('Invalid clarification request.')
        choices = item['choices']
        if type(choices) is not list or len(choices) > MAX_CHOICES or any(
                not _text(choice, MAX_CHOICE_BYTES) for choice in choices):
            raise ProviderDenied('Invalid clarification request.')
        if type(item['multi_select']) is not bool or (item['multi_select'] and not choices):
            raise ProviderDenied('Invalid clarification request.')
        entry = {
            'question': item['question'].strip(),
            'choices': [choice.strip() for choice in choices],
            'multi_select': item['multi_select'],
        }
        if 'placeholder' in item:
            if choices or not _text(item['placeholder'], MAX_PLACEHOLDER_BYTES):
                raise ProviderDenied('Invalid clarification request.')
            entry['placeholder'] = item['placeholder'].strip()
        if 'default' in item:
            if not _text(item['default'], MAX_DEFAULT_BYTES):
                raise ProviderDenied('Invalid clarification request.')
            entry['default'] = item['default'].strip()
        validated.append(entry)
    _render_questions(validated)
    return validated


def render_clarification(arguments):
    """Validate raw tool arguments or a normalized list and return the visible Markdown answer."""
    questions = (validate_clarification_questions(arguments) if isinstance(arguments, list)
                 else normalize_clarification(arguments))
    return _render_questions(questions)
