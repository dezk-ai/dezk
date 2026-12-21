"""Current generated service schemas behind the existing closed record APIs.

These classes require explicit matched selection.
They do not provision a namespace, select credentials or change a live store.
"""
import logging

from .errors import ProviderDenied
from .model_worker_store_postgresql import PostgreSQLPolicyRecords, PostgreSQLObservationRecords
from .model_ledger_postgresql import PostgreSQLModelLedgerRecords, REFUSAL as MODEL_LEDGER_REFUSAL
from .reviewer_store_postgresql import PostgreSQLReviewerRecords, REFUSAL as REVIEWER_REFUSAL
from .host_model_gate_postgresql import (
    PostgreSQLHostGateRecords,
    REFUSAL as HOST_GATE_REFUSAL,
    _UNIFIED_HOST_GATE_SPEC,
)
from .alert_postgresql import PostgreSQLAlertStore, REFUSAL as ALERT_REFUSAL
from .network_observation import (
    PostgreSQLNetworkObservationStore,
    REFUSAL as OBSERVATION_REFUSAL,
    _UNIFIED_NETWORK_OBSERVATION_SPEC,
)
from .runtime_postgresql_schema import (
    generated_service_policy,
    verify_service_schema_once,
    verify_unified_service_schema_once,
)

REFUSALS = {'model_ledger': MODEL_LEDGER_REFUSAL,
            'reviewer_execution': REVIEWER_REFUSAL,
            'host_model_gate': HOST_GATE_REFUSAL,
            'alert_notifier': ALERT_REFUSAL,
            'network_observation': OBSERVATION_REFUSAL}


def policy(schema):
    return generated_service_policy(schema, refusal=REFUSALS[schema])


def _part_refused(service, error):
    """One journal line when a commercial tree misses or refuses the part of earlier schema versions, so that the
    cause is visible behind the generic refusal of the reader or store. The caller still refuses (fail closed)."""
    logging.getLogger(__name__).warning('Earlier schema version part refused: service=%s error=%s',
                                        service, type(error).__name__)


def former_backend(service, version, refusal):
    """The store class of an earlier schema ``version`` of ``service`` (``alert-notifier``, ``host-model-gate``,
    ``network-observation`` or ``reviewer-execution``), for a profile that a version 2 class does not read. The open
    edition reads only version 2, so an open tree refuses with ``refusal``; a commercial tree
    takes the class from its named part with ``DEZK_EDITION=commercial``, whatever the environment says, and refuses
    when the part or the version is missing, or when its class names another version. The tree decides, not the
    environment. An application guard."""
    from collections.abc import Mapping
    from .edition import COMMERCIAL, EditionRefused, open_tree
    from .extensions import provided
    if open_tree():
        raise ProviderDenied(refusal)
    try:
        stores = provided('former_service_stores', {'DEZK_EDITION': COMMERCIAL})
    except EditionRefused as error:
        _part_refused(service, error)
        raise ProviderDenied(refusal) from None
    backend = stores.get((service, version)) if isinstance(stores, Mapping) else None
    # A class of another version would check another schema; it is refused like a missing one.
    if not isinstance(backend, type) or getattr(backend, 'schema_version', None) != version:
        raise ProviderDenied(refusal)
    return backend


def former_profile_policies(service):
    """The profile policies of the earlier schema versions of ``service`` that a commercial tree reads, each the
    ``profile_policy`` of a store class of the part that :func:`former_backend` reads. The open edition reads only
    version 2 profiles, so an open tree gives none. A commercial tree that misses the part, or
    whose part is malformed, gives none too: its readers then refuse an earlier profile as the open tree does, and a
    version 2 profile reads as before. The tree decides, not the environment. An application guard."""
    from collections.abc import Mapping
    from .edition import COMMERCIAL, EditionRefused, open_tree
    from .extensions import provided
    if open_tree():
        return ()
    try:
        stores = provided('former_service_stores', {'DEZK_EDITION': COMMERCIAL})
    except EditionRefused as error:
        _part_refused(service, error)
        return ()
    if not isinstance(stores, Mapping):
        return ()
    return tuple(policy for key, backend in stores.items()
                 if type(key) is tuple and len(key) == 2 and key[0] == service and isinstance(backend, type)
                 and getattr(backend, 'schema_version', None) == key[1]
                 and (policy := getattr(backend, 'profile_policy', None)) is not None)


class CurrentModelLedgerRecords(PostgreSQLModelLedgerRecords):
    def _verify(self, db, readonly):
        super()._verify(db, readonly)
        from .namespace_retirement import check_model_open
        check_model_open(self, db, write=not readonly)

    def lifecycle(self, *, owner, run):
        from .namespace_retirement import NamespaceLifecycle
        return NamespaceLifecycle(self, owner=owner, run=run)

    schema_version = 2
    schema_policy = policy('model_ledger')


