"""Closed trusted identity reservation contract for demo and install service launchers."""
from dataclasses import dataclass
from typing import Protocol

from control_plane import dezk_env
from workspaces.firecracker import ProviderDenied

MAX_UID = 2**32 - 1
RESERVATION_TAG = 'chat-control-roles'
CONTROL_PLANE_ENVIRONMENT = frozenset({
    'DEZK_DB_PROFILE', 'DEZK_DB_PROFILE_FD',
    'DEZK_DB_ENGINE', 'DEZK_DB_PATH', 'DEZK_DB_NAME',
    'DEZK_DB_USER', 'DEZK_DB_PASSWORD', 'DEZK_DB_HOST',
    'DEZK_DB_PORT', 'DEZK_DB_CLIENT', 'DEZK_DISPOSABLE_DATABASE',
    'DJANGO_SECRET_KEY', 'DJANGO_SETTINGS_MODULE',
})
# A provider child also loses the former names of these settings before it drops to the connector UID.
CONTROL_PLANE_ENVIRONMENT |= frozenset(dezk_env.legacy_name(name) for name in CONTROL_PLANE_ENVIRONMENT
                                       if name.startswith('DEZK_'))


def _uid(value):
    if type(value) is not int or not 0 < value < MAX_UID:
        raise ProviderDenied('Distinct trusted service identities required.')
    return value


@dataclass(frozen=True)
class ServiceIdentities:
    web: int
    publisher: int
    registry: int
    connector: int

    def __post_init__(self):
        values = tuple(_uid(value) for value in (self.web, self.publisher, self.registry, self.connector))
        if len(set(values)) != 4:
            raise ProviderDenied('Distinct trusted service identities required.')

    def check_exclusions(self, excluded):
        if set((self.web, self.publisher, self.registry, self.connector)) & set(excluded):
            raise ProviderDenied('A service identity conflicts with another trust domain.')


class IdentityReservations(Protocol):
    def reserve(self, values: range, count: int, *, tag: str) -> list[int]:
        """Reserve stable identities through the existing shared host store."""
        ...


def reserve_service_identities(source: IdentityReservations, publisher_uid, *, excluded):
    _uid(publisher_uid)
    excluded = tuple(excluded)
    if publisher_uid in excluded:
        raise ProviderDenied('Publisher identity conflicts with another trust domain.')
    values = source.reserve(range(510000, 520000), 3, tag=RESERVATION_TAG)
    if type(values) not in (list, tuple) or len(values) != 3:
        raise ProviderDenied('Complete service identity reservation required.')
    result = ServiceIdentities(values[0], publisher_uid, values[1], values[2])
    result.check_exclusions(excluded)
    return result


def reserve_audit_sink_identity(source: IdentityReservations, *, excluded):
    """Reserve the uid of the audit sink's peer process through the host allocator."""
    values = source.reserve(range(510000, 520000), 1, tag='security-audit')
    if type(values) not in (list, tuple) or len(values) != 1:
        raise ProviderDenied('Complete audit identity reservation required.')
    uid = _uid(values[0])
    if uid in excluded:
        raise ProviderDenied('Audit identity conflicts with another trust domain.')
    return uid


def registry_groups(config, uid, primary_gid):
    """The registry alone can reach its presence-only gateway ingress."""
    if 'database_group' in config:
        raise ProviderDenied('No SQLite control-plane database group remains.')
    return tuple(dict.fromkeys((_uid(primary_gid), _uid(uid))))


def drop_to_registry(config, uid, primary_gid):
    """The registry-uid entry points drop to this identity once, before Django starts."""
    import os
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.setgroups(list(registry_groups(config, uid, primary_gid)))
    os.setgid(primary_gid)
    os.setuid(uid)
    os.umask(0o077)


def web_process_identity(identities, *, custody_gid):
    """The web child receives its own primary group and the existing RPC group."""
    if type(identities) is not ServiceIdentities:
        raise ProviderDenied('Closed trusted web identity required.')
    _uid(custody_gid)
    identities.check_exclusions((custody_gid,))
    return dict(user=identities.web, group=identities.web, extra_groups=(custody_gid,))


def strip_control_plane_environment(environment):
    """Called inside a provider child before it drops to the connector UID."""
    for key in CONTROL_PLANE_ENVIRONMENT:
        environment.pop(key, None)


def reserve_chat_identities(experiment, *, alerts):
    """Reserve the same normal service roles for start or inactive preparation.

    A reservation is only a host UID allocation. It grants no source exclusion,
    database selection or permission to start a service.
    """
    if type(alerts) is not bool:
        raise ProviderDenied('An explicit alert-service selection is required.')
    publisher_uid, *consumer_uids = experiment.reserve(range(510000, 520000), 5, tag='chat')
    roles = reserve_service_identities(experiment, publisher_uid, excluded=(
        0, experiment.kms_uid, experiment.custody_uid, experiment.audit_uid, *consumer_uids))
    alerts_uid = (experiment.reserve(range(510000, 520000), 1, tag='alerts')[0]
                  if alerts else None)
    security_uid = reserve_audit_sink_identity(experiment, excluded=(
        0, experiment.kms_uid, experiment.custody_uid, experiment.audit_uid, publisher_uid, *consumer_uids,
        roles.web, roles.registry, roles.connector, alerts_uid))
    experiment.publisher_uid, experiment.consumer_uids = publisher_uid, tuple(consumer_uids)
    experiment.service_identities, experiment.alerts_uid = roles, alerts_uid
    # ADR 0068 amendment 2026-11-02: with the domain table, the record sink runs under the
    # account of its domain. The reservation stays, so the reserved uids do not change; no process
    # uses that uid.
    from workspaces.service_domain import selected_domains
    experiment.audit_sink_uid = security_uid if selected_domains(experiment) is None else experiment.audit_uid
    # With the domain table, the registry domain process serves the alert notifier under the
    # registry account; the alerts reservation stays for the same reason.
    if alerts_uid is not None and selected_domains(experiment) is not None:
        experiment.alerts_uid = roles.registry
