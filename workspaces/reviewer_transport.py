"""Host-only independent reviewer transport; an application guard, not authority.

There is no live model/provider adapter or activation here. The optional governed
execution core supplies durable audit reservations, budget, and replay protection.
"""
from copy import deepcopy
from hashlib import sha256
import json
import math
import socket
import time
from uuid import uuid4

from .alignment import (
    ACTION_PROPOSAL_FIELDS, CHECK_INPUT_LIMIT, action_proposal, default_context,
    verify_result,
)
from .identifiers import canonical_uuid, strict_loads
from .length_frame import frame, read_frame
from .unix_peer import peer_uid

REQUEST_LIMIT = CHECK_INPUT_LIMIT + 65536
RESPONSE_LIMIT = 8192
MAX_TIMEOUT = 10.0


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False, allow_nan=False).encode('utf-8')


def _digest(value):
    return sha256(_encode(value)).hexdigest()


def _decode(raw):
    return strict_loads(raw.decode('utf-8'))


def _uuid(value):
    return canonical_uuid(value, ValueError, 'Invalid reviewer identifier.')


def _binding(value):
    if type(value) is not dict or set(value) != {
            'owner', 'generation', 'run', 'policy_input_digest'}:
        raise ValueError('Invalid reviewer binding.')
    owner = value['owner']
    if type(owner) is not dict or set(owner) != {'tenant', 'subject', 'workspace'}:
        raise ValueError('Invalid reviewer owner.')
    for identifier in (*owner.values(), value['run']):
        _uuid(identifier)
    if type(value['generation']) is not int or not 1 <= value['generation'] < 2**63:
        raise ValueError('Invalid reviewer generation.')
    digest = value['policy_input_digest']
    if type(digest) is not str or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
        raise ValueError('Invalid reviewer policy binding.')
    return deepcopy(value)


def _timeout(value):
    if type(value) not in (float, int) or not math.isfinite(value) or not 0 < value <= MAX_TIMEOUT:
        raise ValueError('Invalid reviewer deadline.')
    return value