class CurrentReviewerRecords(PostgreSQLReviewerRecords):
    from contextlib import contextmanager as _contextmanager

    @_contextmanager
    def transaction(self, *, readonly=False):
        with super().transaction(readonly=readonly):
            if not readonly and not getattr(self, '_namespace_maintenance', False):
                row = self._db.execute('SELECT closed_at FROM account WHERE store=%s', (self.store,)).fetchone()
                if row is None or row[0] is not None:
                    raise ProviderDenied(self.schema_policy.refusal)
            yield

    def lifecycle(self, *, binding):
        from .namespace_retirement import NamespaceLifecycle
        return NamespaceLifecycle(self, owner=binding['owner'], run=binding['run'], reviewer_binding=binding)

    @staticmethod
    def allocation_request(request, execution_config):
        """The allocation request names its schema and the execution configuration that the call gives."""
        return dict(request, schema=2, execution_config=execution_config())

    def check_execution_provenance(self, provenance):
        """The account records the execution provenance that the call ``provenance`` gives."""
        from .namespace_retirement import encoded
        from .reviewer_execution_provenance import checked_execution_provenance,REFUSAL
        wanted=encoded(provenance())
        checked_execution_provenance(wanted,self.identity)
        with self.transaction(readonly=True):
            row=self._db.execute('SELECT execution_provenance FROM account WHERE store=%s',(self.store,)).fetchone()
            if row is None or row[0]!=wanted:
                raise ProviderDenied(REFUSAL)

    schema_version = 2
    schema_policy = policy('reviewer_execution')


class CurrentHostGateRecords(PostgreSQLHostGateRecords):
    schema_version = 2
    schema_policy = policy('host_model_gate')


class UnifiedHostGateRecords(CurrentHostGateRecords):
    """Unified ``node.host_model_gate`` adapter scoped by store RLS."""

    _schema = 'node'
    _table = 'node.host_model_gate'

    def _verify_schema(self, db):
        verify_unified_service_schema_once(
            db, self.role, _UNIFIED_HOST_GATE_SPEC, (self.identity, self.store, self.epoch),
        )


class CurrentAlertStore(PostgreSQLAlertStore):
    schema_version = 2
    schema_policy = policy('alert_notifier')

    def _verify(self, db, readonly):
        verify_service_schema_once(db, self.role, self.schema_policy, (self.identity, self.store, self.epoch))
        rows = db.execute('SELECT store,database_identity,schema_version,epoch,runtime_role,next_position, '
                          '(SELECT COALESCE(max(position),0) FROM events) '
                          'FROM configuration' + ('' if readonly else ' FOR UPDATE')).fetchall()
        if (len(rows) != 1 or rows[0][:5] != (self.store, self.identity, self.schema_version, self.epoch, self.role)
                or type(rows[0][5]) is not int or not 0 <= rows[0][5] < 2**63 or rows[0][6] > rows[0][5]):
            raise ProviderDenied(self.schema_policy.refusal)


class CurrentNetworkObservationStore(PostgreSQLNetworkObservationStore):
    schema_version = 2
    schema_policy = policy('network_observation')

    def _verify(self, db):
        verify_service_schema_once(db, self.role, self.schema_policy, (self.identity, self.store))
        rows = db.execute('SELECT database_identity,schema_version,capacity,runtime_role '
                          'FROM network_observation.configuration WHERE store=%s', (self.store,)).fetchall()
        if rows != [(self.identity, self.schema_version, self.capacity, self.role)]:
            raise ProviderDenied(self.schema_policy.refusal)


class UnifiedNetworkObservationStore(CurrentNetworkObservationStore):
    """Unified ``node.network_observation_*`` adapter scoped by store RLS."""

    _schema = 'node'
    _observations_table = 'node.network_observation_observations'
    _tenant_locks_table = 'node.network_observation_tenant_locks'

    def _verify(self, db):
        verify_unified_service_schema_once(
            db, self.role, _UNIFIED_NETWORK_OBSERVATION_SPEC, (self.identity, self.store),
        )
        rows = db.execute(
            'SELECT database_identity,schema_version,capacity,runtime_role '
            'FROM node.network_observation_configuration WHERE store=%s',
            (self.store,),
        ).fetchall()
        if rows != [(self.identity, self.schema_version, self.capacity, self.role)]:
            raise ProviderDenied(self.schema_policy.refusal)


class CurrentPolicyRecords(PostgreSQLPolicyRecords):
    def _verify(self, db, readonly):
        super()._verify(db, readonly)
        from .namespace_retirement import check_model_open
        check_model_open(self, db, write=not readonly)

    schema_version = 2
    schema_policy = CurrentModelLedgerRecords.schema_policy


class CurrentWorkerObservationRecords(PostgreSQLObservationRecords):
    def _verify(self, db, readonly):
        super()._verify(db, readonly)
        from .namespace_retirement import check_model_open
        check_model_open(self, db, write=not readonly)

    schema_version = 2
    schema_policy = CurrentModelLedgerRecords.schema_policy
