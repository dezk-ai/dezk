"""Create one fresh current service binding through its operator models.

This command does not fence writers, clear quarantine or select a live store.
"""
import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path

from workspaces.operator_records import digest
from workspaces.model_ledger_launch import root_directory
from workspaces.network_observation_selection import publish_record
from workspaces.alert_selection import actor
from workspaces.browser_execution_database import BrowserDatabaseProfile, read_browser_profile
from workspaces.controller_database import ControllerDatabaseProfile, read_controller_profile
from workspaces.content_database import ContentDatabaseProfile, read_content_profile
from workspaces.connector_call_database import ConnectorCallDatabaseProfile, read_connector_call_profile
from workspaces.alert_database import AlertDatabaseProfile, read_alert_profile
from workspaces.host_model_gate_database import HostGateDatabaseProfile, read_host_gate_profile
from workspaces.model_ledger_database import ModelLedgerDatabaseProfile, read_model_ledger_profile
from workspaces.network_observation_database import ObservationDatabaseProfile, read_observation_profile
from workspaces.reviewer_database import ReviewerDatabaseProfile, read_reviewer_profile
from workspaces.node_process_database import NodeDatabaseProfile, read_node_profile

from workspaces.hostname_state import HostnameStateProfile, read_hostname_state_profile


# A registry entry alone cannot add a bootstrap interface or credential domain.
PROFILES = {
    'controller-admission': (ControllerDatabaseProfile, read_controller_profile, True),
    'hostname-state': (HostnameStateProfile,read_hostname_state_profile,True),
    'browser-execution': (BrowserDatabaseProfile, read_browser_profile, True),
    'node-process': (NodeDatabaseProfile, read_node_profile, True),
    'content-service': (ContentDatabaseProfile, read_content_profile, True),
    'connector-call-log': (ConnectorCallDatabaseProfile, read_connector_call_profile, True),
    'model-ledger': (ModelLedgerDatabaseProfile, read_model_ledger_profile, True),
    'reviewer-execution': (ReviewerDatabaseProfile, read_reviewer_profile, False),
    'host-model-gate': (HostGateDatabaseProfile, read_host_gate_profile, True),
    'alert-notifier': (AlertDatabaseProfile, read_alert_profile, True),
    'network-observation': (ObservationDatabaseProfile, read_observation_profile, False),
}
# Extension database members register profile classes through dezk.schema_profiles.
from workspaces.plugins import plugins as _plugins  # noqa: E402
for _members in _plugins('schema_profiles'):
    PROFILES.update(_members)
INPUT_OPTIONS = {option: (refusal, _profile) for _profile, *_ in PROFILES.values()
                 if (_entry := getattr(_profile, 'bootstrap_input', None)) is not None
                 for option, refusal in (_entry,)}
BootstrapProfile = object  # one of the profile classes of PROFILES


def read_profile(path, service_uid):
    from django.conf import settings
    if os.geteuid() != 0 or type(service_uid) is not int or not 0 <= service_uid < 2**32 - 1:
        raise ValueError
    path = Path(path)
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError
    _, reader, scoped_uid = PROFILES[settings.SCHEMA_SPEC.service]
    if not scoped_uid and service_uid != 0:
        raise ValueError
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        return reader(descriptor, expected_uid=service_uid) if scoped_uid else reader(descriptor)
    finally:
        os.close(descriptor)


def create_gate(model, profile, *, busy):
    """The one row of a host-model-gate store, from its protected profile.

    A fresh bootstrap writes busy 2: no attempt is recorded in the new store, and the first
    holder of the exclusive gate lock clears it. The release driver's model account rebind (ADR 0198
    amendment of 2026-11-01) writes the busy value that it retained before the reset.
    """
    if type(busy) is not int or busy not in (0, 1, 2):
        raise ValueError
    return model.objects.create(database_identity=profile.database_identity, store=profile.store,
        schema_version=profile.schema_version, runtime_role=profile.user, epoch=profile.epoch,
        service_uid=profile.service_uid, lock_device=profile.lock_device, lock_inode=profile.lock_inode, busy=busy)


