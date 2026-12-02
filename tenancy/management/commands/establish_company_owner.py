"""ADR 0149 authenticated operator ownership establishment, not a tenant action."""
from django.core.management.base import BaseCommand,CommandError
from django.core.exceptions import ValidationError
from tenancy.models import Organization
from tenancy.operator_actions import ConsoleDenied,establish_company_owner


class Command(BaseCommand):
    help='Establish an initial or recovered company owner after verifying the authorized representative.'

    def add_arguments(self,parser):
        parser.add_argument('company')
        parser.add_argument('--membership',required=True)
        parser.add_argument('--expected-role-revision',type=int,required=True)
        parser.add_argument('--operator',required=True)
        parser.add_argument('--reason',required=True)
        parser.add_argument('--verification-reference',required=True)
        parser.add_argument('--confirm-verified-representative',action='store_true')

    def handle(self,*args,**options):
        try:
            company=Organization.objects.get(pk=options['company'])
            member=establish_company_owner(organization=company,membership_id=options['membership'],
                expected_revision=options['expected_role_revision'],operator=options['operator'],reason=options['reason'],
                verification_reference=options['verification_reference'],confirmed=options['confirm_verified_representative'])
        except (ConsoleDenied,Organization.DoesNotExist,ValueError,ValidationError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f'Company owner assignment recorded for membership {member.pk} at revision {member.role_revision}.')
