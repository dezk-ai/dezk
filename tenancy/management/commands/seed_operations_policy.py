"""Give a company with no operations profile the default (ADR 0109, 2026-10-08).

A company created before a first operations profile was saved with it has none,
so every policy check for its members fails closed. This saves the same default
for one named company, and does nothing for a company that already has a
profile.
"""
from django.core.management.base import BaseCommand, CommandError

from tenancy.models import Organization
from tenancy.operator_actions import ConsoleDenied, initialize_operations_policy


class Command(BaseCommand):
    help = "Save the default operations profile for a company that has none."

    def add_arguments(self, parser):
        parser.add_argument("--company", required=True, metavar="SLUG")
        parser.add_argument("--operator", required=True)
        parser.add_argument("--reason", required=True)

    def handle(self, *args, company, operator, reason, **options):
        organization = Organization.objects.filter(slug=company).first()
        if organization is None:
            raise CommandError(f"Organization {company!r} not found.")
        try:
            revision = initialize_operations_policy(organization=organization, operator=operator, reason=reason)
        except ConsoleDenied as exc:
            raise CommandError(str(exc)) from exc
        if revision is None:
            self.stdout.write(f"{company}: already has an operations profile; nothing saved")
            return
        self.stdout.write(f"{company}: saved operations profile revision {revision}")
