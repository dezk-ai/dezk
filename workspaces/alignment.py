"""Company alignment context and checker application guard.

This module does not grant authority or enforce external effects.
"""
from copy import deepcopy
from hashlib import sha256
import json

from .model_protocol import MAX_CONTEXT_BYTES


CHECKER_VERSION = 1
# ADR 0024: the checker accepts every context that the host may send, without truncation (1,280 KiB).
CHECK_INPUT_LIMIT = MAX_CONTEXT_BYTES
# Shown to the member under the reply; the chat hides it for an
# advisory check, which a company without a checker does not need to hear about.
# A request over the checker's input limit is not checked, and says so; an advisory check goes on, as for
# any advisory result, and a required check holds. It no longer ends the turn with a generic refusal.
TOO_LONG_REASON = (f'This request was too long for the guidance check (over {CHECK_INPUT_LIMIT // 1024:,} KiB), '
                   'so it was not checked. '
                   'A shorter conversation is checked again.')
UNCONFIGURED_REASON = ('No guidance checker is set up for your company. '
                       'A security administrator can set one up or turn the check off.')
RESULT_FIELDS = {
    'checker_version', 'statement_version', 'request_digest', 'decision', 'mode', 'reason',
}
ACTION_CLASSES = frozenset({
    'automation', 'computer-use', 'connector', 'delegation', 'shell',
})
ACTION_PROPOSAL_FIELDS = {
    'schema', 'class', 'operation', 'arguments', 'destination', 'audience', 'authority',
}


class RequiredCheckDenied(ValueError):
    """A required application-guard result did not permit the exact work."""

    def __init__(self, result):
        super().__init__('Required company alignment check denied.')
        self.result = result


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False, allow_nan=False)


def _reviewed(subject, content, operation):
    reviewed = {'subject': subject, 'content': content}
    if operation is not None:
        reviewed['operation'] = operation
    return reviewed


def _measured_digest(subject, content, operation):
    """Canonicalise the reviewed work once: return its digest and whether it is over the checker's bound."""
    reviewed = _reviewed(subject, content, operation)
    try:
        encoded = _canonical(reviewed).encode()
    except (TypeError, UnicodeError, ValueError) as exc:
        raise ValueError('Checker input is invalid.') from exc
    if not encoded:
        raise ValueError('Checker input is invalid.')
    return sha256(encoded).hexdigest(), len(encoded) > CHECK_INPUT_LIMIT


def _bounded_digest(subject, content, operation):
    """The digest of work that a checker may read; over the bound it is refused."""
    digest, over = _measured_digest(subject, content, operation)
    if over:
        raise ValueError('Checker input exceeds its limit.')
    return digest


def _result(statement_version, reviewed, *, decision, mode, reason):
    return _digest_result(statement_version, sha256(_canonical(reviewed).encode()).hexdigest(),
                          decision=decision, mode=mode, reason=reason)


def _digest_result(statement_version, request_digest, *, decision, mode, reason):
    return {
        'checker_version': CHECKER_VERSION,
        'statement_version': statement_version,
        'request_digest': request_digest,
        'decision': decision,
        'mode': mode,
        'reason': reason,
    }


def default_context(statement):
    """Return trusted, versioned guidance suitable for a managed model request."""
    if not isinstance(statement, dict) or not statement.get('published'):
        raise ValueError('A published company statement is required.')
    version = statement.get('version')
    guidance = statement.get('guidance')
    if type(version) is not int or version < 1 or not isinstance(guidance, str) or not guidance.strip():
        raise ValueError('Published statement is invalid.')
    return {'kind': 'company-alignment', 'version': version, 'guidance': guidance}


def check(statement, *, subject, content, operation=None, mode='advisory'):
    """Report the absence of a configured semantic checker without claiming a pass."""
    context = default_context(statement)
    if mode not in {'advisory', 'required'}:
        raise ValueError('Unknown checker mode.')
    return _digest_result(context['version'], _bounded_digest(subject, content, operation),
                   decision='unavailable' if mode == 'advisory' else 'hold',
                   mode=mode, reason=UNCONFIGURED_REASON)


def _verified(result, statement_version, request_digest):
    if not isinstance(result, dict) or set(result) != RESULT_FIELDS:
        return False
    try:
        reason = result['reason']
        valid_decisions = {'advisory': {'pass', 'concern', 'unavailable'},
                           'required': {'pass', 'block', 'hold'}}
        return (type(result['checker_version']) is int
                and result['checker_version'] == CHECKER_VERSION
                and type(result['statement_version']) is int
                and result['statement_version'] == statement_version
                and result['request_digest'] == request_digest
                and result['decision'] in valid_decisions[result['mode']]
                and isinstance(reason, str) and 0 < len(reason.encode()) <= 4096)
    except (KeyError, TypeError, UnicodeError, ValueError):
        return False


def verify_result(result, statement, *, subject, content, operation=None):
    """Verify that a result covers the exact request and current statement version."""
    if not isinstance(result, dict) or set(result) != RESULT_FIELDS:
        return False
    try:
        context = default_context(statement)
        request_digest, over = _measured_digest(subject, content, operation)
    except (KeyError, TypeError, UnicodeError, ValueError):
        return False
    if over and result.get('reason') != TOO_LONG_REASON:
        return False
    return _verified(result, context['version'], request_digest)


