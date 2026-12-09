"""Run-bound structured problem reporting for unattended scheduled turns (ADR 0306).

The tool is offered only on turns woken by a schedule, never on interactive turns
or delegated children. The content service verifies schedule origin, caps reports
per turn, and emits a closed, content-free operator log line while the bounded
structured result stays in the turn's encrypted conversation transcript.
"""

import json
import re

from .firecracker import ProviderDenied

TOOL_NAME = 'routine.report_problem'
CATEGORIES = ('missing_input', 'credential_or_permission', 'tool_failure', 'environment', 'ambiguous_task')
MAX_REPORTS_PER_TURN = 5
SUMMARY_LIMIT = 512
TOOL_LIMIT = 64
CALL_ID_LIMIT = 128
_TOOL_PATTERN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$')
_CALL_ID_PATTERN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$')

DECLARATION = {'type': 'function', 'function': {
    'name': TOOL_NAME,
    'description': (
        'Report a concrete problem with this scheduled routine\'s task or environment, such as a '
        'missing file or input, an expired or refused credential, a silent or broken tool failure, '
        'a workspace environment issue, or an ambiguous instruction. Available only on unattended '
        'scheduled runs. Never include secrets, tokens, or passwords in summary. Calling this '
        'tool records a structured diagnostic and grants no additional permissions.'
    ),
    'parameters': {'type': 'object', 'properties': {
        'category': {'type': 'string', 'enum': list(CATEGORIES),
                     'description': 'Closed problem category.'},
        'tool': {'type': 'string',
                 'description': 'Optional name of the tool involved, up to 64 ASCII characters.'},
        'summary': {'type': 'string',
                    'description': 'Short plain-text summary of the problem (at most 512 UTF-8 bytes, no secrets).'},
    }, 'required': ['category', 'summary'], 'additionalProperties': False}}}


def problem_category(value):
    if type(value) is not str or value not in CATEGORIES:
        raise ProviderDenied('Invalid routine problem category.')
    return value


def problem_tool(value):
    if type(value) is not str or len(value) > TOOL_LIMIT or not _TOOL_PATTERN.fullmatch(value):
        raise ProviderDenied('Invalid routine problem tool name.')
    return value


def problem_call_id(value):
    if type(value) is not str or len(value) > CALL_ID_LIMIT or not _CALL_ID_PATTERN.fullmatch(value):
        raise ProviderDenied('Invalid routine problem call identifier.')
    return value


def problem_summary(value):
    if (type(value) is not str or not value.strip() or len(value.encode('utf-8')) > SUMMARY_LIMIT
            or '\x00' in value or any(ord(char) < 32 and char not in '\n\r\t' for char in value)):
        raise ProviderDenied('Invalid routine problem summary.')
    return ' '.join(value.split())


class RoutineProblemToolExecutor:
    """Validate and forward a scheduled turn's structured problem report to the host content effect."""

    def __init__(self, content):
        if not callable(content):
            raise ProviderDenied('Routine problem content effect unavailable.')
        self.content = content

    def execute(self, grant, _request, call):
        if (type(call) is not dict or call.get('name') != TOOL_NAME
                or type(call.get('arguments')) is not dict):
            raise ProviderDenied('Invalid routine problem call.')
        arguments = call['arguments']
        if set(arguments) - {'category', 'tool', 'summary'} or not {'category', 'summary'} <= set(arguments):
            return json.dumps({
                'reported': False, 'reason': 'invalid-arguments',
                'guidance': 'Provide category and summary, with optional tool name only.',
            }, separators=(',', ':'), sort_keys=True)
        try:
            category = problem_category(arguments['category'])
            summary = problem_summary(arguments['summary'])
            tool = problem_tool(arguments['tool']) if 'tool' in arguments and arguments['tool'] != '' else None
        except ProviderDenied:
            return json.dumps({
                'reported': False, 'reason': 'invalid-arguments',
                'guidance': ('Use one of ' + ', '.join(CATEGORIES)
                             + ', a plain summary up to 512 UTF-8 bytes, and an optional ASCII tool name.'),
            }, separators=(',', ':'), sort_keys=True)
        values = {'category': category, 'summary': summary}
        if tool is not None:
            values['tool'] = tool
        if 'id' in call and call['id'] is not None:
            values['call_id'] = problem_call_id(call['id'])
        result = self.content(grant, 'routine.problem', **values)
        if not isinstance(result, dict):
            raise ProviderDenied('Invalid routine problem result.')
        if result in ({'reported': False, 'reason': 'not-scheduled'},
                      {'reported': False, 'reason': 'limit-reached'}):
            return json.dumps(result, separators=(',', ':'), sort_keys=True)
        if (set(result) != {'reported', 'category', 'count'}
                or result['reported'] is not True
                or result['category'] != category
                or type(result['count']) is not int
                or not 1 <= result['count'] <= MAX_REPORTS_PER_TURN):
            raise ProviderDenied('Invalid routine problem result.')
        return json.dumps(result, separators=(',', ':'), sort_keys=True)


def routine_problem_host_tools(executor):
    """The closed host tool entry for unattended routine problem reporting."""
    if not isinstance(executor, RoutineProblemToolExecutor):
        raise ProviderDenied('Routine problem tool executor unavailable.')
    return {TOOL_NAME: {'declaration': DECLARATION, 'execute': executor.execute,
                        'action_class': 'automation', 'execution': 'guest-called'}}
