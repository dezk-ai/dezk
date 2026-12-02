#!/usr/bin/env python3
"""Relocate stopped member computers' disks to another guest-disk root.

Run it only while the world that uses the state root is stopped. It holds the
state root lock and the provider store lock for the whole run. A part can give
further options, the record sink of the run and further report fields (part
``relocation_options``) and the composer of its operator records. Without one the tree's own
sink answers each request and records nothing (docs/editions.md decision 5). ``--dry-run`` lists the plan and changes nothing.

Rollback: stop the world, run this command again with ``--from`` and ``--to``
swapped, and start the world without ``--guest-disk-root``.

Claims: every check here is an application guard.
"""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
sys.path.insert(0, str(SOURCE / 'scripts'))

from workspaces.disk_relocation import DiskRelocation, RelocationRefused  # noqa: E402
from workspaces.disk_writeback import disk_writeback_profile  # noqa: E402
from workspaces.firecracker import ProviderDenied  # noqa: E402
from workspaces.fixture_identities import fixture_root_lock  # noqa: E402
from workspaces.security_record_sink import AuditSinkClient  # noqa: E402


def run_records(further, state_root):
    """The run's own record (or None) and the context of its record sink settings: the ``records`` of the further
    parts of the relocation (``further``), or the tree's own sink. The open edition's ``AuditSinkClient`` never calls
    a socket, so the path that the tree's sink names is not made."""
    if further is not None:
        return further.records(state_root=state_root, source=SOURCE, refuse=RelocationRefused)
    return None, _tree_sink()


@contextmanager
def _tree_sink():
    yield {'SECURITY_AUDIT_SOCKET': '/run/agent-platform-disk-relocation/audit.sock',
           'SECURITY_AUDIT_UID': str(os.geteuid())}


def dry_run(relocation, state_root):
    try:
        os.close(fixture_root_lock(state_root))
        held = False
    except ProviderDenied:
        held = True
    problems = []
    try:
        relocation.check()
    except ProviderDenied as exc:
        problems.append(str(exc))
    computers = relocation.plan()
    usage = shutil.disk_usage(relocation.target_root)
    return {
        'dry_run': True, 'state_root_held_by_a_world': held, 'refusals': problems,
        'target_free_bytes': usage.free, 'bytes_to_copy': relocation.required_bytes(computers),
        'computers': [{'workspace': item.workspace, 'state': item.state, 'action': item.action,
                       'reason': item.reason, 'logical_bytes': item.logical, 'allocated_bytes': item.allocated}
                      for item in computers]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--state-root', type=Path, required=True)
    parser.add_argument('--from', dest='source', type=Path, required=True, help='The current guest-disk root.')
    parser.add_argument('--to', dest='target', type=Path, required=True, help='The new guest-disk root.')
    parser.add_argument('--operator', required=True, help='The operator identity, such as operator:NAME.')
    # docs/editions.md: the further options, record sink and report fields of the relocation (part
    # ``relocation_options``).
    from workspaces.extensions import launch_part
    further = launch_part('relocation_options')
    further = None if further is None else further()
    # Note: the part composes each operator record from the run's outcome fields. It is resolved
    # here, before the state root lock, the checks and the audit service; a commercial tree without a callable
    # composer refuses and never sends the open fields (the review pattern).
    from workspaces.edition import open_tree
    commercial = not open_tree()
    compose = getattr(further, 'relocation_record', None) if commercial else None
    if commercial and not callable(compose):
        parser.error('The relocation record part is missing or malformed.')
    if further is not None:
        further.add(parser)
    parser.add_argument('--dry-run', action='store_true', help='List the plan and change nothing.')
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        parser.error('Trusted root invocation required.')
    if not args.operator.startswith('operator:') or len(args.operator) > 200:
        parser.error('An operator identity, operator:NAME, is required.')
    os.umask(0o077)
    state_root = args.state_root.absolute()
    results = None
    run_record = None

    def fields(*, finished):
        return {} if further is None else further.report(run_record, finished=finished)
    try:
        relocation = DiskRelocation(state_root, args.source, args.target, writeback_profile=disk_writeback_profile,
                                    **({} if further is None else further.options(args)))
        if args.dry_run:
            print(json.dumps(dry_run(relocation, state_root), indent=1))
            return 0
        lock = fixture_root_lock(state_root)
        try:
            relocation.check()
            run_record, records = run_records(further, state_root)
            with records as settings:
                audit = AuditSinkClient(settings['SECURITY_AUDIT_SOCKET'], int(settings['SECURITY_AUDIT_UID']))
                results = relocation.run(audit, args.operator, compose=compose)
        finally:
            os.close(lock)
    except (ProviderDenied, OSError, subprocess.TimeoutExpired) as exc:
        report = {'refused': str(exc), **fields(finished=False)}
        if results is not None:
            report['results'] = results
        print(json.dumps(report, indent=1))
        return 2
    print(json.dumps({'results': results, **fields(finished=True)}, indent=1))
    return 0 if all(item['result'] in ('succeeded', 'done', 'skipped') for item in results) else 1


if __name__ == '__main__':
    sys.exit(main())
