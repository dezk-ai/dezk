#!/usr/bin/env python3
"""Inspect browser access or issue a legacy bounded group grant (ADR 0030).

A ``--browser-tools`` launch adds ``browser:automate`` to the launch ceiling,
but current company policy may give the operation to every member and a group
may restrict it. Security administrators normally use Company → Security to
enable the company default and Company → Groups to restrict selected groups.
This script retains the older group-grant path for existing fixtures.
``--check`` only resolves and prints each active member's operations.

Grants are immutable. One ends at its expiry, when a member leaves the group,
or when the group is deactivated.

Run as root. The script opens the state root's selected PostgreSQL profile, then
drops to the owner of the state root's source directory:

    sudo .venv/bin/python scripts/browser_automation_policy.py \\
        --state-root STATE_ROOT --company SLUG \\
        --group Researchers --actor admin --days 30 --reason 'Read the supplier portal.'
"""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from control_plane.database_launch import configure_operator_database
from workspaces.firecracker import ProviderDenied


def launch_defaults():
    """The operations a launch without a saved profile already gave everyone: the first profile's operations of the
    tree's edition (``tenancy.company_defaults.default_operations``) over the world's operations."""
    from tenancy.company_defaults import default_operations
    from workspaces.node_world_runtime import world_operations
    return [{'name': 'operations', 'type': 'allowed-set', 'value': default_operations(world_operations())}]


def members_with_capability(company):
    from tenancy.browser_automation import CAPABILITY
    from tenancy.managed_policy import resolve_subject_policy
    from tenancy.models import Membership
    from workspaces.firecracker import ProviderDenied
    report = {}
    for member in Membership.objects.filter(organization=company, status=Membership.Status.ACTIVE).order_by('user__username'):
        try:
            policy = resolve_subject_policy(member).policy
            operations = next((d.value for d in policy.dimensions if d.name == 'operations'), ())
            report[member.user.username] = CAPABILITY in operations
        except ProviderDenied as denied:
            report[member.user.username] = f'refused: {denied}'
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--state-root', type=Path, required=True)
    parser.add_argument('--company', required=True, help='organization slug')
    parser.add_argument('--check', action='store_true', help='resolve and print; save nothing')
    parser.add_argument('--group', help='group name to grant')
    parser.add_argument('--actor', help='username of an active security administrator')
    parser.add_argument('--days', type=int, default=30)
    parser.add_argument('--reason', default='')
    args = parser.parse_args(argv)
    if not args.check and not (args.group and args.actor and args.reason):
        parser.error('A grant needs --group, --actor and --reason.')
    try:
        configure_operator_database(args.state_root)
    except ProviderDenied as refused:
        print(f'{refused} Run as root with a state root that selects PostgreSQL.', file=sys.stderr)
        return 2
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'control_plane.settings')
    os.environ.setdefault('DJANGO_SECRET_KEY', 'operator-policy-' + os.urandom(8).hex())
    os.environ.setdefault('DJANGO_ALLOWED_HOSTS', 'localhost')
    import django
    django.setup()
    from django.core.exceptions import ValidationError
    from tenancy.browser_automation import (delegate_browser_automation, grant_group_browser_automation,
                                            newest_profile)
    from tenancy.models import Membership, Organization, Team
    company = Organization.objects.filter(slug=args.company).first()
    if company is None:
        print(f'no company with slug {args.company!r}', file=sys.stderr)
        return 2
    if not args.check:
        team = Team.objects.filter(organization=company, name=args.group, active=True).first()
        actor = Membership.objects.filter(organization=company, user__username=args.actor,
                                          status=Membership.Status.ACTIVE).first()
        if team is None or actor is None:
            print('no active group or member with those names', file=sys.stderr)
            return 2
        try:
            profile = delegate_browser_automation(
                company, defaults=None if newest_profile(company) else launch_defaults())
            rule = grant_group_browser_automation(actor, str(team.pk), days=args.days, reason=args.reason)
        except ValidationError as refused:
            print(f'refused: {"; ".join(refused.messages)}', file=sys.stderr)
            return 2
        print(f'profile revision {profile.revision} delegates browser:automate; '
              f'group {team.name!r} granted until {rule.expires_at.isoformat()}')
    for username, found in members_with_capability(company).items():
        print(f'  {username}: {found}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
