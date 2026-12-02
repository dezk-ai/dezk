"""Retire one stopped computer on this host (tenancy/computer_retirement.py).

  manage.py retire_computer plan --tenant ID --subject ID --workspace ID --operator NAME
  manage.py retire_computer apply --tenant ID --subject ID --workspace ID --operator NAME --reason TEXT

`plan` prints whether the host would delete the computer or give it a new empty disk, and changes
nothing. `apply` does it; the computer's files are gone and cannot be restored.
The operator runs it on the host, with the environment of the install.
"""
import json

from django.core.management.base import BaseCommand, CommandError

from tenancy.computer_retirement import checked_owner, plan, retire
from tenancy.operator_actions import ConsoleDenied
from workspaces.firecracker import ProviderDenied


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('step', choices=('plan', 'apply'))
        for name in ('tenant', 'subject', 'workspace', 'operator'):
            parser.add_argument('--' + name, required=True)
        parser.add_argument('--reason', default='')

    def handle(self, *args, step, tenant, subject, workspace, operator, reason, **options):
        try:
            owner = checked_owner(tenant, subject, workspace)
            if step == 'plan':
                value = plan(owner=owner, operator=operator)
            else:
                value = {'status': retire(owner=owner, operator=operator, reason=reason)}
        except (ConsoleDenied, ProviderDenied) as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(json.dumps({'workspace': owner['workspace'], **value}))
