"""Check or apply the restricted runtime role's post-migration grants."""
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from control_plane.database_grants import GrantCheckRefused, runtime_grants


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--role', required=True)
        parser.add_argument('--database', required=True)
        parser.add_argument('--database-identity', required=True)
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--operator')
        parser.add_argument('--reason')

    def handle(self, *args, **options):
        try:
            report = runtime_grants(connection, **{key: options[key] for key in
                ('role', 'database', 'database_identity', 'apply', 'operator', 'reason')})
        except GrantCheckRefused as exc:
            raise CommandError(f'Runtime database grant check failed: {exc} Keep the application stopped.') from None
        except Exception as exc:
            # Driver messages can contain connection secrets or SQL parameters.
            raise CommandError(f'Runtime database grant check failed ({type(exc).__name__}); keep the application stopped.') from None
        self.stdout.write(json.dumps(report, sort_keys=True))
        if report['missing'] and not report['applied']:
            raise CommandError('Runtime database grants are incomplete; review and apply them as the operator.')