def seed_service(profile: BootstrapProfile, *, operator_identity, attempt, extra_input=None):
    from django.apps import apps
    from django.conf import settings
    from django.core.management.base import CommandError
    from django.db import DatabaseError, connection, transaction
    from django.db.migrations.executor import MigrationExecutor
    from django.db.migrations.recorder import MigrationRecorder
    from .registry import CURRENT

    actor(operator_identity)
    spec = settings.SCHEMA_SPEC
    if (os.geteuid() != 0 or spec != CURRENT[spec.service]
            or type(profile) is not PROFILES.get(spec.service, (None,))[0]
            or type(profile.schema_version) is not int or profile.schema_version != spec.version):
        raise CommandError('Fresh bootstrap requires a matched current protected profile.')
    from .instances import validate_profile_instance
    try:
        validate_profile_instance(spec, settings.SCHEMA_INSTANCE, profile)
    except ValueError as error:
        raise CommandError('Fresh bootstrap profile conflicts with its fixed instance.') from error
    extra_fields = getattr(profile, 'bootstrap_input_fields', None)
    if extra_input is not None:
        if extra_fields is None:
            raise CommandError(next((refusal for refusal, _ in INPUT_OPTIONS.values()), 'No extra input is accepted.'))
        extra_values = extra_fields(extra_input)
    else:
        extra_values = {}
    target = connection.settings_dict
    if ((profile.database, profile.host, str(profile.port), profile.sslrootcert) !=
            (target['NAME'], target['HOST'], str(target['PORT']), target['OPTIONS'].get('sslrootcert'))
            or profile.user in (settings.SCHEMA_MIGRATION_LOGIN, settings.SCHEMA_OWNER)
            or profile.password == target['PASSWORD']):
        raise CommandError('Fresh bootstrap target or runtime credentials conflict.')
    attempt = root_directory(attempt)
    if any(attempt.iterdir()):
        raise CommandError('Fresh bootstrap requires a new private attempt; inspect the earlier outcome.')
    public = asdict(profile)
    public.pop('password')
    request = dict(schema=1, operation='bootstrap', service=spec.service,
                   operator=operator_identity, binding=public)
    if settings.SCHEMA_INSTANCE is not None:
        request.update(instance=settings.SCHEMA_INSTANCE, namespace=settings.SCHEMA_NAMESPACE)
    unknown = dict(schema=1, state='unknown', request_sha256=digest(request))
    models = sorted(apps.get_app_config(spec.label).get_models(), key=lambda model: model._meta.db_table)
    if connection.in_atomic_block or not connection.get_autocommit():
        raise CommandError('Fresh bootstrap requires an independent operator transaction.')
    def require_current_migrations():
        executor = MigrationExecutor(connection)
        if executor.migration_plan(executor.loader.graph.leaf_nodes(spec.label)):
            raise CommandError('Fresh bootstrap requires all current migrations.')

    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout='1s'")
            cursor.execute("SET LOCAL statement_timeout='5s'")
            cursor.execute("SET LOCAL transaction_timeout='30s'")
            cursor.execute("SET LOCAL synchronous_commit='on'")
        require_current_migrations()
        try:
            with connection.cursor() as cursor:
                qualified = lambda name: connection.ops.quote_name(settings.SCHEMA_NAMESPACE) + '.' + connection.ops.quote_name(name)
                names = ','.join(qualified(model._meta.db_table) for model in models)
                cursor.execute('LOCK TABLE ' + names + ' IN ACCESS EXCLUSIVE MODE')
                cursor.execute('LOCK TABLE ' + qualified(MigrationRecorder.Migration._meta.db_table) + ' IN SHARE MODE')
        except DatabaseError:
            raise CommandError('Fresh bootstrap cannot lock the current schema; retry after schema maintenance completes.') from None
        # Reload applied migration state after both the app tables and recorder lock.
        require_current_migrations()
        if any(model.objects.exists() for model in models):
            raise CommandError('Fresh bootstrap requires an empty application store; inspect any earlier outcome.')
        publish_record(attempt / 'request.json', request)
        publish_record(attempt / 'reserved-outcome.json', unknown)
        binding = dict(database_identity=profile.database_identity, store=profile.store,
                       schema_version=profile.schema_version, runtime_role=profile.user)
        if spec.service == 'host-model-gate':
            create_gate(apps.get_model(spec.label, 'Gate'), profile, busy=2)
        else:
            if spec.service == 'network-observation':
                binding['capacity'] = profile.capacity
            else:
                binding['epoch'] = profile.epoch
            if (extra := getattr(profile, 'bootstrap_binding', None)) is not None:
                binding.update(extra(spec.service))
            if extra_values:
                binding.update(extra_values)
            if spec.service == 'node-process':
                from workspaces.service_rpc import canonical
                binding.update(node=profile.node,launch_binding=canonical(asdict(profile.launch_binding)))
            if spec.service == 'reviewer-execution':
                binding['service_store'] = binding.pop('store')
            if spec.service == 'controller-admission':
                binding['policy_capacity'] = profile.policy_capacity
            configuration = apps.get_model(spec.label, 'Configuration').objects.create(**binding)
            if (seed := getattr(profile, 'seed_configuration', None)) is not None:
                seed(spec.service, configuration, lambda name: apps.get_model(spec.label, name))
            if spec.service == 'controller-admission':
                apps.get_model(spec.label, 'FleetAdmission').objects.create(store=configuration, identity=profile.fleet_identity)
            if spec.service == 'node-process':
                for group in profile.groups:
                    apps.get_model(spec.label,'ServiceGroups').objects.create(store_id=profile.store,**asdict(group))
                company=asdict(profile.launch_binding)
                apps.get_model(spec.label,'Authorities').objects.create(tenant=company['tenant'],store_id=profile.store,
                    binding=canonical(company),required_revision=0,candidate=None)
            # An extension profile may seed additional initial rows after configuration creation.
            if (seed := getattr(profile, 'seed_store', None)) is not None:
                seed()
    publish_record(attempt / 'outcome.json', unknown | {'state': 'complete'})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-profile', type=Path, required=True)
    parser.add_argument('--service-uid', type=int, required=True)
    parser.add_argument('--operator', required=True)
    for option in INPUT_OPTIONS:
        parser.add_argument(option, type=Path)
    parser.add_argument('--attempt', type=Path, required=True)
    args = parser.parse_args(argv)
    import django
    from django.core.management.base import CommandError
    try:
        django.setup()
        profile = read_profile(args.runtime_profile, args.service_uid)
        extra_input = None
        for option, (_, owner) in INPUT_OPTIONS.items():
            if (path := getattr(args, option[2:].replace('-', '_'))) is not None:
                extra_input = owner.read_bootstrap_input(path)
                break
        seed_service(profile, operator_identity=args.operator, attempt=args.attempt, extra_input=extra_input)
    except CommandError as error:
        parser.exit(1, str(error) + '\n')
    except Exception:
        # The attempt directory is private to the operator; it keeps the exact failure that the message refers to.
        import traceback
        try:
            descriptor = os.open(args.attempt / 'error.txt', os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, 'w') as record:
                record.write(traceback.format_exc())
        except OSError:
            pass
        parser.exit(1, 'Fresh service bootstrap completion not confirmed; inspect the private target and any attempt records before retrying.\n')
    from django.conf import settings
    print(json.dumps(dict(operator=args.operator, service=settings.SCHEMA_SPEC.service,
        database_identity=profile.database_identity, store=profile.store,
        schema_version=profile.schema_version), sort_keys=True))


if __name__ == '__main__':
    main()
