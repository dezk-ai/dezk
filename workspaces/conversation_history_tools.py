"""Bounded search of the current owner's retained bot conversations.

The host content service derives the owner and bot from the admitted run.
The model supplies only search text and a small result limit.
This is a user-facing history read, not tenant-audit access or guest SessionDB.
"""
import json

from .errors import ProviderDenied


TOOL_NAME = 'conversation_history.search'
QUERY_LIMIT = 256
MAX_RESULTS = 10
RESULT_LIMIT = 32 * 1024
ARGUMENT_REFUSAL = {'ran': False, 'refused': 'tool-arguments-invalid',
                    'guidance': 'Nothing was searched. Give query as text of at most %d bytes, such as a few key '
                                'words, limit as a whole number from 1 to %d, and kind as all, messages or work; '
                                'or leave limit and kind out.' % (QUERY_LIMIT, MAX_RESULTS)}
# dezk-ai/dezk#363: what the search reads: the turns' messages and answers, the work log of each finished turn, or both.
KINDS = ('all', 'messages', 'work')


DECLARATION = {'type': 'function', 'function': {
    'name': TOOL_NAME,
    'description': (
        'Search this user\'s retained conversations with this agent, including conversations '
        'closed by Reset context, and the work log of their turns. The host writes one work log entry for each '
        'finished turn: its time, origin, outcome, tool calls, files written, and first answer line or [SILENT]. '
        'Use it when older conversation details or earlier work would help, for example before you do work again. '
        'It never searches another user or another agent.'),
    'parameters': {
        'type': 'object',
        'properties': {
            'query': {'type': 'string', 'description': 'Text to find in prior user messages, answers and work log '
                                                       'entries, such as a tool name, a file path or a word.'},
            'limit': {'type': 'integer', 'description': f'Maximum matches to return, 1 through {MAX_RESULTS}.'},
            'kind': {'type': 'string', 'enum': list(KINDS),
                     'description': 'What to search: all (the default), messages, or work (the work log only).'},
        },
        'required': ['query'],
        'additionalProperties': False,
    },
}}


class ConversationHistoryToolExecutor:
    def __init__(self, content):
        if not callable(content):
            raise ProviderDenied('Conversation history search unavailable.')
        self.content = content

    def execute(self, grant, request, call):
        try:
            name, arguments = call['name'], call['arguments']
        except (KeyError, TypeError) as exc:
            raise ProviderDenied('Conversation history tool binding denied.') from exc
        if name != TOOL_NAME:
            raise ProviderDenied('Invalid conversation history search.')
        query = arguments.get('query') if isinstance(arguments, dict) else None
        limit = arguments.get('limit', 5) if isinstance(arguments, dict) else None
        kind = arguments.get('kind', 'all') if isinstance(arguments, dict) else None
        if (not isinstance(arguments, dict) or set(arguments) - {'query', 'limit', 'kind'}
                or type(query) is not str or not query.strip()
                or len(query.encode('utf-8')) > QUERY_LIMIT
                or type(limit) is not int or not 1 <= limit <= MAX_RESULTS or kind not in KINDS):
            # The model reads a refusal and corrects its call; a raised denial ended the whole
            # turn (dev, 2026-11-18, a LinkedIn turn of 168 steps). Nothing is searched.
            return json.dumps(ARGUMENT_REFUSAL, sort_keys=True, separators=(',', ':'))
        result = self.content(grant, 'conversation.search', query=query.strip(), limit=limit,
                              **({'kind': kind} if kind != 'all' else {}))
        encoded = json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        if len(encoded.encode('utf-8')) > RESULT_LIMIT:
            raise ProviderDenied('Conversation history search result too large.')
        return encoded


def conversation_history_host_tools(executor):
    if not isinstance(executor, ConversationHistoryToolExecutor):
        raise ProviderDenied('Conversation history tool executor unavailable.')
    return {TOOL_NAME: {
        'declaration': DECLARATION,
        'execute': executor.execute,
        'action_class': 'connector',
        'execution': 'guest-called',
        'programmatic_read': True,
        'concurrent_read': True,
    }}
