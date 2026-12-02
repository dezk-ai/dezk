"""Lock or unlock one company under ADR 0109, with an operator reason.

docs/editions.md (amendment of 2026-11-24): the operator of an install locks and unlocks the company with this command on the
host. The lock is an application guard in the control plane.
"""
from django.core.management.base import BaseCommand, CommandError

from tenancy.company_lock import lock, unlock
from tenancy.models import Organization
from tenancy.operator_actions import ConsoleDenied


class Command(BaseCommand):
    help = "Lock a company to end every member's access, or unlock it, with the operator and a reason."

    def add_arguments(self, parser):
        parser.add_argument('company', help='Company slug.')
        parser.add_argument('action', choices=('lock', 'unlock'))
        parser.add_argument('--operator', required=True, help="The operator's own staff username.")
        parser.add_argument('--reason', required=True)

    def handle(self, *args, company, action, operator, reason, **options):
        row = Organization.objects.filter(slug=company).first()
        if row is None:
            raise CommandError('Company not found.')
        try:
            changed = (lock if action == 'lock' else unlock)(organization=row, operator=operator, reason=reason)
        except ConsoleDenied as exc:
            raise CommandError(str(exc)) from exc
        state = 'locked' if action == 'lock' else 'unlocked'
        self.stdout.write(f'{company}: {state}' if changed else f'{company} is already {state}.')
