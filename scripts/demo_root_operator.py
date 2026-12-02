#!/usr/bin/env python3
"""Run one control-plane management command on an install as the public schema owner.

Usage (the postgres account, called by the install upgrade):

  python -B scripts/demo_root_operator.py RELEASE_SOURCE TARGET_JSON COMMAND [ARGUMENTS]

The postgres operating-system account reaches the install cluster's superuser `postgres` by peer
authentication on the local socket.
The session then sets its role to the public schema owner, so new objects keep that owner.
The target file names the database, socket directory, port, owner role and database identity.
It holds no password.
This is an application guard run by the root operator, not a boundary.
An install with ADR 0166 roles keeps its separate runtime, migration and backup roles.
"""
import json
import os
from pathlib import Path
import pwd
import sys

USAGE = 'Usage: demo_root_operator.py RELEASE_SOURCE TARGET_JSON COMMAND [ARGUMENTS] (postgres)'

COMMANDS = ('classify_release_migrations', 'migrate', 'showmigrations', 'runtime_database_grants',
            # An install publishes the seeds of its serving release that passed the build scan.
            'refresh_platform_seeds')


def main(argv):
    if len(argv) < 3 or argv[2] not in COMMANDS:
        print(USAGE, file=sys.stderr)
        return 2
    target = json.loads(Path(argv[1]).read_text())
    superuser = target.get('superuser')
    if superuser != 'postgres' or os.geteuid() != pwd.getpwnam('postgres').pw_uid:
        print(USAGE, file=sys.stderr)
        return 2
    source = Path(argv[0])
    sys.path.insert(0, str(source))
    os.environ['DJANGO_SETTINGS_MODULE'] = 'control_plane.settings'
    from django.conf import settings
    settings.DATABASES = {'default': {
        'ENGINE': 'django.db.backends.postgresql', 'NAME': target['database'], 'USER': superuser,
        'PASSWORD': '', 'HOST': target['host'], 'PORT': str(target['port']), 'CONN_MAX_AGE': 0,
        'OPTIONS': {'connect_timeout': 5, 'application_name': 'agent-platform-demo-root-operator',
                    'options': '-crole=' + target['owner']}}}
    settings.CONTROL_PLANE_DATABASE_IDENTITY = target['identity']
    import django
    django.setup()
    from django.core.management import call_command
    from django.db import connection
    with connection.cursor() as cursor:
        cursor.execute('SELECT current_database(), current_user, session_user')
        if cursor.fetchone() != (target['database'], target['owner'], superuser):
            print('The root operator session is not the schema owner on the selected database.', file=sys.stderr)
            return 1
    call_command(argv[2], *argv[3:])
    connection.close()
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