def review(statement, *, subject, content, operation, checker=check, mode='advisory'):
    """Review bounded exact work and normalize checker failure by configured mode."""
    guidance = default_context(statement)
    if mode not in {'advisory', 'required'}:
        raise ValueError('Unknown checker mode.')
    # The work is canonicalised and digested once per review; the checker's
    # result is verified against that digest.
    request_digest, over = _measured_digest(subject, content, operation)
    if over:
        # No checker reads work past its bound: the result names the reason, for the exact request.
        return _digest_result(guidance['version'], request_digest, mode=mode, reason=TOO_LONG_REASON,
                              decision='unavailable' if mode == 'advisory' else 'hold')
    try:
        if checker is check:
            # The built-in checker reads its arguments only.
            result = check(statement, subject=subject, content=content, operation=operation, mode=mode)
        else:
            result = checker(deepcopy(statement), subject=subject, content=deepcopy(content),
                             operation=operation, mode=mode)
    except Exception:
        decision = 'unavailable' if mode == 'advisory' else 'hold'
        return _digest_result(guidance['version'], request_digest, decision=decision, mode=mode,
                       reason='The guidance check was not available. Try again shortly.')
    if not _verified(result, guidance['version'], request_digest) or result['mode'] != mode:
        decision = 'unavailable' if mode == 'advisory' else 'hold'
        return _digest_result(guidance['version'], request_digest, decision=decision, mode=mode,
                       reason='The guidance check gave an unusable result. Try again shortly.')
    return result


def action_proposal(action_class, operation, arguments, *, destination=None,
                    audience=None, authority=None):
    """Return one closed, bounded action proposal for independent review."""
    if not isinstance(action_class, str) or action_class not in ACTION_CLASSES:
        raise ValueError('Unsupported action class.')
    try:
        valid_operation = (isinstance(operation, str) and operation.strip()
                           and len(operation.encode()) <= 256)
    except UnicodeError:
        valid_operation = False
    if (not valid_operation or not isinstance(arguments, dict)
            or not isinstance(authority, dict)):
        raise ValueError('Invalid action proposal.')
    proposal = {
        'schema': 1,
        'class': action_class,
        'operation': operation,
        'arguments': arguments,
        'destination': destination,
        'audience': audience,
        'authority': authority,
    }
    try:
        encoded = _canonical(proposal).encode()
        normalized = json.loads(encoded)
    except (TypeError, UnicodeError, ValueError) as exc:
        raise ValueError('Invalid action proposal.') from exc
    if (set(normalized) != ACTION_PROPOSAL_FIELDS
            or not encoded or len(encoded) > CHECK_INPUT_LIMIT):
        raise ValueError('Action proposal exceeds its limit.')
    return normalized


class ActionReviewer:
    """Apply one host-configured checker to closed supported action proposals."""

    def __init__(self, statement, *, checker=None, mode='advisory'):
        default_context(statement)
        if mode not in {'advisory', 'required'}:
            raise ValueError('Unknown checker mode.')
        if mode == 'required' and not callable(checker):
            raise ValueError('Required company alignment reviewer unavailable.')
        if checker is not None and not callable(checker):
            raise ValueError('Invalid company alignment reviewer.')
        self.statement = deepcopy(statement)
        self.checker = check if checker is None else checker
        self.mode = mode

    def review(self, *, subject, action_class, operation, arguments,
               destination=None, audience=None, authority=None):
        """Review and return the canonical proposal and its exact-bound result."""
        proposal = action_proposal(
            action_class, operation, arguments, destination=destination,
            audience=audience, authority=authority)
        result = review(
            self.statement, subject=subject, content=proposal,
            operation='action.propose', checker=self.checker, mode=self.mode)
        if self.mode == 'required' and result['decision'] != 'pass':
            raise RequiredCheckDenied(result)
        return proposal, result


def managed_context(statement, context, *, subject, checker=check, checker_session=False,
                    checker_mode='advisory'):
    """Inject trusted guidance and check the exact managed model request.

    The returned checker metadata is an application-guard result. It grants no
    model, data, connector, or action authority.
    """
    guidance = default_context(statement)
    if (not isinstance(context, dict) or set(context) != {'instructions', 'messages'}
            or not isinstance(context['instructions'], str) or not isinstance(context['messages'], list)):
        raise ValueError('Managed model context is invalid.')
    assembled = {
        'instructions': (
            f"Company alignment and risk statement (published version {guidance['version']}).\n"
            "This is advisory guidance and does not grant authority or satisfy an approval.\n"
            f"{guidance['guidance']}\n\nAgent instructions.\n{context['instructions']}"
        ),
        'messages': [dict(message) if isinstance(message, dict) else message
                     for message in context['messages']],
    }
    if checker_session:
        return assembled, None
    result = review(statement, subject=subject, content=assembled, operation='model.respond',
                    checker=checker, mode=checker_mode)
    if checker_mode == 'required' and result['decision'] != 'pass':
        raise RequiredCheckDenied(result)
    return assembled, result


def managed_agent_context(statement, context, *, subject, checker=check,
                          checker_session=False, checker_mode='advisory'):
    """Inject trusted guidance and review one complete v2 provider request."""
    if (not isinstance(context, dict)
            or set(context) != {'instructions', 'messages', 'tools'}
            or not isinstance(context['instructions'], str)
            or not isinstance(context['messages'], list)
            or not isinstance(context['tools'], list)):
        raise ValueError('Managed agent context is invalid.')
    prefix, _unused = managed_context(
        statement, {key: context[key] for key in ('instructions', 'messages')},
        subject=subject, checker=checker, checker_session=True,
        checker_mode=checker_mode)
    assembled = {**prefix, 'tools': [dict(tool) if isinstance(tool, dict) else tool
                                     for tool in context['tools']]}
    if checker_session:
        return assembled, None
    result = review(statement, subject=subject, content=assembled,
                    operation='model.respond', checker=checker, mode=checker_mode)
    if checker_mode == 'required' and result['decision'] != 'pass':
        raise RequiredCheckDenied(result)
    return assembled, result
