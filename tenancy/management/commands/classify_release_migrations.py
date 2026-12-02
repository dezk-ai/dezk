"""Review the pending migrations of this release (control_plane.release_migration_class).

The JSON report names each pending migration; an extension's review may add its own fields.
Any failure prints a fail-closed report and exits non-zero.
The command reads the migration files and the applied-migration table.
It also counts the existing rows that each pending table or column removal drops.

With --check it is the routine migration-state check.
It reads only the applied-migration table and the migration graph, within a deadline.
It skips the system checks, the classification and the row counts.
It exits 0 when no migration is pending.
It fails with one plain line for a pending migration, a conflicting graph, an inconsistent
history, an unavailable database, or an expired deadline.
Both modes are read-only.
"""
import json
import signal
import threading

from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from control_plane.release_migration_class import check_database, classify_database, refusal

# In --check mode a connection attempt gets at most this many seconds.
CONNECT_SECONDS = 2


def bound_connection(alias):
    connection = connections[alias]
    options = connection.settings_dict.setdefault('OPTIONS', {})
    key = 'connect_timeout' if connection.vendor == 'postgresql' else 'timeout'
    current = options.get(key)
    options[key] = CONNECT_SECONDS if not current else min(current, CONNECT_SECONDS)


class Deadline:
    """Raise TimeoutError in the main thread when the check takes too long."""

    def __init__(self, seconds):
        self.seconds = seconds
        self.active = seconds > 0 and threading.current_thread() is threading.main_thread()

    def __enter__(self):
        if self.active:
            def expired(_signum, _frame):
                raise TimeoutError
            self.previous = signal.signal(signal.SIGALRM, expired)
            signal.setitimer(signal.ITIMER_REAL, self.seconds)
        return self

    def __exit__(self, *_exc):
        if self.active:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, self.previous)


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument('--database', default='default')
        parser.add_argument('--check', action='store_true',
                            help='Only report whether migrations are pending, within the deadline.')
        parser.add_argument('--deadline', type=float, default=4.0,
                            help='Seconds that --check may take after startup (default 4).')

    def execute(self, *args, **options):
        if options.get('check'):
            # The routine check reads the graph and the records only.
            options['skip_checks'] = True
        return super().execute(*args, **options)

    def handle(self, *args, **options):
        alias = options['database']
        if options['check']:
            return self.check(alias, options['deadline'])
        try:
            report = classify_database(alias)
        except Exception as exc:
            # Driver messages can contain connection secrets, so report the type only.
            report, text = refusal(alias, type(exc).__name__)
            self.stdout.write(json.dumps(report, sort_keys=True))
            raise CommandError(text) from None
        self.stdout.write(json.dumps(report, sort_keys=True))

    def check(self, alias, deadline):
        try:
            with Deadline(deadline):
                bound_connection(alias)
                pending, applied = check_database(alias)
        except TimeoutError:
            raise CommandError(f'The migration check did not finish within {deadline:g} s.') from None
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        except Exception as exc:
            # Driver messages can contain connection secrets, so report the type only.
            raise CommandError(f'The database {alias} is unavailable for the migration check '
                               f'({type(exc).__name__}).') from None
        if pending:
            raise CommandError(f'{len(pending)} migrations are pending on {alias}: ' + ', '.join(pending)
                               + '. Apply them with the operator migration procedure before startup.')
        self.stdout.write(f'Migrations are current on {alias}: {applied} applied, none pending.')
