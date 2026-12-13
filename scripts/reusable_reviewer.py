"""Serial, workspace-bound lifecycle for the existing synthetic reviewer.

Only the launcher owns the inherited control channel. Review calls keep their
existing authenticated wire contract and fresh per-operation authority checks.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import select
import socket
import subprocess
import time

from workspaces.errors import ProviderDenied
from workspaces.review_model import review_model_checked
from workspaces.reviewer_execution import ReviewerExecutionLedger
from workspaces.reviewer_transport import (
    ReviewerConnectionHandler, _binding, _receive, _send,
)
from workspaces.worker_assembly import resolve_statement
from scripts.published_reviewer_fixture import (REVIEW_CAPACITY, evaluator_for, reviewer_binding,
                                              reviewer_budget, reviewer_clients, reviewer_profile)
from workspaces.service_rpc import rpc

CONTROL_LIMIT = 1 << 20
DATABASE_REQUIRED = 'Reviewer execution PostgreSQL profile required; the reviewer does not start without it.'
NODE_CONFIG_FIELDS = {'node_dispatch', 'node_policy', 'model_protocol_version'}
CONFIG_FIELDS = {'binding', 'targets', 'company_statement', 'reviewer_action_class', 'uid', 'gid', 'review_model',
                 'review_token_budget'}


def configuration(config):
    value = {key: config[key] for key in ('binding', 'targets', 'uid', 'gid')} | {
        'company_statement': resolve_statement(config),
        'reviewer_action_class': config.get('reviewer_action_class', 'shell'),
        # ADR 0083 amendment (2026-10-02): None keeps the scripted profile and transport.
        'review_model': review_model_checked(config.get('review_model')),
        # The run's review token budget; None is the default (ADR 0083 amendment, 2026-10-02).
        'review_token_budget': config.get('review_token_budget'),
    }

    # docs/editions.md: the projection of each review into the model audit is an extension's; the open edition has
    # no model audit and refuses a configuration that names its target.
    if value['review_model'] is not None and 'model_audit_target' in config:
        from workspaces.token_usage import review_usage_projection
        value['usage_projection'] = review_usage_projection(config, value['review_model'])
    if 'node_dispatch' in config:
        value.update({key: config[key] for key in NODE_CONFIG_FIELDS})
    # docs/editions.md: the model part of an extension may hold a review before it is sent; without the part a
    # configuration that names it refuses.
    if value['review_model'] is not None and config.get('sovereign') is not None:
        from workspaces.model_class import model_calls
        extension = model_calls()
        if extension is None:
            from workspaces.extensions import NotOffered
            raise NotOffered()
        value['routing'] = extension.review_settings(config)
    return value


def serve_runtime(control, directory, database_configuration):
    """One protected inherited control socket; no public registration endpoint.

    ADR 0198: review accounting uses only the PostgreSQL reviewer
    execution profile; without it the reviewer refuses before it serves.
    """
    listener = ledger = handler = identity = binding = None
    factory=None
    path = directory / 'reviewer.sock'
    try:
        if database_configuration is None:
            raise ProviderDenied(DATABASE_REQUIRED)
        from workspaces.runtime_postgresql_profile import protect_service_profile
        from workspaces.reviewer_database import ReviewerConnectionFactory
        factory=ReviewerConnectionFactory(protect_service_profile(database_configuration))
        with control:
            while True:
                readable, _, _ = select.select([control] + ([listener] if listener else []), [], [])
                if control in readable:
                    if not control.recv(1, socket.MSG_PEEK):
                        return
                    command = _receive(control, CONTROL_LIMIT, time.monotonic() + 30)
                    if type(command) is not dict:
                        raise ProviderDenied('Invalid reviewer lifecycle command.')
                    if set(command) == {'operation', 'config'} and command['operation'] == 'begin':
                        config = command['config']
                        if handler is not None or type(config) is not dict or set(config) - {'usage_projection', 'routing'} not in (CONFIG_FIELDS, CONFIG_FIELDS | NODE_CONFIG_FIELDS):
                            raise ProviderDenied('Reviewer activation conflicts.')
                        candidate = _binding(reviewer_binding(config))
                        if any(type(config[key]) is not int or config[key] < 0 for key in ('uid', 'gid')):
                            raise ProviderDenied('Invalid reviewer caller identity.')
                        current = (candidate['owner'], config['uid'], config['gid'])
                        if identity is not None and identity != current:
                            raise ProviderDenied('Reviewer workspace identity conflicts.')
                        private = directory / 'private' / candidate['run']
                        private.mkdir(mode=0o700)  # Never reopen/reset another attempt's ledger.
                        from workspaces.token_usage import review_observation_enabled,review_usage_sink
                        profile = reviewer_profile(config)
                        from scripts.published_reviewer_fixture import review_transport_for
                        selected_transport=review_transport_for(config)
                        sink=review_usage_sink(config,candidate,profile)
                        records=factory.open_backend(binding=candidate,model_profile=profile,
                            budget=reviewer_budget(config),capacity=REVIEW_CAPACITY,
                            performance_enabled=review_observation_enabled(config))
                        try:
                            from scripts.reviewer_execution_provenance import execution_config,execution_provenance
                            records.check_execution_provenance(
                                lambda *, _config=config, _selected_transport=selected_transport:
                                execution_provenance(execution_config(_config), transport=_selected_transport))
                            ledger=ReviewerExecutionLedger.from_records(records,binding=candidate,profile=profile,usage_sink=sink)
                        except BaseException:
                            try:records.close()
                            except Exception:pass
                            raise
                        evaluator = evaluator_for(config, ledger, lambda target, request:
                            rpc(target['socket'], request, expected_uid=target['uid']),transport=selected_transport)
                        handler = ReviewerConnectionHandler(client_uid=reviewer_clients(config), binding=candidate,
                            statement=config['company_statement'], evaluator=evaluator)
                        if listener is None:
                            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                            listener.bind(str(path))
                            os.chown(path, os.geteuid(), config['gid'])
                            os.chmod(path, 0o660)
                            listener.listen(4)
                        identity, binding = current, candidate
                    elif set(command) == {'operation', 'run'} and command['operation'] == 'end':
                        if handler is None or command['run'] != binding['run']:
                            raise ProviderDenied('Reviewer retirement conflicts.')
                        handler = binding = evaluator = config = candidate = None
                        ledger.close()
                        ledger = None
                    else:
                        raise ProviderDenied('Invalid reviewer lifecycle command.')
                    _send(control, {'ready': True}, 1024, time.monotonic() + 30)
                elif listener in readable:
                    connection, _ = listener.accept()
                    with connection:
                        if handler is not None:
                            try:
                                handler.handle(connection)
                            except Exception:
                                # Same safe EOF response as the one-turn fixture.
                                pass
    finally:
        if ledger is not None:
            ledger.close()
        if listener is not None:
            listener.close()
        if factory is not None:
            factory.close()
        path.unlink(missing_ok=True)


class ReusableReviewer:
    def __init__(self, *, directory, python, runtime, database_launcher):
        if os.getuid() != 0:
            raise ProviderDenied('Independent fixture reviewer requires its host identity.')
        if database_launcher is None:
            raise ProviderDenied(DATABASE_REQUIRED)
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o711)
        (self.directory / 'private').mkdir(mode=0o700)
        self.control, child_control = socket.socketpair()
        self.child = None
        self.active = False
        self.retired_binding = None
        self.database_launcher=database_launcher
        try:
            with open(self.directory / 'private/stderr.log', 'xb',
                      opener=lambda p, flags: os.open(p, flags, 0o600)) as errors, \
                    database_launcher.process() as database:
                command=[python,'scripts/published_reviewer_fixture.py',str(self.directory),'--control-fd',str(child_control.fileno()),
                         '--database-profile-fd',str(database['profile_fd']),'--database-profile-sha256',database['profile_sha256']]
                inherited=(child_control.fileno(),database['profile_fd'])
                self.child = subprocess.Popen(command,
                    pass_fds=inherited, cwd=runtime,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors)
        except BaseException:
            self.control.close()
            raise
        finally:
            child_control.close()

    def command(self, command):
        try:
            if self.child.poll() is not None:
                raise ProviderDenied('Independent reviewer stopped.')
            deadline = time.monotonic() + 30
            _send(self.control, command, CONTROL_LIMIT, deadline)
            reply = _receive(self.control, 1024, deadline)
            if type(reply) is not dict or set(reply) != {'ready'} or reply['ready'] is not True:
                raise ProviderDenied('Reviewer lifecycle acknowledgement invalid.')
        except Exception:
            self.close()
            raise ProviderDenied('Independent reviewer lifecycle unavailable.') from None

    @contextmanager
    def turn(self, config):
        if self.active:
            raise ProviderDenied('Independent reviewer already active.')
        selected=configuration(config)
        self.database_launcher.allocate(selected,directory=self.directory)
        self.command({'operation': 'begin', 'config': selected})
        self.active = True
        try:
            yield {'socket': str(self.directory / 'reviewer.sock'), 'uid': 0,
                   'binding': reviewer_binding(config)}
        finally:
            try:
                self.command({'operation': 'end', 'run': config['binding']['run']})
                self.retired_binding = (_binding(reviewer_binding(config)), config['uid'], config['gid'])
            finally:
                self.active = False

    @contextmanager
    def replay(self, config):
        binding = _binding(reviewer_binding(config))
        identity = tuple(config.get(key) for key in ('uid', 'gid'))
        if (self.active or self.child is None or self.child.poll() is not None
                or any(type(value) is not int or not 0 <= value < 2**32-1 for value in identity)
                or self.retired_binding != (binding, *identity)):
            raise ProviderDenied('Retired reviewer replay binding unavailable.')
        # No begin command, active handler or new ledger. Any attempted review
        # reaches an inactive endpoint and fails closed.
        self.active = True
        try:
            yield {'socket': str(self.directory/'reviewer.sock'), 'uid': 0, 'binding': binding}
        finally:
            self.active = False

    def close(self):
        self.control.close()
        if self.child is not None:
            try:
                self.child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait(timeout=5)
