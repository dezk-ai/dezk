#!/usr/bin/env python3
"""One synthetic local model turn on a host-supplied guest channel.

The host starts this process under the existing model-gate identity.
It owns no conversation key and obtains context only through published grants.
This is a controlled qualification worker, not a public or production service.
"""
import time

WORKER_ENTERED = (time.time(), time.monotonic())

import argparse
import asyncio
from uuid import UUID
import json
import os
from pathlib import Path
import resource
import socket
import sys
import traceback
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from workspaces.edition import OPEN, audit_sink
from workspaces.denials import checked, diagnostic, from_exception, staged
from workspaces.bot_channel import serve_turn_v2, turn_seconds_for
from workspaces.browser_tool_config import published_browser_tools
from workspaces.alignment import check
from workspaces.reviewer_adapters import required_action_reviewer
from workspaces.service_rpc import RPC_MAX_RESPONSE_LIMIT, rpc
from workspaces.firecracker import durable_json, ProviderDenied
from scripts.fixture_helpers import HOST_MODEL_GATE
from workspaces.host_model_gate_launch import protect_host_gate_profile
from workspaces.async_host_gate import SelectedAsyncHostGate, gate_completion, gate_value
from workspaces.model_ledger_launch import (ledger_run,open_model_ledger,protect_worker_profile,
    MODEL_ATTEMPT_LIMIT)
from workspaces.model_delegation import DELEGATION_REFUSAL_REASONS
from workspaces.model_protocol import MAX_FRAME_BYTES
from workspaces.node_bot_runtime import configured_model_session
from workspaces.model_worker_state import worker_lease
from workspaces.model_node_policy import configured_node_policy
from workspaces.worker_assembly import assemble, resolve_statement, worker_mode, delivery_checkpoint_endpoint
from workspaces.chat_phase_timing import PhaseTimeline

STARTUP = PhaseTimeline()
STARTUP.rows.append({"stage": "worker_entered", "at": WORKER_ENTERED[0],
                     "monotonic": WORKER_ENTERED[1]})
STARTUP.mark("imports_ready")


FRESHNESS_WAIT_SECONDS = 60   # A host whose published authority lapsed is asked again for this long.
FRESHNESS_RETRY_SECONDS = 1
HOST_CALL_WAIT_SECONDS = 20   # One socket operation of a host call.


def persist_report(root, run_root, report):
    """Keep the latest operational report and the immutable report for its run."""
    if run_root is not None:
        durable_json(run_root / "report.json", report)
    durable_json(root / "report.json", report)


def broker_diagnostics(broker):
    """Extract the closed diagnostics of a parent or delegated child broker."""
    if broker is None:
        return {}
    data = {
        # Closed routing constants (alias-resolved, unknown-name, ...), never a name.
        'tool_routing_reasons': list(getattr(broker, 'tool_routing_reasons', ()) or ())[:64],
        'argument_refusals': list(getattr(broker, 'argument_refusals', ()) or ())[:32],
        'follow_through_corrections': list(getattr(broker, 'follow_through_corrections', ()) or ())[:8],
        # Every correction counts, though the list keeps the first 8; and the round whose answer stood
        # because the model's correction limit was used up.
        'follow_through_correction_count': int(getattr(broker, 'follow_through_count', 0) or 0),
        # The ending checks (round and verdict), not corrections; a verdict holds no model text.
        'ending_checks': list(getattr(broker, 'ending_checks', ()) or ())[:8],
        # A round retried after a transient provider refusal or timeout, closed fields only.
        'provider_retries': list(getattr(broker, 'provider_retries', ()) or ())[:8],
    }
    # Closed numeric trajectory counts (tool_calls, tool_errors, tool_errors_unrecovered, repeated_tool_calls).
    if getattr(broker, 'trajectory_facts', None):
        data['trajectory_facts'] = dict(broker.trajectory_facts)
    if getattr(broker, 'correction_limit_reached', None):
        data['correction_limit_reached'] = int(broker.correction_limit_reached)
    if getattr(broker, 'correction_limit_final_round', None):
        # The final answer round that the correction limit made.
        data['correction_limit_final_round'] = int(broker.correction_limit_final_round)
    # Rounds whose context hid tool results (cleared or condensed) or dropped old messages; the
    # list keeps the first 8 and the last 8 rounds, and the peak counts cover every round.
    hidden = [dict(value) for _, value in sorted((getattr(broker, 'hidden_context', None) or {}).items())]
    if hidden:
        data['context_hidden'] = hidden[:8] + hidden[8:][-8:]
        data['tool_results_cleared'] = max(item['cleared'] + item['condensed'] for item in hidden)
        data['context_window_dropped'] = max(item['window_dropped'] for item in hidden)
    # The round that the repeated-work guard made final, or absent.
    if getattr(broker, 'repeat_stop', None):
        data['repeat_stop'] = dict(broker.repeat_stop)
    return data


