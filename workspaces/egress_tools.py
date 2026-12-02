"""Egress access requests as guest-called host tools (ADR 0120).

The model sees two functions: ``egress.propose`` and ``egress.list``. The
guest's loop calls them itself over ``tool.call``; the host executes each one
as a content effect of the admitted turn, so the request is bound to the
tenant, the subject, the bot and the run that the dispatch grant names, and
never to anything the model supplied. Every call is reviewed by the required
action reviewer under the ``automation`` class before it runs.

A proposal creates one pending request an administrator reviews on the
Network tab. It is an application guard and a workflow record: it grants
nothing now, and nothing here changes what a running generation may reach.
"""
import json

from .firecracker import ProviderDenied

RESULT_LIMIT = 8 * 1024
DESTINATION_LIMIT = 300
REASON_LIMIT = 512

DECLARATIONS = {
    'egress.propose': {
        'description': (
            'Ask an administrator for network access this workspace was denied. '
            'Give destination as exactly one public hostname (optionally with :443), for example '
            'example.org or example.org:443, or exactly one IPv4 CIDR with tcp and a port or port '
            'interval, for example 203.0.113.0/24 tcp 443 or 203.0.113.0/24 tcp 8000-8080. '
            'Wildcards, private, loopback and metadata addresses are refused. '
            'The call creates a request that an administrator reviews later; it grants nothing now, '
            'and the result state is pending. A result with a refused field names a closed reason '
            'why no request was created. Tell the user that a request is pending and do not retry '
            'the fetch in this turn; the access, if approved, applies to a later turn.'),
        'properties': {
            'destination': {'type': 'string',
                            'description': f'One hostname[:443] or one "CIDR tcp port[-port]"; at most {DESTINATION_LIMIT} bytes.'},
            'reason': {'type': 'string',
                       'description': f'Why the access is needed, shown to the administrator; at most {REASON_LIMIT} bytes.'},
        },
        'required': ['destination', 'reason']},
    'egress.list': {
        'description': ('List the egress access requests of this user with their identifiers, states '
                        '(pending, approved, rejected, expired), destinations and the administrator\'s note.'),
        'properties': {}, 'required': []},
}


def _declaration(name, spec):
    return {'type': 'function', 'function': {
        'name': name, 'description': spec['description'],
        'parameters': {'type': 'object', 'properties': spec['properties'], 'required': spec['required'],
                       'additionalProperties': False}}}


def _text_ok(value, limit):
    return (type(value) is str and bool(value.strip()) and len(value.encode('utf-8')) <= limit
            and not any(ord(character) < 32 or ord(character) == 127 for character in value))


def _encode(result):
    encoded = json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    if len(encoded.encode('utf-8')) > RESULT_LIMIT:
        raise ProviderDenied('Egress tool result too large.')
    return encoded


def _answer_ok(result):
    if type(result) is not dict:
        return False
    if set(result) == {'refused'}:
        return type(result['refused']) is str and 1 <= len(result['refused']) <= 64
    return (set(result) == {'id', 'state', 'destination'} and result['state'] == 'pending'
            and type(result['id']) is str and type(result['destination']) is str)


def _list_ok(result):
    return (type(result) is list and len(result) <= 32 and all(
        type(item) is dict and set(item) == {'id', 'state', 'destination', 'note'}
        and all(type(item[key]) is str for key in item) for item in result))


class EgressToolExecutor:
    """Run-bound execution: ``content(grant, action, **values)`` is the worker
    session's content effect call, which binds the run and rechecks its grant."""

    def __init__(self, content):
        if not callable(content):
            raise ProviderDenied('Egress tool content effect unavailable.')
        self.content = content

    def execute(self, grant, request, call):
        try:
            name, arguments = call['name'], call['arguments']
        except (KeyError, TypeError) as exc:
            raise ProviderDenied('Egress tool binding denied.') from exc
        if name not in DECLARATIONS or not isinstance(arguments, dict):
            raise ProviderDenied('Unknown egress tool.')
        allowed = set(DECLARATIONS[name]['properties'])
        if set(arguments) - allowed or not set(DECLARATIONS[name]['required']) <= set(arguments):
            # A missing or foreign argument has run nothing either; it once ended
            # a member's newspaper turn (2026-10-02). The model reads the same
            # closed refusal as for invalid text and the turn goes on.
            return _encode({'refused': 'invalid-arguments'})
        if name == 'egress.propose':
            if (not _text_ok(arguments['destination'], DESTINATION_LIMIT)
                    or not _text_ok(arguments['reason'], REASON_LIMIT)):
                # Overlong or control-character text: no effect has run, so the
                # model reads a closed refusal and the turn goes on.
                return _encode({'refused': 'invalid-arguments'})
            result = self.content(grant, 'egress.propose', destination=arguments['destination'],
                                  reason=arguments['reason'])
            if not _answer_ok(result):
                raise ProviderDenied('Invalid egress request result.')
        else:
            result = self.content(grant, 'egress.list')
            if not _list_ok(result):
                raise ProviderDenied('Invalid egress request list.')
        return _encode(result)


def egress_host_tools(executor):
    """The closed host tool table for the ModelBroker: reviewed automation, guest-called."""
    if not isinstance(executor, EgressToolExecutor):
        raise ProviderDenied('Egress tool executor unavailable.')
    return {name: {'declaration': _declaration(name, spec), 'execute': executor.execute,
                   'action_class': 'automation', 'execution': 'guest-called'}
            for name, spec in DECLARATIONS.items()}
