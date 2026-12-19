"""Complete provider-input labels from existing host records, not authorization.

Unknown access deliberately requires disclosure consent. No message text is
copied into these records and no model or guest supplies an access label.
"""
from uuid import UUID, uuid5

from .errors import ProviderDenied
from .model_protocol import MAX_ROUNDS
from .model_input_ledger import checked_model_input_ledger
from .policy_decision import PolicyDecisionStore
from .provenance import accumulate_provenance, compile_source_record


def model_input_sources(ledger, policy_store, grant, *, through_round, policy_revisions):
    with checked_model_input_ledger(ledger) as checked:
        return _model_input_sources(checked, policy_store, grant, through_round=through_round,
                                    policy_revisions=policy_revisions)


def _model_input_sources(ledger, policy_store, grant, *, through_round, policy_revisions):
    from .model_broker import ModelLedger
    if (not isinstance(ledger, ModelLedger) or not isinstance(policy_store, PolicyDecisionStore)
            or type(through_round) is not int or not 1 <= through_round <= MAX_ROUNDS
            or grant['owner']['tenant'] != ledger.tenant):
        raise ProviderDenied('Complete model input evidence unavailable.')
    binding = ledger.binding(grant)
    # Read a consistent bounded prefix. Admission rechecks current channel
    # authority after this read; historical policy expiry is not a new grant.
    with ledger.transaction(), _policy_read_session(policy_store.records, ledger.records):
        # ADR 0316: a resumed turn's earlier rounds ran under its earlier attempts' bindings.
        previous = ledger.accepted_bindings(grant) - {binding}
        rows = ledger.records.input_rounds((grant['owner']['subject'], grant['message'], through_round))
        if [row['round_number'] for row in rows] != list(range(1, through_round + 1)):
            raise ProviderDenied('Complete model input evidence unavailable.')
        sources = []
        for row in rows:
            if row['kind'] == 'context_preload':
                # ADR 0024 amendment 2026-10-07: the host's own reading of the
                # workspace context; no provider saw this round's input.
                if row['binding'] != binding or row['state'] != 'tool_results_required':
                    raise ProviderDenied('Model input binding unavailable.')
                continue
            # A round that an earlier attempt left in flight was settled as unknown; its input still counts.
            states = {'attempted', 'tool_results_required', 'continuation_required', 'completed', 'round_limit'}
            if (row['binding'] not in {binding, *previous}
                    or row['state'] not in (states | {'unknown'} if row['binding'] in previous else states)
                    or row['base_cursor'] is None or row['input_receipts'] is None):
                raise ProviderDenied('Model input binding unavailable.')
            ran = _binding_run(row['binding'])
            policy = policy_store.find_policy_input(row['request'])
            if (policy is None or policy['owner'] != grant['owner']
                    or policy['run'] != ran['run'] or policy['generation'] != ran['generation']
                    or policy['request'] != row['request'] or policy['operation_class'] != 'model'
                    or policy['operation'] != 'model.respond' or policy['policy_effect'] != 'allow'
                    or policy['policy_revisions'] != policy['current_policy_revisions']):
                raise ProviderDenied('Model input policy evidence unavailable or stale.')
            decision = policy_store.inspect(row['request'])
            if decision['decision']['decision'] != 'allow':
                raise ProviderDenied('Model input was not admitted.')
            try:
                source_id = str(uuid5(UUID(row['request']), 'complete-model-input'))
                source = compile_source_record(source=source_id, owner=grant['owner'],
                    source_class='history', access={'kind': 'unknown-access'},
                    operation='model.respond', acquired_at=policy['evaluated_at'],
                    policy_revisions=policy['policy_revisions'], content_digest=row['payload_digest'])
            except (ValueError, TypeError, KeyError) as exc:
                raise ProviderDenied('Invalid model input evidence.') from exc
            sources.append(source)
    # Acquisition revisions describe historical unknown inputs, not present
    # disclosure authority. The union rejects future or incompatible revisions;
    # the caller separately checks current authority and exact write consent.
    accumulated = accumulate_provenance(sources, owner=grant['owner'],
                                        current_policy_revisions=policy_revisions)
    return {'sources': accumulated['sources'], 'complete': True}


def _binding_run(binding):
    """The run and generation of a stored ledger binding."""
    import json
    try:
        value = json.loads(binding)
        return {'run': value['run'], 'generation': value['generation']}
    except (TypeError, ValueError, KeyError):
        raise ProviderDenied('Model input binding unavailable.') from None


def _policy_read_session(records, ledger_records):
    # PostgreSQL policy records read inside the ledger's own transaction.
    # Process-local fixture records have no database snapshot to share.
    read = getattr(records, 'read_with_ledger', None)
    if not callable(read):
        raise ProviderDenied('Complete model input evidence unavailable.')
    return read(ledger_records)