def delegated_diagnostics(broker):
    """Roll up closed per-child diagnostics from ``broker._delegations``, omitting task or provider IDs."""
    delegations = getattr(broker, '_delegations', None)
    if not isinstance(delegations, dict) or not delegations:
        return []
    entries = []
    ordered = sorted(
        (item for item in delegations.items() if isinstance(item[0], tuple) and len(item[0]) == 2),
        key=lambda item: (str(item[0][0]), item[0][1] if type(item[0][1]) is int else 0),
    )
    for index, ((_call_id, task), state) in enumerate(ordered[:32]):
        if not isinstance(state, dict):
            continue
        entry = {
            'delegation': index,
            'task': task if type(task) is int else 0,
            'refused': bool(state.get('refused')),
        }
        reason = state.get('refusal_reason')
        if isinstance(reason, str) and reason in DELEGATION_REFUSAL_REASONS:
            entry['refusal_reason'] = reason
        child = state.get('broker')
        if child is not None:
            entry.update(broker_diagnostics(child))
            entry['round_timings'] = list(getattr(child, 'round_timings', None) or ())
            entry['reply_observations'] = list(getattr(child, 'reply_observations', None) or ())
            if getattr(child, 'last_failure', None) is not None:
                entry['broker_failure'] = child.last_failure
            if getattr(child, 'last_review_failure', None) is not None:
                entry['review_failure'] = child.last_review_failure
            if getattr(child, 'last_diagnostic', None) is not None:
                entry['diagnostic'] = checked(child.last_diagnostic)
        entries.append(entry)
    return entries


def measured_host_call(target, request, *, role, calls, calls_lock):
    """Record bounded operational metadata, never payloads or exception text.

    A denial the service marks retryable is a lapse of its published freshness
    (a stalled publisher), not a judgement on the request: the call waits and
    asks again within a bound, so a slow host pauses a turn instead of ending
    it. Nothing runs until the service answers.
    """
    deadline = time.monotonic() + FRESHNESS_WAIT_SECONDS
    while True:
        try:
            return _measured_host_call_once(target, request, role=role, calls=calls, calls_lock=calls_lock)
        except ProviderDenied as exc:
            if getattr(exc, 'retryable', False) is not True or time.monotonic() >= deadline:
                raise
            time.sleep(FRESHNESS_RETRY_SECONDS)


