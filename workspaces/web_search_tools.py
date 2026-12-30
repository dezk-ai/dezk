"""ADR 0259: the host runs `web_search` and `web_extract` for a host-loop turn.

The model sees the Hermes names and result shapes, and no guest code takes part.
This module is an application guard. The web search service, custody and the
connector authority each deny on their own.
"""
import json
import threading

from .web_search_contract import (DESCRIPTION_BYTES, ERRORS, EXTRACT_OPERATION, EXTRACT_TOOL_NAME, OPERATION,
                                  EXTRACT_LIMIT_ERROR, EXTRACT_TURN_LIMIT, SEARCH_LIMIT, TITLE_BYTES, TOOL_NAME, TURN_LIMIT, SearchArgumentsDenied, clean_text,
                                  failure_result, plain_text, valid_url, validate_arguments,
                                  validate_extract_arguments)

CITATION_LIMIT = 512
# The source field, the result field it comes from, and its byte bound.
SOURCE_TEXT = (('title', 'title', TITLE_BYTES), ('snippet', 'description', DESCRIPTION_BYTES))
OPERATIONS = {TOOL_NAME: (OPERATION, validate_arguments), EXTRACT_TOOL_NAME: (EXTRACT_OPERATION, validate_extract_arguments)}


def _text(value):
    return json.dumps(value, indent=2, ensure_ascii=False)


def _failed(error):
    return _text({'success': False, 'error': error})


def _source_text(item):
    """The cleaned title and snippet of one result that pass the plain text check.
    A field that is empty or fails the check is left out; the source is still recorded."""
    return {key: text for key, field, limit in SOURCE_TEXT
            if plain_text(text := clean_text(item.get(field), limit), limit)}


class HostWebTools:
    """One run's web tool calls. `call_service(request)` sends one request to the web search
    service; `record_source(grant, source)` keeps a result URL as a source of the turn.
    `headers` are the further provider headers of the turn (`workspaces.provider_headers`), usually none."""

    def __init__(self, call_service, record_source, headers=None):
        self.further = {'headers': dict(headers)} if headers else {}
        self.call_service, self.record_source, self.calls, self.reads = call_service, record_source, 0, 0
        self._lock = threading.Lock()

    def run(self, grant, name, arguments, *, cancelled=None):
        """The tool result text. A malformed call runs nothing, so the model can repair it."""
        if cancelled is not None and cancelled.is_set():
            return _failed('Cancelled.')
        operation, checked = OPERATIONS[name]
        try:
            first, second = checked(arguments)
        except SearchArgumentsDenied as exc:
            return _failed(f'Nothing ran. {exc}')
        # Searches and page reads count against separate turn budgets; reserve atomically so
        # concurrent web tool calls in one round or across delegated children cannot overshoot.
        with self._lock:
            if cancelled is not None and cancelled.is_set():
                return _failed('Cancelled.')
            if name == EXTRACT_TOOL_NAME:
                if self.reads >= EXTRACT_TURN_LIMIT:
                    return _failed(EXTRACT_LIMIT_ERROR)
                self.reads += 1
            else:
                if self.calls >= TURN_LIMIT:
                    return _failed(failure_result(SEARCH_LIMIT)['error'])
                self.calls += 1
        reply = self.call_service({
            'action': 'call', 'owner': dict(grant['owner']), 'dispatch': grant['run'], 'operation': operation,
            'arguments': {'urls': first, 'char_limit': second} if name == EXTRACT_TOOL_NAME
            else {'query': first, 'limit': second}, **self.further})
        if cancelled is not None and cancelled.is_set():
            return _failed('Cancelled.')
        outcome = reply.get('outcome') if isinstance(reply, dict) else None
        if outcome not in ('read', 'empty'):
            return _failed(ERRORS.get(outcome, ERRORS['unknown']))
        data = reply['result']['data']
        for item in data.get('web', data.get('results')):
            if cancelled is not None and cancelled.is_set():
                return _failed('Cancelled.')
            if len(item['url']) <= CITATION_LIMIT and not item.get('error') and valid_url(item['url']):
                self.record_source(grant, {'citation': item['url'], 'provider': 'web-search',
                                           'operation': OPERATION, 'dispatch': grant['run'], **_source_text(item)})
        return _text({'results': data['results']} if name == EXTRACT_TOOL_NAME else {'success': True, 'data': data})
