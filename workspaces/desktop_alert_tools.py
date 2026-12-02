"""Run-bound bot request for a signed-in member alert.

The content service records the request.
The notifier delivers it later, outside the run.
"""

import json

from .firecracker import ProviderDenied


DECLARATION = {'type': 'function', 'function': {
    'name': 'desktop.alert',
    'description': ('Send a visible alert to the member who owns this conversation. '
                    'Use when the member asked to be alerted or when the result needs their attention. '
                    'Use text for a short plain message. '
                    'When the member asks to receive a report, read the full report and pass its Markdown body in markdown. '
                    'If the report is in a workspace file, read that file before calling this tool. '
                    'A ticker line, filename, or summary alone does not attach the report. '
                    'Long text is kept as the full alert with a short notification preview. '
                    'The signed-in app shows the formatted report in a scrollable alert and history. '
                    'Choose info, warning, or critical severity when appropriate. '
                    'An empty call uses the generic text for compatibility. '
                    'The result confirms only that the request was queued, not delivery.'),
    'parameters': {'type': 'object', 'properties': {
        'text': {'type': 'string', 'description': 'Short plain message or preview. A report needs markdown too.'},
        'markdown': {'type': 'string', 'description': 'Full report body in Markdown, not its path or summary.'},
        'severity': {'type': 'string', 'enum': ['info', 'warning', 'critical']}},
                   'required': [], 'additionalProperties': False}}}


def alert_text(value):
    if (type(value) is not str or not 1 <= len(value) <= 200
            or len(value.encode('utf-8')) > 400 or value != value.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ProviderDenied('Invalid alert text.')
    return value


def alert_markdown(value):
    if (type(value) is not str or not value.strip() or len(value.encode('utf-8')) > 16384
            or len(value.splitlines()) > 400 or '\x00' in value
            or any(ord(char) < 32 and char not in '\n\r\t' for char in value)):
        raise ProviderDenied('Invalid alert Markdown.')
    return value.replace('\r\n', '\n').replace('\r', '\n')


def markdown_preview(value):
    lines = [line.strip().lstrip('#*- ').replace('**', '').replace('`', '')
             for line in value.splitlines()[:10]]
    plain = ' '.join(line for line in lines if line).replace('\t', ' ')
    plain = plain[:200].strip()
    while len(plain.encode('utf-8')) > 400:
        plain = plain[:-1]
    return alert_text(plain.strip() or 'Your agent sent you an alert.')


def alert_severity(value):
    if value not in ('info', 'warning', 'critical') or type(value) is not str:
        raise ProviderDenied('Invalid alert severity.')
    return value


class DesktopAlertToolExecutor:
    def __init__(self, content):
        if not callable(content):
            raise ProviderDenied('Desktop alert content effect unavailable.')
        self.content = content

    def execute(self, grant, _request, call):
        if (type(call) is not dict or call.get('name') != 'desktop.alert'
                or type(call.get('arguments')) is not dict):
            raise ProviderDenied('Invalid desktop alert call.')
        arguments = call['arguments']
        if set(arguments) - {'text', 'markdown', 'severity'}:
            return json.dumps({'queued': False, 'reason': 'invalid-arguments',
                               'guidance': 'No alert was requested. Use only text, markdown, and severity.'},
                              separators=(',', ':'), sort_keys=True)
        try:
            markdown = alert_markdown(arguments['markdown']) if 'markdown' in arguments else None
            text = None
            if 'text' in arguments:
                try:
                    text = alert_text(arguments['text'])
                except ProviderDenied:
                    if markdown is not None:
                        raise
                    markdown = alert_markdown(arguments['text'])
                    text = markdown_preview(markdown)
            severity = alert_severity(arguments['severity']) if 'severity' in arguments else 'info'
        except ProviderDenied:
            return json.dumps({'queued': False, 'reason': 'invalid-arguments',
                               'guidance': 'No alert was requested. Use nonempty text or Markdown up to 16 KiB and 400 lines, with info, warning, or critical severity.'},
                              separators=(',', ':'), sort_keys=True)
        values = {}
        if text is not None:
            values['text'] = text
        if markdown is not None:
            values['markdown'] = markdown
        if 'severity' in arguments:
            values['severity'] = severity
        result = self.content(grant, 'desktop.alert', **values)
        if result not in ({'queued': True}, {'queued': False, 'reason': 'already-requested'}):
            raise ProviderDenied('Invalid desktop alert result.')
        return json.dumps(result, separators=(',', ':'), sort_keys=True)


def desktop_alert_host_tools(executor):
    if not isinstance(executor, DesktopAlertToolExecutor):
        raise ProviderDenied('Desktop alert tool executor unavailable.')
    return {'desktop.alert': {'declaration': DECLARATION, 'execute': executor.execute,
                              'action_class': 'automation', 'execution': 'guest-called'}}