def _remaining(connection, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError('Reviewer deadline expired.')
    connection.settimeout(remaining)


def _peer(connection, uid):
    actual = peer_uid(connection)
    allowed = uid if isinstance(uid, frozenset) else frozenset({uid})
    if (not allowed or any(type(item) is not int or item < 0 for item in allowed)
            or actual not in allowed):
        raise ValueError('Reviewer peer denied.')


def _receive(connection, limit, deadline):
    # A peer that closes inside a frame raises FrameEnded, a ConnectionError: a transport
    # failure the governed adapter may ask again, not a bad answer.
    # A size outside the limit raises FrameSize, a ValueError.
    return _decode(read_frame(connection, limit, wait=lambda: _remaining(connection, deadline)))


def _send(connection, value, limit, deadline):
    raw = frame(_encode(value), limit)
    _remaining(connection, deadline)
    connection.sendall(raw)


def _request_checked(request, binding):
    if type(request) is not dict or set(request) != {
            'schema', 'nonce', 'binding', 'statement', 'subject', 'content', 'operation', 'mode'}:
        raise ValueError('Invalid reviewer request.')
    if type(request['schema']) is not int or request['schema'] != 1:
        raise ValueError('Invalid reviewer schema.')
    _uuid(request['nonce'])
    if _binding(request['binding']) != binding:
        raise ValueError('Reviewer binding mismatch.')
    if (request['subject'] != binding['owner']['subject']
            or request['operation'] != 'action.propose'
            or request['mode'] not in ('required', 'advisory')):
        raise ValueError('Reviewer action denied.')
    default_context(request['statement'])
    if len(_encode(request['statement'])) > 65536:
        raise ValueError('Reviewer statement exceeds limit.')
    content = request['content']
    if type(content) is not dict or set(content) != ACTION_PROPOSAL_FIELDS:
        raise ValueError('Invalid reviewer proposal.')
    normalized = action_proposal(
        content['class'], content['operation'], content['arguments'],
        destination=content['destination'], audience=content['audience'],
        authority=content['authority'])
    if type(content['schema']) is not int or content['schema'] != 1 or content != normalized:
        raise ValueError('Invalid reviewer proposal schema.')
    if (type(content['authority'].get('generation')) is not int
            or any(content['authority'].get(key) != binding[key]
                   for key in ('owner', 'run', 'generation'))):
        raise ValueError('Reviewer proposal authority mismatch.')
    return request


class UnixActionChecker:
    """Callable checker with routing and exact policy binding supplied by the host."""

    def __init__(self, path, *, service_uid, binding, timeout=5.0):
        if type(path) is not str or not path.startswith('/') or '\x00' in path:
            raise ValueError('An absolute reviewer socket path is required.')
        if type(service_uid) is not int or service_uid < 0:
            raise ValueError('Invalid reviewer service UID.')
        self.path, self.uid = path, service_uid
        self.binding, self.timeout = _binding(binding), _timeout(timeout)

    def __call__(self, statement, *, subject, content, operation=None, mode='advisory'):
        deadline = time.monotonic() + self.timeout
        request = _request_checked({
            'schema': 1, 'nonce': str(uuid4()), 'binding': deepcopy(self.binding),
            'statement': deepcopy(statement), 'subject': subject,
            'content': deepcopy(content), 'operation': operation, 'mode': mode,
        }, self.binding)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            _remaining(connection, deadline)
            connection.connect(self.path)
            _peer(connection, self.uid)
            _send(connection, request, REQUEST_LIMIT, deadline)
            response = _receive(connection, RESPONSE_LIMIT, deadline)
            _remaining(connection, deadline)
        if (type(response) is not dict or set(response) != {'schema', 'request_digest', 'result'}
                or type(response['schema']) is not int or response['schema'] != 1
                or response['request_digest'] != _digest(request)
                or not verify_result(response['result'], statement, subject=subject,
                                     content=content, operation=operation)
                or response['result']['mode'] != mode):
            raise ValueError('Reviewer result binding denied.')
        return response['result']


class ReviewerConnectionHandler:
    """One authenticated request per connection, using a separately governed evaluator.

The listener and its private directory are owned by the embedding host service.
The evaluator cannot be selected by the request. Its cancellation/accounting is
its own responsibility; a late result cannot be returned as a timely pass.
"""

    def __init__(self, *, client_uid, binding, statement, evaluator, timeout=5.0):
        # One caller, or a closed set: the model worker and the host browser
        # tool service both present the same run binding (ADR 0030).
        uids = client_uid if isinstance(client_uid, frozenset) else frozenset({client_uid})
        if (not uids or any(type(uid) is not int or uid < 0 for uid in uids)
                or not callable(evaluator)):
            raise ValueError('Invalid reviewer service configuration.')
        default_context(statement)
        self.uid, self.binding = client_uid, _binding(binding)
        self.statement, self.evaluator = deepcopy(statement), evaluator
        self.timeout = _timeout(timeout)

    def handle(self, connection):
        deadline = time.monotonic() + self.timeout
        _peer(connection, self.uid)
        request = _request_checked(_receive(connection, REQUEST_LIMIT, deadline), self.binding)
        if request['statement'] != self.statement:
            raise ValueError('Reviewer statement mismatch.')
        _remaining(connection, deadline)
        from .reviewer_execution import GovernedReviewerEvaluator
        if isinstance(self.evaluator, GovernedReviewerEvaluator):
            result = self.evaluator.evaluate_request(deepcopy(request))
        else:
            result = self.evaluator(
                deepcopy(self.statement), subject=request['subject'],
                content=deepcopy(request['content']), operation=request['operation'], mode=request['mode'])
        if (not verify_result(result, self.statement, subject=request['subject'],
                              content=request['content'], operation=request['operation'])
                or result['mode'] != request['mode']):
            raise ValueError('Invalid independent reviewer result.')
        _send(connection, {'schema': 1, 'request_digest': _digest(request), 'result': result},
              RESPONSE_LIMIT, deadline)
