"""Explicit root operator provisioning, separate from ordinary read-only start.

The operator profile never enters runtime options or a worker environment.
This command does not replace installed admission or grant recovery authority.
"""
import argparse
import os
import stat
from pathlib import Path

import psycopg

from workspaces.firecracker import ProviderDenied


def require_service_ca(path: str) -> None:
    """Check public certificate access after protected-profile validation."""
    refusal = 'PostgreSQL CA certificate must be readable by every service UID.'
    try:
        certificate = Path(path)
        read = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH
        traverse = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        if not stat.S_ISREG(certificate.lstat().st_mode) or certificate.stat().st_mode & read != read:
            raise ProviderDenied(refusal)
        if any(parent.stat().st_mode & traverse != traverse for parent in certificate.parents):
            raise ProviderDenied(refusal)
    except OSError:
        raise ProviderDenied(refusal) from None


def bootstrap_current(options, *, runtime=None):
    if os.geteuid() != 0:
        raise ProviderDenied('Trusted root operator invocation required.')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--operator-profile', required=True, type=Path)
    parser.add_argument('--database', required=True)
    parser.add_argument('--operator', required=True)
    # A persistent world bootstraps through the ordinary start. docs/editions.md: a private qualify-start fixture can also
    # bootstrap, so it can register its fixture model. A launcher mode that a launch service registers
    # (demo_runtime.service_modes) can bootstrap too; the world of the start says whether it may.
    from workspaces.edition import EditionRefused
    from workspaces.extensions import launch_part
    try:
        modes = launch_part('launcher_modes')
    except EditionRefused:
        modes = None
    parser.add_argument('--launch', choices=('start', 'qualify-start', *(() if modes is None else modes())),
                        default='start')
    parser.add_argument('options', nargs=argparse.REMAINDER)
    selected = parser.parse_args(options)
    if not selected.options or selected.options[0] != '--':
        parser.error('Separate normal start options with --.')
    from agent_platform_runtime import source_runtime
    from control_plane.database_profile import PrivateDatabaseProfileSource
    from scripts.current_database_creation import FreshCurrentDatabaseCreation
    runtime = source_runtime() if runtime is None else runtime
    args = runtime.parse_args(selected.options[1:], demo_mode=selected.launch)
    # Audit 18 (N18-SL-3): as a start does (demo_runtime.run), a tree with extensions without the record
    # composer of the launch events, a required launch part or a guard hook refuses here, before the creation makes
    # its first file, role or database. An open tree checks nothing. This is an application guard.
    runtime.launch_records()
    from workspaces.extensions import check_launch_parts
    check_launch_parts()
    # Note: and a class factory part that gives no class refuses here too.
    from scripts.runtime_storage import check_launch_classes
    check_launch_classes(args)
    composition = getattr(args, 'composition', None)
    # The world of the start says whether this launch may bootstrap (demo_runtime.LocalWorld.check_bootstrap).
    world = runtime.launch_world(args)
    world.check_bootstrap(selected.launch)
    # This explicit operator action creates the CP profile during preparation.
    from scripts.runtime_storage import storage_profile_fields
    if any(getattr(args, field, None) is not None for field in storage_profile_fields()):
        raise ProviderDenied('Fresh bootstrap cannot use an existing runtime database profile.')
    args.control_plane_db = 'pilot-postgresql'
    if composition is not None:
        from dataclasses import replace
        args.composition = replace(composition, storage=replace(composition.storage,
            control_plane_db='pilot-postgresql'))
    profile = PrivateDatabaseProfileSource().read(selected.operator_profile)
    require_service_ca(profile.sslrootcert)
    connection = psycopg.connect(dbname='postgres', user=profile.user, password=profile.password,
        host=profile.host, port=profile.port, sslmode='verify-full', sslrootcert=profile.sslrootcert,
        require_auth='scram-sha-256', gssencmode='disable', sslcertmode='disable',
        options='', autocommit=True, connect_timeout=5)
    creation = None
    try:
        creation = FreshCurrentDatabaseCreation.create(args, operator_connection=connection,
            database=selected.database, operator=selected.operator)
        # The world of the start learns of the creation before the start (demo_runtime.LocalWorld.created).
        world.created(creation)
        return runtime.launch_prepared(args)
    finally:
        if creation is not None:
            creation.close()
        else:
            connection.close()
