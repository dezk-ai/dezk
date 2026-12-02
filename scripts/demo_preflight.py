#!/usr/bin/env python3
"""Report, without touching anything, whether a launch would conflict with a
state root's saved hostname policy mode: run it before stopping the deployment
that is serving that root.

A recovery launch of 2026-09-17 selected allow-all over a root whose saved
policy said defaults-plus-team; the policy source refused every generation
and every guest boot failed after the running deployment had been replaced. The
launcher now refuses the mismatch too, but only after the old deployment is gone;
this reads the selected control-plane database read-only and says so
first. It prints one JSON object and exits 0 when the launch mode agrees
with every tenant's saved mode (or no policy is saved), 1 on a conflict, 2
when the root cannot be read."""
import argparse
import json
import sys
from pathlib import Path

# The staged demo environment installs only the packaged apps, and
# control_plane.database_launch imports guest.hermes through workspaces.conversations.
# Without the checkout on the path the PostgreSQL read failed on 2026-10-24 and the
# launcher logged no saved mode. The other launch preflights add the checkout the same way.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

MODES = ('none', 'allow-all', 'defaults-plus-team', 'team-only')


POLICY_SQL = ('SELECT organization_id, mode, revision FROM tenancy_hostnamepolicydocument '
              'ORDER BY organization_id, revision')


def read_policy_modes(db, mark, company=None):
    """Each tenant's newest saved hostname policy {tenant: (mode, revision)},
    and the tenant id of the company slug (None when it is not asked for or absent)."""
    newest = {}
    for tenant, mode, revision in db.execute(POLICY_SQL).fetchall():
        newest[str(tenant)] = (str(mode), int(revision))
    if company is None:
        return newest, None
    row = db.execute(f'SELECT id FROM tenancy_organization WHERE slug = {mark}', (company,)).fetchone()
    return newest, None if row is None else str(row[0])


def selected_policy_modes(state_root, company=None):
    from control_plane.install_database import source_marker
    if source_marker(state_root) is None:
        # Issue 461: the former SQLite source database is never read.
        raise FileNotFoundError('The state root selects no PostgreSQL control-plane database.')
    from control_plane.database_launch import check_control_plane_launch
    from control_plane.database_profile import PrivateDatabaseProfileSource, verify_listener_identity
    import psycopg
    profile = PrivateDatabaseProfileSource().read(check_control_plane_launch(state_root))
    with psycopg.connect(dbname=profile.database, user=profile.user, password=profile.password,
            host=profile.host, port=profile.port, sslmode='verify-full', sslrootcert=profile.sslrootcert,
            connect_timeout=5, options='-c default_transaction_read_only=on -c statement_timeout=5000') as db:
        verify_listener_identity(db, profile.database_identity)
        return read_policy_modes(db, '%s', company)


def preflight(state_root, mode, company=None):
    if mode not in MODES:
        raise ValueError(f'unknown hostname egress mode {mode!r}')
    saved, company_id = selected_policy_modes(state_root, company)
    conflicts = {tenant: {'saved_mode': saved_mode, 'revision': revision}
                 for tenant, (saved_mode, revision) in saved.items() if saved_mode != mode}
    result = {'state_root': str(state_root), 'launch_mode': mode,
              'saved': {tenant: {'mode': saved_mode, 'revision': revision}
                        for tenant, (saved_mode, revision) in saved.items()},
              'conflicts': conflicts, 'ok': not conflicts}
    if company is not None:
        # The launcher without node authority checks and changes only this company's saved mode.
        entry = saved.get(company_id) if company_id is not None else None
        result['company'] = {'slug': company, 'exists': company_id is not None,
                             'mode': entry[0] if entry else None}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--state-root', type=Path, required=True)
    parser.add_argument('--hostname-egress-mode', choices=MODES, required=True)
    parser.add_argument('--company', help='organization slug whose saved mode to report')
    args = parser.parse_args(argv)
    try:
        result = preflight(args.state_root, args.hostname_egress_mode, args.company)
    except Exception as exc:
        print(json.dumps({'state_root': str(args.state_root), 'ok': False, 'unreadable': type(exc).__name__}))
        return 2
    print(json.dumps(result, indent=1))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