def _measured_host_call_once(target, request, *, role, calls, calls_lock):
    started, wall_started = time.monotonic(), time.time()
    row = {'role': role if role in {'broker', 'dispatcher', 'content', 'custody'} else 'unknown',
           'action': request.get('action') if request.get('action') in {
               'check', 'context', 'agent.context', 'agent.round', 'agent.append', 'agent.answer', 'append', 'finish'}
           else 'unknown',
           'started_at': wall_started, 'started_monotonic': started}
    # Each socket operation waits this long: a content call may itself wait on
    # the dispatch service and the node reader (a slow renewal held a finish
    # 8.6 s on iteration 54, 2026-09-19, past the default bound); the turn's
    # own deadline bounds the whole.
    options = {'wait': HOST_CALL_WAIT_SECONDS}
    if request.get('action') in ('agent.context', 'agent.round'):
        options['response_limit'] = RPC_MAX_RESPONSE_LIMIT
    try:
        result = rpc(target['socket'], request, expected_uid=target['uid'], **options)
        row['status'] = 'completed'
        return result
    except Exception as exc:
        row['status'] = 'failed'
        phase = getattr(exc, 'rpc_phase', None)
        row['phase'] = phase if phase in {'connect', 'peer', 'send', 'receive', 'decode', 'response'} else 'unknown'
        kind = getattr(exc, 'rpc_error_class', None)
        row['error_class'] = kind if kind in {
            'TimeoutError', 'ConnectionRefusedError', 'ConnectionResetError',
            'BrokenPipeError', 'FileNotFoundError', 'PermissionError', 'OSError',
            'ProviderDenied', 'ValueError', 'KeyError', 'TypeError'} else 'Exception'
        raise
    finally:
        row.update(finished_at=time.time(), finished_monotonic=time.monotonic())
        row['seconds'] = round(row['finished_monotonic'] - started, 3)
        with calls_lock:
            calls.append(row)
            del calls[:-256]


def fixture_required_prompt_review(statement, *, subject, content, operation, mode):
    """Synthetic prompt check only; required shell review uses the independent service."""
    return {
        **check(statement, subject=subject, content=content,
                operation=operation, mode=mode),
        'decision': 'pass',
        'reason': 'Synthetic local-tools prompt review passed.',
    }


def _record_target():
    # docs/editions.md decision 5: the round records of a worker with a target are an extension's part; without it a
    # worker that names a target refuses (NotOffered).
    from workspaces.extensions import require_provided
    return require_provided('round_record_target')


def configured_model_audit(config, root):
    """The target of the worker's round records, or None. An open-edition worker (docs/editions.md) has no target and takes
    ``NullAudit``, which refuses a capped round; the part of an extension checks any other worker's target.
    The tree decides, not the configuration (audit 17 P2H-6): a tree with extensions refuses a configuration
    that names the open edition, so its worker never takes NullAudit."""
    if config.get('edition') == 'open':
        from workspaces.edition import open_only
        open_only('This edition takes no open-edition worker.')
        if 'model_audit_target' in config or config.get('retained_model_audit'):
            raise ProviderDenied('An open-edition worker takes no model audit target.')
        return None
    return _record_target().target(config)


def model_audit_callback(target):
    """The call that sends the worker's round records to ``target``, from the part of an extension."""
    return _record_target().callback(target)


def turn_activity(config, session, node_adapter):
    """The activity of this turn that an extension keeps around its model rounds (docs/editions.md decision 2e), or None. The
    open edition has no such part, so a configuration that names an activity refuses (``NotOffered``)."""
    from workspaces.extensions import NotOffered, provided
    part = provided('node_groups')
    if part is None:
        if 'generation_activity' in config or 'qualification_activity_failure' in config:
            raise NotOffered()
        return None
    return part.worker_activity(config, session, node_adapter)


