"""The control-plane scheduler of the assistant routines.

Each pass claims the due routines and runs each one in turn through the
administrative round service, as Django's own uid, with the website's
settings. ``--watch`` repeats every 15 seconds under the runtime's process
supervisor; a claim makes each due time run once, so a second worker is
safe. This process is never in the data path of a member's bot run.

ADR 0209 section 7 (amended 2026-10-23): assistant routines stay here, as
control-plane runs outside any bot run. This worker never reads or answers a
call of a bot run. While the assistant bots are on, each pass also removes
the markers of answered calls past their answer window
(``tenancy.assistant_bots.expire_answered_calls``); that reads and writes only
control-plane records.
"""
import os
from pathlib import Path
import stat
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections

PASS_SECONDS = 15


def ready_marker(value):
    """A private readiness marker of a supervised web worker (docs/editions.md)."""
    if not value: return None
    path = Path(value)
    info = path.parent.lstat()
    if not path.is_absolute() or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise CommandError('The readiness directory must be private and owned by the worker.')
    if path.exists() or path.is_symlink():
        old = path.lstat()
        if not stat.S_ISREG(old.st_mode) or old.st_uid != os.geteuid() or old.st_mode & 0o077:
            raise CommandError('The readiness marker is unavailable.')
        path.unlink()
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    return path


class Command(BaseCommand):
    help = 'Run the due routines of the assistants.'

    def add_arguments(self, parser):
        parser.add_argument('--watch', action='store_true', help='Repeat every 15 seconds under a process supervisor.')
        parser.add_argument('--ready-file', help='Private runtime readiness marker.')

    def handle(self, *args, **options):
        from tenancy.admin_round_client import ServiceModelRound
        from tenancy.assistant_routines import run_pass
        marker = ready_marker(options.get('ready_file'))
        model = ServiceModelRound()
        try:
            while True:
                try:
                    for outcome in run_pass(model):
                        self.stdout.write(f'routine {outcome}')
                except DatabaseError as error:
                    self.stderr.write(f'routine pass unavailable: {type(error).__name__}')
                self.expire_assistant_calls()
                if not options['watch']:
                    break
                close_old_connections()
                time.sleep(PASS_SECONDS)
        finally:
            if marker is not None:
                marker.unlink(missing_ok=True)

    def expire_assistant_calls(self):
        from django.conf import settings
        from tenancy.assistant_bots import expire_answered_calls
        if not settings.ADMIN_ASSISTANT_ENABLED:
            return
        try:
            expire_answered_calls()
        except Exception as error:  # noqa: BLE001 - a later pass records it; routines keep running
            self.stderr.write(f'assistant call expiry unavailable: {type(error).__name__}')
