#!/usr/bin/env python3
"""Save a company's hostname policy with a new default rule (mode) while the
deployment is stopped, keeping every existing rule.

The launcher refuses a mode other than the saved policy's, and the page
refuses a saved mode other than the one the running deployment serves
(ADR 0026: a document in another mode stops every generation booting), so
the mode changes only between two launches. This is that operator step:
run it with the deployment stopped, then launch with the same mode.
Run it as root: it opens the state root's selected PostgreSQL profile, then
drops to the owner of the state root's source directory.

    sudo .venv/bin/python scripts/hostname_policy_mode.py \\
        --state-root STATE_ROOT --company SLUG --mode allow-all [--actor USERNAME]

``--check`` prints the saved policy and exits. The actor is a network or
security administrator of the company; the new revision is recorded as theirs.
"""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from control_plane.database_launch import configure_operator_database
from workspaces.firecracker import ProviderDenied

MODES = ('none', 'allow-all', 'defaults-plus-team', 'team-only')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--state-root', type=Path, required=True)
    parser.add_argument('--company', required=True, help='organization slug')
    parser.add_argument('--mode', choices=MODES)
    parser.add_argument('--actor', default='synthetic', help='username of the administrator recorded on the revision')
    parser.add_argument('--check', action='store_true', help='print the saved policy; save nothing')
    args = parser.parse_args(argv)
    if not args.check and not args.mode:
        parser.error('--mode is required unless --check')
    try:
        configure_operator_database(args.state_root)
    except ProviderDenied as refused:
        print(f'{refused} Run as root with a state root that selects PostgreSQL.', file=sys.stderr)
        return 2
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'control_plane.settings')
    os.environ.setdefault('DJANGO_SECRET_KEY', 'operator-policy-' + os.urandom(8).hex())
    os.environ.setdefault('DJANGO_ALLOWED_HOSTS', 'localhost')
    os.environ.pop('HOSTNAME_EGRESS_SERVED_MODE', None)  # no deployment is serving while it is stopped
    import django
    django.setup()
    from django.core.exceptions import ValidationError
    from django.db import transaction
    from tenancy.hostname_policy import create_hostname_policy, current_hostname_policy
    from tenancy.models import Membership, Organization
    company = Organization.objects.filter(slug=args.company).first()
    if company is None:
        print(f'no company with slug {args.company!r}', file=sys.stderr)
        return 2
    current = current_hostname_policy(company)
    if current is None:
        print(f'company {company.slug}: no saved hostname policy')
    else:
        print(f'company {company.slug}: revision {current.revision} mode {current.mode}, '
              f'{len(current.company_defaults)} defaults, {len(current.company_restrictions)} restrictions, '
              f'{len(current.company_locks)} locks, {len(current.team_grants)} teams with grants, '
              f'{len(current.company_address_grants)} address grants, '
              f'{len(current.company_address_restrictions)} address restrictions, '
              f'{len(current.company_address_locks)} address locks, '
              f'{len(current.team_address_grants)} teams with address grants')
    if args.check:
        return 0
    if current is not None and current.mode == args.mode:
        print(f'mode is already {args.mode}; nothing saved')
        return 0
    actor = Membership.objects.filter(organization=company, user__username=args.actor,
                                      status=Membership.Status.ACTIVE).first()
    if actor is None:
        print(f'no active member {args.actor!r} in {company.slug}', file=sys.stderr)
        return 2
    from tenancy.network_delta import revision_counts
    from tenancy.network_observation import candidate_fields
    # Every saved rule carries over, address rules included: dropping an
    # address restriction or lock on a mode change would widen the policy.
    fields = {**candidate_fields(current), 'mode': args.mode} if current else {
        'mode': args.mode, 'company_defaults': [], 'company_restrictions': [], 'company_locks': [],
        'team_grants': {}, 'company_address_grants': [], 'company_address_restrictions': [],
        'company_address_locks': [], 'team_address_grants': {}}
    try:
        with transaction.atomic():
            # A mode change changes what every subject reaches; its delta is
            # stored on the revision as an editor save's is (ADR 0120).
            Organization.objects.select_for_update().get(pk=company.pk)
            document = create_hostname_policy(actor, **fields, delta_counts=revision_counts(company, fields))
    except ValidationError as exc:
        print('refused: ' + '; '.join(exc.messages), file=sys.stderr)
        return 1
    print(f'saved revision {document.revision} mode {document.mode}; launch with --hostname-egress-mode {document.mode}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