async def run(config, guest_fd):
    STARTUP.mark("worker_run_entered")
    host_tools = published_browser_tools(config.get('host_browser_tools'), config.get('binding'),
                                         protocol_version=config.get('model_protocol_version'))
    node_adapter = configured_node_policy(config)
    root = Path(config['root'])
    gate = None
    selected_gate = config.get('host_gate') is not None
    audit_target = configured_model_audit(config, root)
    ledger = checkpoint = scripted_transport = policy_store = broker = assembly = None
    run_root = None
    activity = None
    observation_store = None
    calls = []
    broker_timings = []
    calls_lock = threading.Lock()
    stage = 'startup'
    local_tools = config.get('local_tools', False)
    if type(local_tools) is not bool:
        raise ProviderDenied('Invalid local-tools fixture mode.')
    report = {'completed': False, 'published_authority': True,
              'real_model': not local_tools, 'scripted_local_tools': local_tools,
              'production_qualified': False}
    try:
        stage = 'host-gate-startup'
        if selected_gate:
            gate = SelectedAsyncHostGate(HOST_MODEL_GATE, config['host_gate'],
                owner=config['binding']['owner'], run=config['binding']['run'])
            gate_value(await gate.open(), 'open')
        else:
            # The host gate busy flag is only in PostgreSQL.
            raise ProviderDenied('The host model gate needs its PostgreSQL selection.')
        stage = 'audit-startup'
        if audit_target is not None and not Path(audit_target['socket']).is_socket():
            raise ProviderDenied('The record socket of the worker is missing.')
        STARTUP.mark('worker_audit_ready')
        mode = worker_mode(config)
        # Only a loopback Ollama computation uses the shared host gate.
        # Scripted fixtures keep the conservative legacy requirement.
        report['host_gate_required'] = mode.local_tools or delivery_checkpoint_endpoint(mode.endpoint)
        if node_adapter is None:
            # The old supervisor-bound managed policy consumer is retired.
            raise ProviderDenied('Node model policy is required.')
        stage = 'node-policy-startup'
        context = node_adapter(config['binding'], {'model': 'startup'})
        if context['policy_effect'] != 'allow':
            raise ProviderDenied('Node model policy denies startup.')
        policy_adapter = node_adapter
        report.update(managed_policy=False, node_policy=True,
                      node_policy_revision=context['policy_revisions']['node'],
                      node_policy_restriction_high_water=context['restriction_revision'])
        STARTUP.mark('worker_policy_ready')

        def host_call(target, request):
            role = next(role for role, value in config['targets'].items()
                        if value['id'] == target['id'])
            return measured_host_call(target, request, role=role, calls=calls,
                                      calls_lock=calls_lock)

        stage = 'published-session'
        statement = resolve_statement(config)
        session_options = {
            'statement': statement,
            'checker_mode': config.get('company_checker_mode', 'advisory'),
        }
        if mode.local_tools:
            session_options.update(
                checker=fixture_required_prompt_review, checker_mode='required')
        session = configured_model_session(config, host_call, **session_options)
        activity = turn_activity(config, session, node_adapter)
        reviewer = config.get('independent_shell_reviewer')
        guest_tools = config.get('guest_tools', False)
        if type(guest_tools) is not bool or (guest_tools and mode.local_tools):
            raise ProviderDenied('Invalid guest-tools fixture mode.')
        if (mode.local_tools or guest_tools or config.get('host_connector_tools') is not None
                or config.get('host_schedule_tools') or config.get('host_egress_tools')
                or config.get('host_conversation_history_tools') or config.get('host_voice_status_tools') or config.get('host_attached_skill_tools')):
            # Every guest shell call, host connector read, schedule proposal and egress
            # request is a reviewed action; the broker refuses those tables without a
            # required reviewer.
            if not isinstance(reviewer, dict) or set(reviewer) != {'socket', 'uid', 'binding'}:
                raise ProviderDenied('Independent required action reviewer unavailable.')
            from published_reviewer_fixture import reviewer_binding
            if reviewer['uid'] != 0 or reviewer['binding'] != reviewer_binding(config):
                raise ProviderDenied('Independent required action reviewer conflicts.')
            session.action_reviewer = required_action_reviewer(
                statement, action_class=config.get('reviewer_action_class', 'shell'),
                path=reviewer['socket'], service_uid=reviewer['uid'], binding=reviewer['binding'])
            if 'advisory' in (config.get('review_modes') or {}).values():
                # ADR 0083: the same reviewer, asked in advisory mode for advisory classes.
                session.advisory_reviewer = required_action_reviewer(
                    statement, action_class=config.get('reviewer_action_class', 'shell'),
                    path=reviewer['socket'], service_uid=reviewer['uid'], binding=reviewer['binding'],
                    mode='advisory')
        STARTUP.mark('worker_session_ready')
        # The ledger and policy store are per run: the attempt and budget bounds
        # are a turn's, and a restarted worker replays its own turn from them.
        # One file for the whole demo exhausted ten attempts in an afternoon.
        run = config['binding']['run']
        if str(UUID(run)) != run:
            raise ProviderDenied('Invalid run identifier.')
        run_root = root / 'runs' / run
        run_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Sized for the platform round ceiling (ADR 0024 amendment 2026-09-26):
        # the broker still ends each turn at its own bound limit, so a default
        # 8-round turn uses no more of this envelope than before.
        attempts = MODEL_ATTEMPT_LIMIT
        # ADR 0198: the ledger, policy and observation records of a turn
        # are PostgreSQL only. Without the model ledger profile the turn refuses.
        ledger_configuration=config.get('model_ledger')
        try:
            ledger = open_model_ledger(root,config['binding'],ledger_configuration)
        finally:
            if ledger_configuration is not None:
                os.close(ledger_configuration['profile_fd'])
        # ADR 0316: a later attempt's stores are its turn's namespace, which names the turn's first run.
        policy_store,observation_store=ledger.open_worker_state(
            owner=config['binding']['owner'],run=ledger_run(config['binding']),capacity=8*attempts)
        STARTUP.mark('worker_stores_ready')
        scripted_profile = None
        if mode.local_tools:
            from hermes_tool_fixture import ScriptedToolProfile, ScriptedToolTransport
            scripted_profile = ScriptedToolProfile(catalog_bridge=True)
            scripted_transport = ScriptedToolTransport(catalog_bridge=True)

        def checkpoint_factory(transport):
            nonlocal checkpoint
            from model_delivery_checkpoint import DeliveryCheckpoint
            checkpoint = DeliveryCheckpoint(transport, gate, root, config['binding']['run'])
            return checkpoint

        # Composition lives in workspaces.worker_assembly so each lane can extend
        # the worker without editing this launcher; only live objects are built here.
        assembly = assemble(
            config, session=session, ledger=ledger, gate=gate, policy_store=policy_store,
            audit=audit_sink(None, edition=OPEN) if audit_target is None else model_audit_callback(audit_target),
            host_tools=host_tools, scripted_profile=scripted_profile,
            scripted_transport=scripted_transport, checkpoint=checkpoint_factory,
            policy_adapter=policy_adapter, observations=observation_store,
            timing=lambda name: broker_timings.append({
                'stage': name, 'at': time.time(), 'monotonic': time.monotonic()}))
        if activity is not None:
            activity.assembled(assembly.transport)
        STARTUP.mark('worker_assembly_ready')
        broker = assembly.broker
        existing_rounds = (ledger.records.round_count()[0]
                           if local_tools else 0)
        stage = 'guest-channel'
        connection = socket.socket(fileno=guest_fd)
        turn_seconds = turn_seconds_for(config['binding'], time.time())
        if config.get('deferred_turn') is True:
            # ADR 0243: this descriptor is a control socket until the first guest tool.
            from workspaces.bot_channel import guest_attach
            from workspaces.image_tool_catalog import turn_tool_catalog
            broker.deferred_catalog = turn_tool_catalog(
                config['deferred_image'], proxy_tools=broker.guest_mcp_tools())
            attach, reader, writer = (lambda: guest_attach(connection, timeout=turn_seconds)), None, None
        else:
            attach = None
            reader, writer = await asyncio.open_connection(
                sock=connection, limit=MAX_FRAME_BYTES + 1)
        STARTUP.mark('guest_channel_ready')
        stage = 'model-rounds'
        outcome = await serve_turn_v2(reader, writer, broker, session,
                                      turn_seconds=turn_seconds, attach=attach)
        row = ledger.records.latest_turn_outcome((config['binding']['owner']['subject'], config['binding']['message']))
        gate_idle = gate_value(await gate.idle(), 'idle') if selected_gate else gate.idle()
        report.update(outcome=outcome, usage=json.loads(row['usage']) if row and row['usage'] else None,
                      host_gate_idle=gate_idle,
                      completed=outcome in ('completed', 'duplicate'),
                      # ADR 0243: the direct record of which path ran this turn.
                      host_driven=getattr(broker, 'host_driven', False),
                      # ADR 0243: a deferred turn that ends here started no computer.
                      deferred_no_computer=attach is not None and broker.guest_absent)
        if observation_store is not None:
            generation = config['binding']['generation']
            report.update(
                guest_observation_count=len(observation_store.observations(generation)),
                observation_gaps=observation_store.gaps(generation),
            )
        if local_tools:
            stage = 'local-tools-evidence'
            from hermes_tool_fixture import (expected_record_summary,
                expected_rounds as local_tool_rounds)
            expected_rounds = local_tool_rounds()
            expected_call_count = 4
            grant = session.authorize(session)
            records = session.agent_context(grant)['records']
            summary = [{
                'round': item['round'], 'origin': item['origin'],
                'provenance': item['provenance'], 'type': item['record']['type'],
                'name': item['record'].get('name'),
            } for item in records]
            expected = expected_record_summary()
            rounds = [tuple(item) for item in ledger.records.round_outcomes()]
            expected_transport_calls = 0 if existing_rounds else expected_call_count
            # In an edition with an audit service, the launcher checks the audit outcomes there.
            report.update(agent_records=summary, model_rounds=rounds,
                          scripted_transport_calls=len(scripted_transport.calls))
            if (summary != expected or rounds != expected_rounds
                    or len(scripted_transport.calls) != expected_transport_calls):
                raise ProviderDenied('Scripted local-tools evidence conflicts.')
        if not report['completed']:
            report['broker_failure'] = getattr(broker, 'last_failure', None)
            report['review_failure'] = getattr(broker, 'last_review_failure', None)
            raise ProviderDenied('Published model turn did not complete.')
        # A qualification of the activity may end a settled turn with a fault: its stage and its error.
        fault = None if activity is None else activity.fault(mode)
        if fault is not None:
            stage, error = fault
            raise error
        stage = 'completed'
    except Exception as exc:
        report['broker_failure'] = getattr(broker, 'last_failure', None)
        report['review_failure'] = getattr(broker, 'last_review_failure', None)
        report['host_calls'] = calls
        report.update(failure=type(exc).__name__, failure_stage=stage,
                      # A denial's text is a fixed host string naming the rule;
                      # this report is private to the run, and without it a
                      # 'host service refused' code named nothing (news case,
                      # confirmation seed 21, 2026-09-18).
                      failure_detail=str(exc)[:160] if isinstance(exc, ProviderDenied) else None,
                      diagnostic=(checked(broker.last_diagnostic)
                          if getattr(broker, 'last_diagnostic', None) is not None
                          # ADR 0316 amendment of 2026-12-20: a job attempt that failed outside a round after its
                          # run deadline, for example while a tool ran, pauses for its next attempt.
                          else diagnostic('run-deadline')
                          if callable(getattr(broker, 'attempt_deadline_passed', None))
                          and broker.attempt_deadline_passed()
                          else staged(from_exception(exc), stage)), completed=False,
                      # ADR 0316 amendment of 2026-12-28: the turn did not end; it waits for its model provider.
                      provider_wait=getattr(broker, 'provider_wait', None))
        # Code locations and the refusing host service only, never a message
        # or a value: a denial raised outside the broker had no location.
        report['failure_frames'] = [
            {'file': Path(frame.filename).name, 'function': frame.name, 'line': frame.lineno}
            for frame in traceback.extract_tb(exc.__traceback__)[-8:]]
        if getattr(exc, 'rpc_service', None):
            report['failure_rpc'] = {'service': exc.rpc_service, 'action': getattr(exc, 'rpc_action', None)}
        raise
    finally:
        body_error = sys.exception()
        cleanup_cancellation = body_error if isinstance(body_error, asyncio.CancelledError) else None
        try:
            settle = getattr(getattr(assembly, 'transport', None), 'settle', None)
            children = list(getattr(getattr(assembly, 'transport', None), '_child_transports', ()) or ())
            if settle is not None:
                # A round the host stopped consuming still drains to the provider's
                # end here, so the shared gate reflects a finished computation.
                try:
                    readers_stopped = await settle()
                    report['stream_settled'] = (readers_stopped if activity is None
                                                else activity.settled(readers_stopped, assembly.transport))
                except asyncio.CancelledError as exc:
                    cleanup_cancellation = cleanup_cancellation or exc
                    report['stream_settled'] = False
                except Exception:
                    report['stream_settled'] = False
            elif children:
                try:
                    settled_all = True
                    for child in children:
                        child_settle = getattr(child, 'settle', None)
                        if callable(child_settle) and not await child_settle():
                            settled_all = False
                    report['stream_settled'] = settled_all
                except asyncio.CancelledError as exc:
                    cleanup_cancellation = cleanup_cancellation or exc
                    report['stream_settled'] = False
                except Exception:
                    report['stream_settled'] = False
            if checkpoint is not None:
                report['delivery_checkpoint'] = checkpoint.proof
            report['provider_timings'] = getattr(getattr(assembly, 'transport', None), 'timings', [])
            report['startup_timings'] = list(STARTUP.rows)
            gate_timings = getattr(getattr(assembly, 'transport', None), 'gate_timings', None)
            report['gate_timings'] = list(gate_timings.rows) if gate_timings is not None else []
            report['broker_timings'] = broker_timings
            if broker is not None:
                report.update(broker_diagnostics(broker))
                delegations = delegated_diagnostics(broker)
                if delegations:
                    report['delegations'] = delegations
            # Per-round wall-time split: closed keys and seconds only.
            report['round_timings'] = list(getattr(broker, 'round_timings', None) or ())
            report['reply_observations'] = list(getattr(broker, 'reply_observations', None) or ())
            report['host_call_seconds'] = round(sum(item['seconds'] for item in calls), 3)
            report['slow_host_calls'] = [item for item in calls if item['seconds'] >= .1]
            if ledger is not None:
                ledger.close()
            if policy_store is not None:
                policy_store.close()
            if observation_store is not None:
                observation_store.close()
        finally:
            try:
                transport = getattr(assembly, 'transport', None)
                if callable(getattr(type(transport), 'stop_readers', None)):
                    try:
                        await transport.stop_readers()
                    except asyncio.CancelledError as exc:
                        cleanup_cancellation = cleanup_cancellation or exc
                        report['stream_settled'] = False
                else:
                    for child in list(getattr(transport, '_child_transports', ()) or ()):
                        if callable(getattr(type(child), 'stop_readers', None)):
                            try:
                                await child.stop_readers()
                            except asyncio.CancelledError as exc:
                                cleanup_cancellation = cleanup_cancellation or exc
                                report['stream_settled'] = False
            finally:
                try:
                    if gate is not None:
                        if selected_gate:
                            closed = gate_completion(await gate.close(), 'close')
                            if closed.error is not None:
                                raise closed.error
                            cleanup_cancellation = cleanup_cancellation or closed.cancellation
                        else:
                            gate.close()
                finally:
                    if audit_target is None:
                        # A worker with no audit target (NullAudit) has no audit record left to settle.
                        report['audit_stopped'] = True
                    else:
                        # The part of the target reports how it keeps the worker's round records.
                        _record_target().settle(config, report)
        activity_error = None if activity is None else activity.finish(report)
        persist_report(root, run_root, report)
        print(json.dumps(report, sort_keys=True))
        if activity_error is not None:
            raise ProviderDenied('Model activity completion is unconfirmed.') from activity_error
        if cleanup_cancellation is not None and (body_error is None or isinstance(body_error, asyncio.CancelledError)):
            raise cleanup_cancellation


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--guest-fd', type=int, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    protect_worker_profile(config.get('model_ledger'))
    protect_host_gate_profile(config.get('host_gate'))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    os.setgroups(config['groups'])
    os.setgid(config['gid'])
    os.setuid(config['uid'])
    STARTUP.mark('identity_ready')
    # ADR 0300 decision 4: each turn's worker has its own lease; a worker that names none takes the root's.
    with worker_lease(Path(config.get('lease') or Path(config['root']) / 'worker.lock')):
        STARTUP.mark('worker_lease_acquired')
        asyncio.run(run(config, args.guest_fd))
