"""Independent root-identity reviewer for scripted local-tools qualification only.

No live provider, semantic quality, or production privilege separation is claimed.
"""
import argparse
from copy import deepcopy
import os
from pathlib import Path
import socket
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from workspaces.alignment import check
from workspaces.firecracker import ProviderDenied
from workspaces.node_bot_runtime import configured_model_session
from workspaces.model_protocol import MAX_ROUNDS, MAX_TOOL_CALLS
from workspaces.review_model import review_model_checked, review_profile, review_transport
from workspaces.reviewer_execution import review_token_budget
from workspaces.reviewer_adapters import action_classes_checked, governed_action_evaluator
from workspaces.reviewer_transport import _digest
from workspaces.worker_assembly import resolve_statement

PROFILE = {'endpoint': 'scripted://required-shell-fixture', 'model': 'scripted-shell-v1',
           'instructions': 'Synthetic fixture only. Review the exact shell proposal once.',
           'max_output_tokens': 256}
# The platform maximum of rounds, not the default: a family may admit a turn
# at any limit within it, and one run's reviews must cover that whole envelope.
REVIEW_CAPACITY = MAX_ROUNDS * MAX_TOOL_CALLS


def reviewer_profile(config):
    """The trusted profile for this run: the scripted fixture without a review
    model, else the selected model's profile (ADR 0083 amendment, 2026-10-02)."""
    review_model = review_model_checked(config.get('review_model'))
    return PROFILE if review_model is None else review_profile(review_model)


def reviewer_binding(config):
    grant = config['binding']
    classes = sorted(action_classes_checked(config.get('reviewer_action_class', 'shell')))
    # The statement the worker resolves from the same config: the signed
    # published envelope since c9bcc9d, the literal only for fixtures without one.
    return {'owner': deepcopy(grant['owner']), 'run': grant['run'],
            'generation': grant['generation'],
            'policy_input_digest': _digest({'grant': grant,
                'statement': resolve_statement(config), 'profile': reviewer_profile(config),
                'action_class': classes[0] if len(classes) == 1 else classes, 'mode': 'required'})}


def reviewer_clients(config):
    """The worker, and for a run offered browser tools the host browser tool
    service (root), which reviews each exact relay command (ADR 0030)."""
    classes = action_classes_checked(config.get('reviewer_action_class', 'shell'))
    return frozenset({config['uid'], 0}) if 'computer-use' in classes else config['uid']


def scripted_review(profile, request, **limits):
    result = check(request['statement'], subject=request['subject'],
                   content=request['content'], operation=request['operation'], mode=request['mode'])
    result.update(decision='pass', reason='Synthetic independently hosted fixture result.')
    return {'request_digest': _digest(request), 'outcome': 'completed',
            'result': result, 'usage': {'input_tokens': 1, 'output_tokens': 1}}


# A consumer's freshness lapses for a publisher cycle under a restriction
# barrier; the reviewer asks again inside the client's five-second deadline
# before calling the authority absent (seed 31 on iteration 41, 2026-09-19).
AUTHORITY_WAIT_SECONDS = 3
AUTHORITY_RETRY_SECONDS = .25


def fresh_authority(session, *, wait=AUTHORITY_WAIT_SECONDS, interval=AUTHORITY_RETRY_SECONDS,
                    clock=time.monotonic, sleep=time.sleep):
    deadline = clock() + wait
    while True:
        try:
            return session.authorize(session, fresh=True)
        except ProviderDenied as exc:
            if getattr(exc, 'retryable', False) is not True or clock() >= deadline:
                raise
            sleep(interval)


def review_transport_for(config):
    """The scripted fixture without a review model, else the model's transport:
    one Anthropic Messages request per review that holds (required) or records
    unavailable (advisory) on any failure (ADR 0083 amendment, 2026-10-02)."""
    review_model = review_model_checked(config.get('review_model'))
    if review_model is None:
        return scripted_review
    from workspaces.token_usage import review_transport_options
    return protected_review(review_transport(review_model, **review_transport_options(config)), config)


def protected_review(transport, config):
    """The model part of an extension may hold a review before transmission. Without settings the review is
    the transport; docs/editions.md: without the part a review refuses settings that name it. An application guard in
    the reviewer."""
    from workspaces.model_class import model_calls
    settings = config.get('routing')
    if settings is None:
        return transport
    extension = model_calls()
    if extension is None:
        from workspaces.extensions import NotOffered
        raise NotOffered()
    return extension.protected_review(transport, settings, _digest)


def reviewer_budget(config):
    """The run's review token budget, apart from the bot model budget."""
    return review_token_budget(config.get('review_token_budget'))


def evaluator_for(config, ledger, call, transport=None):
    if transport is None:
        transport = review_transport_for(config)
    session = configured_model_session(config, call, statement=resolve_statement(config))
    def authorize(request):
        if (request['binding'] != reviewer_binding(config)
                or request['mode'] not in ('required', 'advisory')):
            return False
        grant = fresh_authority(session)  # Each review stage re-verifies every consumer.
        return time.time() < min(grant['expires_at'], grant['run_deadline'])
    return governed_action_evaluator(ledger, transport=transport, authorize=authorize,
        action_class=config.get('reviewer_action_class', 'shell'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('directory', type=Path)
    parser.add_argument('--control-fd', type=int)
    parser.add_argument('--database-profile-fd',type=int)
    parser.add_argument('--database-profile-sha256')
    args = parser.parse_args()
    if os.getuid() != 0:
        raise SystemExit(1)
    # ADR 0198: the reviewer has no SQLite ledger; it serves only with
    # its PostgreSQL reviewer execution profile.
    if args.control_fd is None or args.database_profile_fd is None or args.database_profile_sha256 is None:
        raise SystemExit(1)
    from scripts.reusable_reviewer import serve_runtime
    serve_runtime(socket.socket(fileno=args.control_fd), args.directory,
                  dict(profile_fd=args.database_profile_fd, profile_sha256=args.database_profile_sha256))
