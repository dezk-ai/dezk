"""Set one organization's ADR 0098 sign-in policy under an operator reason."""

from django.core.management.base import BaseCommand, CommandError

from tenancy.models import Organization
from tenancy.operator_actions import ConsoleDenied, set_sign_in_policy
from tenancy.sign_in import extension_methods


def offered_policies():
    """The stored policies that this edition can set. Without an extension's sign-in methods, only the default."""
    if extension_methods() is None:
        return [Organization.SignInPolicy.PASSWORD_ALLOWED]
    return list(Organization.SignInPolicy.values)


class Command(BaseCommand):
    help = "Set an organization's sign-in policy, with the operator and a reason."

    def add_arguments(self, parser):
        parser.add_argument("organization", help="Organization slug.")
        parser.add_argument("policy", choices=offered_policies())
        parser.add_argument("--operator", required=True, help="The operator's own staff username.")
        parser.add_argument("--reason", required=True)

    def handle(self, *args, organization, policy, operator, reason, **options):
        row = Organization.objects.filter(slug=organization).first()
        if row is None:
            raise CommandError("Organization not found.")
        try:
            changed = set_sign_in_policy(organization=row, policy=policy, operator=operator, reason=reason)
        except ConsoleDenied as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"{organization}: {policy}" if changed else f"{organization} already uses {policy}.")
