#!/usr/bin/env python3
"""Upgrade a Dezk Community Edition install to a staged release (docs/editions.md decision 6).

``dezk_community_install.sh BUNDLE --upgrade`` verifies the new bundle, stages its release beside the
serving release, and then runs this file from the new release as root:

    RELEASE/source/.venv/bin/python -I -B RELEASE/source/scripts/dezk_open_upgrade.py upgrade

The upgrade has these steps. Each step writes one row to the root-only journal
``/var/lib/dezk/upgrades/<operation>/journal.jsonl``:

1. ``preflight``: read the serving release from ``/etc/dezk/community.env``, and the world's databases from the
   profiles that the state root selects (the start's own selection, ``dezk_open.open_start_arguments``); refuse a
   missing or malformed profile, and a database whose identity differs from the identity that the install pinned.
   Check both staged releases with ``release_bundle.py check-staged``, and the free space for the capture and for a
   rollback copy. Each refusal comes before the stop.
2. ``stop``: stop ``dezk-community.service``.
3. ``capture``: a ``pg_dump`` of each database of the world to a root-only file, the run record and the
   selection markers of the state root (shared steps of ``scripts/upgrade_steps.py``).
4. ``migrate``: the new release's control-plane and service schema migrations, as each schema's owner,
   with the migration review and the configuration guard. The review and the guard only read; a refusal
   there restores no database.
5. ``grants``: the runtime role's grants of the new release. The open edition keeps no audit record
   (docs/editions.md decision 5), so this step records no operator action.
6. ``start``: point ``community.env`` at the new release and its guest images, start the service and wait
   until the world is ready: a ready line of a root process that names the run root of this start, and then an
   active unit with no restart. An open computer boots the squashfs of its image (docs/editions.md decision 2e), so
   the start builds no shared root.
7. ``release-skills``: after the activation, ``scripts/dezk_open.py release-skills`` of the new release
   holds its platform skill seeds. A failure is recorded and does not roll back;
   the upgrade then prints a warning with the command that publishes them again, and exits 3.

A failure before activation rolls back: the upgrade stops the service if necessary, restores each database from its capture
into a fresh database when a migration ran (the migrated database is kept under another name for
inspection), puts back the run record, the selection markers and ``community.env``, puts back the host files
that the installer kept (``--host-files``) and reloads systemd, and only then starts the previous release again.
The upgrade keeps the previous release, its guest images and the capture.
A stop signal (SIGINT, SIGTERM or SIGHUP) before activation starts rollback, which ignores further signals.
After durable activation the new release serves even if the final timer or cleanup step fails (exit 4).
A journal row that cannot be written does not stop the rollback.

The installer holds the host lock ``/run/dezk-community/upgrade.lock`` from before its first change and gives it to
this program (``--lock-fd``); a direct run takes the lock itself. An upgrade whose rollback failed, or that stopped
before its end, leaves its journal without an end; a further upgrade or install then refuses until the operator
marks that upgrade as resolved (``resolved`` in its folder, docs/community-install.md).

This upgrade has no admit, rehearse or retention step. It does not use the retired upgrade coordinator.
These steps are an application guard run by the root operator, not a security boundary.
"""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY / 'scripts'))
from upgrade_steps import (ConfigurationGuard, Journal, StepRefused, apply_service_schemas,  # noqa: E402
                           configuration_rule, keep_selection_markers, restore_fresh, restore_selection_markers)
from dezk_open import DIRECT_PROFILES, installed_connector_databases  # noqa: E402  (dezk_open puts the repository first)

CONFIG = Path('/etc/dezk/community.env')
UNIT = 'dezk-community.service'
EXPIRY_TIMER = 'dezk-community-expiry.timer'
# The exit status of an upgrade that serves the new release but could not publish its release skills.
EXIT_SKILLS_NOT_PUBLISHED = 3
EXIT_ACTIVATED_NEEDS_ATTENTION = 4
UPGRADES = Path('/var/lib/dezk/upgrades')
LOCK = Path('/run/dezk-community/upgrade.lock')
# The start script writes the run root of each start here (dezk_community_install.sh).
RUN_ROOT = Path('/run/dezk-community/run-root')
# An operator writes this file into the folder of an upgrade that did not finish, after the repair.
RESOLVED = 'resolved'
# The profiles that a start of the open world must select (dezk_open.open_start_arguments).
REQUIRED_PROFILES = ('control-plane', 'controller-admission')
# The selections written by current_database_preparation. The alert pin gives the digest of its selection receipt.
PROFILE_PINS = {'control-plane': 'control-plane-baseline.json', 'controller-admission': 'controller-admission-launch.json',
                'network-observation': 'network-observation-launch.json', 'browser-execution': 'browser-execution-database.json',
                'alert-notifier': 'alert-database.json'}
PROFILE_LIMIT = 65536
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
PG_SOCKET = '/var/run/postgresql'
SAFE_PATH = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'
OWNER_SQL = "SELECT tableowner FROM pg_tables WHERE schemaname='public' AND tablename='django_migrations'"
IDENTITY_SQL = 'SELECT identity FROM tenancy_controlplanedatabaseidentity WHERE id = 1'
# Older releases report readiness without a run root.
LEGACY_READY = frozenset(('Dezk is ready.', 'Chat demo is ready.'))
READY_SECONDS = 1200


def final_line(text, limit=300):
    """The last line of an error text, cut to ``limit`` characters. For a failed program it is the exception
    line at the end of its traceback; the last 300 characters of the text start in the middle of a frame line."""
    lines = [line.strip() for line in str(text).splitlines() if line.strip()]
    return lines[-1][:limit] if lines else ''


class UpgradeFailed(StepRefused):
    pass


class UpgradeInterrupted(BaseException):
    """A stop signal during the upgrade (Community hardening X1). It is not an Exception, so only the handlers that
    roll back catch it."""


def interrupted(number, frame):
    raise UpgradeInterrupted(f'The upgrade received {signal.Signals(number).name}.')


def say(text):
    """Print to standard error; a closed terminal (after SIGHUP) does not stop the caller."""
    try:
        print(text, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


def unfinished_upgrade(upgrades, current=None):
    """Find a pending host or database change. Older upgrades have only a journal.

    The installer writes pending before changing the host files. It and its upgrader own one operation under the
    same lock. A durable activation, a complete rollback, or the operator's resolved file ends the operation.
    """
    upgrades = Path(upgrades)
    if not upgrades.is_dir():
        return None
    for folder in sorted(upgrades.iterdir()):
        journal = folder / 'journal.jsonl'
        if folder == current or not folder.is_dir() or folder.is_symlink() or (folder / RESOLVED).exists():
            continue
        if (folder / 'pending').exists():
            return folder
        if not journal.is_file():
            continue
        started = ended = False
        for line in journal.read_text(errors='replace').splitlines():
            try:
                row = json.loads(line)
                step, outcome = row['step'], row['outcome']
            except (ValueError, TypeError, KeyError):
                ended = False
                break
            started = started or (step, outcome) == ('preflight', 'succeeded') and row.get('previous') != row.get('release')
            if step in ('activate', 'rollback'):
                ended = outcome == 'succeeded'
        if started and not ended:
            return folder
    return None


def unfinished_text(folder):
    return (f'An earlier upgrade did not finish: {folder}. Its rollback failed, or it was stopped before its end, so '
            f'the install can serve neither release correctly. The script does not continue. Read {folder}/journal.jsonl, '
            'and repair the install as docs/community-install.md "When an upgrade fails" says. Then mark that '
            f'upgrade as resolved with: sudo touch {folder}/{RESOLVED}')


def sync_directory(path):
    descriptor = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def progress(line, *, flush):
    """Losing the terminal after fsync does not change the durable outcome."""
    try:
        print(line, flush=flush)
    except (OSError, ValueError):
        pass


def read_document(path, what):
    """A JSON object of at most PROFILE_LIMIT bytes; a missing, large or malformed file refuses."""
    try:
        data = Path(path).read_bytes()
        value = json.loads(data) if len(data) <= PROFILE_LIMIT else None
    except (OSError, ValueError):
        value = None
    if type(value) is not dict:
        raise UpgradeFailed(f'The {what} {path} is missing or malformed; the upgrade does not guess the databases.')
    return value, data


def read_config(path):
    """``community.env`` as a dict; the install script writes it with shell quoting."""
    values = {}
    for line in Path(path).read_text().splitlines():
        if line.strip() and not line.lstrip().startswith('#'):
            key, _, value = line.partition('=')
            values[key.strip()] = ' '.join(shlex.split(value))
    return values


def config_text(values):
    lines = ['# Written by dezk_community_install.sh. The service starts this release with these options.']
    for key in ('DEZK_RELEASE', 'DEZK_RUN_PARENT'):
        lines.append(f'{key}={values[key]}')
    lines.append(f'DEZK_OPTIONS="{values["DEZK_OPTIONS"]}"')
    return '\n'.join(lines) + '\n'


def option(options, flag):
    found = [options[index + 1] for index, item in enumerate(options[:-1]) if item == flag]
    if len(found) != 1:
        raise UpgradeFailed(f'community.env names no single {flag}.')
    return found[0]


def image_digest(release):
    try:
        return json.loads((release / 'release.json').read_text())['files']['desktop.squashfs']['sha256']
    except (OSError, ValueError, KeyError):
        return None


class Upgrade:
    """One upgrade of the install from the serving release to the release of this source tree."""

    def __init__(self, *, source=REPOSITORY, config=CONFIG, upgrades=UPGRADES, run=subprocess.run,
                 sleep=time.sleep, now=time.time, ready_seconds=READY_SECONDS, lock=LOCK,
                 postgres_home=Path('/var/lib/postgresql'), lock_fd=None, host_files=None, manifest=None,
                 run_root=RUN_ROOT, space=None, signals=True, operation=None):
        self.source, self.config_path, self.upgrades = Path(source), Path(config), Path(upgrades)
        self.lock, self.postgres_home = Path(lock), Path(postgres_home)
        self._run, self.sleep, self.now, self.ready_seconds = run, sleep, now, ready_seconds
        self.defer_interrupt, self.stop_signal = False, None
        self.operation = Path(operation) if operation is not None else None
        self.lock_fd, self.manifest, self.run_root, self.signals = lock_fd, manifest, Path(run_root), signals
        self.host_files = None if host_files is None else Path(host_files)
        self.space = space
        self.done = []  # The steps that changed the install, for the rollback.

    # The host.
    def interrupt(self, number, frame):
        if self.defer_interrupt:
            self.stop_signal = number
        else:
            interrupted(number, frame)

    def run(self, *args, **kwargs):
        # A runuser child owns the database operation. Wait for it to return before recovery starts.
        self.defer_interrupt = True
        try:
            return self._run(*args, **kwargs)
        finally:
            self.defer_interrupt = False
            if self.stop_signal is not None:
                number, self.stop_signal = self.stop_signal, None
                interrupted(number, None)

    def command(self, argv, *, timeout=600, check=True, **kwargs):
        result = self.run(argv, capture_output=True, text=True, timeout=timeout, **kwargs)
        if check and result.returncode != 0:
            raise UpgradeFailed(f'{argv[0]} {argv[1] if len(argv) > 1 else ""} failed: '
                                + (result.stderr or result.stdout or '').strip()[-300:])
        return result

    def client(self, tool, *arguments, stdin=None, stdout=None):
        """One PostgreSQL client tool as the postgres account over the local socket (upgrade_steps)."""
        return self.run(['runuser', '-u', 'postgres', '--', tool, '-h', PG_SOCKET, '-p', str(self.port), *arguments],
                        stdin=stdin, stdout=stdout if stdout is not None else subprocess.PIPE,
                        stderr=subprocess.PIPE, timeout=3600, cwd='/')

    def psql(self, database, sql):
        result = self.client('psql', '-d', database, '-qAtX', '-v', 'ON_ERROR_STOP=1', '-c', sql)
        if result.returncode != 0:
            raise UpgradeFailed('A database read failed: ' + result.stderr.decode('utf-8', 'replace').strip()[-300:])
        return result.stdout.decode()

    def as_postgres(self, arguments, name, timeout=3600):
        """One program of the new release as the postgres account, with its log in the journal folder."""
        command = ['runuser', '-u', 'postgres', '--', 'env', '-i', f'PATH={SAFE_PATH}', 'HOME=/var/lib/postgresql',
                   'LC_ALL=C.UTF-8', 'PYTHONDONTWRITEBYTECODE=1',
                   str(self.source / '.venv/bin/python'), '-I', '-B', *map(str, arguments)]
        result = self.run(command, cwd=self.source, capture_output=True, timeout=timeout)
        log = self.root / f'{name}.log'
        with log.open('ab') as stream:
            stream.write(result.stderr + result.stdout)
        if result.returncode != 0:
            raise UpgradeFailed(f'{name} failed; see {log}.')
        return result.stdout.decode('utf-8', 'replace')

    def unit(self, action):
        self.command(['systemctl', action, UNIT], timeout=360)

    def unit_state(self):
        result = self.command(['systemctl', 'show', UNIT, '-p', 'ActiveState', '-p', 'NRestarts'], check=False)
        values = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
        return values.get('ActiveState', ''), int(values.get('NRestarts') or 0)

    # The steps.
    def preflight(self):
        if os.geteuid() != 0:
            raise UpgradeFailed('Run the upgrade as root.')
        self.config = read_config(self.config_path)
        self.previous_source = Path(self.config['DEZK_RELEASE'])
        self.previous, self.release = self.previous_source.parent, self.source.parent
        if self.previous == self.release:
            self.journal.record('preflight', 'succeeded', previous=self.previous.name, release=self.release.name)
            return
        options = shlex.split(self.config['DEZK_OPTIONS'])
        self.state = Path(option(options, '--state-root'))
        if option(options, '--desktop-artifacts') != str(self.previous / 'artifacts'):
            raise UpgradeFailed('community.env names guest images outside the serving release.')
        self.options = [str(self.release / 'artifacts') if index and options[index - 1] == '--desktop-artifacts'
                        else item for index, item in enumerate(options)]
        for release in (self.previous, self.release):
            if not (release / '.ready').is_file() or not (release / 'source/.venv/bin/python').exists():
                raise UpgradeFailed(f'{release} is not a staged release.')
        self.select_databases()
        self.check_identity()
        self.check_space()
        self.check_staged()
        self.images = {'previous': image_digest(self.previous), 'release': image_digest(self.release)}
        self.journal.record('preflight', 'succeeded', previous=self.previous.name, release=self.release.name,
                            databases=self.databases, images=self.images)

    def select_databases(self):
        """Community hardening B7: the databases of the profiles that a start of the world selects, as
        ``dezk_open.open_start_arguments`` selects them, and no other profile of the folder. A required profile that
        is missing, a selected profile that is malformed, a connector profile that differs from its pin, or another
        PostgreSQL port refuses. The control-plane profile must name the database and the identity that the install
        pinned in ``pins/control-plane-database.json``."""
        profiles, pins = self.state / 'profiles', self.state / 'pins'
        marker, _ = read_document(pins / 'control-plane-database.json', 'control-plane database pin')
        if (type(marker.get('schema')) is not int or marker['schema'] != 1 or marker.get('backend') != 'postgresql'
                or type(marker.get('database')) is not str
                or type(marker.get('database_identity')) is not str or not marker['database_identity']):
            raise UpgradeFailed(f'The control-plane database pin {pins / "control-plane-database.json"} is malformed.')
        selected = {}
        for name in (*DIRECT_PROFILES.values(), 'browser-execution'):
            path, pin = profiles / f'{name}.json', pins / PROFILE_PINS[name]
            if name in REQUIRED_PROFILES or path.exists() or pin.exists():
                selected[name] = path, pin, name
        from workspaces.firecracker import ProviderDenied
        try:
            connectors = installed_connector_databases(self.state)
        except ProviderDenied as error:
            raise UpgradeFailed(str(error)) from None
        documents = {f'connector-{name}': entry['binding'] for name, entry in connectors.providers.items()}
        for name, (path, pin, service) in selected.items():
            value, data = read_document(path, 'database profile')
            if (type(value.get('database')) is not str or type(value.get('user')) is not str or not value['user']
                    or type(value.get('port')) is not int or not 1 <= value['port'] <= 65535
                    or value.get('host') not in ('127.0.0.1', 'localhost', '::1')):
                raise UpgradeFailed(f'The database profile {path} is malformed.')
            if name == 'control-plane' and (value['database'] != marker['database']
                                            or value.get('database_identity') != marker['database_identity']):
                raise UpgradeFailed('The control-plane profile names another database than the install pinned.')
            selection, _ = read_document(pin, 'database profile pin')
            selected_path, digest = selection.get('runtime_profile'), selection.get('profile_sha256')
            if service == 'alert-notifier':
                from workspaces.alert_selection import selection as alert_selection
                from workspaces.network_observation_selection import canonical
                receipt = alert_selection(self.state / 'alerts/alerts.sqlite3')
                if receipt is None or hashlib.sha256(canonical(receipt)).hexdigest() != selection.get('selection_sha256'):
                    raise UpgradeFailed(f'The alert selection differs from its pin {pin}.')
                selected_path, digest = selection.get('profile_path'), receipt['fresh']['profile_sha256']
            if (selection.get('service') != service or selected_path != str(path) or not path.is_absolute()
                    or hashlib.sha256(data).hexdigest() != digest):
                raise UpgradeFailed(f'The database profile {path} differs from its pin {pin}.')
            documents[name] = value
        control = documents['control-plane']
        self.database, self.runtime_role, self.port = control['database'], control['user'], control['port']
        self.identity = marker['database_identity']
        if any(value['port'] != self.port for value in documents.values()):
            raise UpgradeFailed('A selected database profile names another PostgreSQL port than the control plane.')
        self.databases = sorted({value['database'] for value in documents.values()})
        for name in self.databases:
            if not re.fullmatch('[a-z0-9_]{1,40}', name):
                raise UpgradeFailed(f'The database name {name} is outside the upgrade shape.')

    def check_identity(self):
        """B7: the control-plane database must have the identity that the install pinned, before the stop."""
        live = self.psql(self.database, IDENTITY_SQL).strip()
        if live != self.identity:
            raise UpgradeFailed(f'The database {self.database} has another identity than the install pinned. '
                                'The upgrade does not change it.')

    def check_space(self):
        """B11: before the stop, the capture and a rollback copy of the databases must fit with the volume reserve
        (``workspaces.volume_space``). Each is at most the size of the databases."""
        sys.path.insert(0, str(REPOSITORY))
        from workspaces.volume_space import SpaceRefused, require
        space = self.space or require
        size = sum(int(self.psql(name, f"SELECT pg_database_size('{name}')").strip()) for name in self.databases)
        try:
            data = Path(self.psql('postgres', 'SHOW data_directory').strip())
            if data.stat().st_dev == self.upgrades.stat().st_dev:
                space(self.upgrades, 2 * size, 'The database capture and rollback copy')
            else:
                space(self.upgrades, size, 'The database capture')
                space(data, size, 'The rollback copy of the databases')
        except SpaceRefused as error:
            raise UpgradeFailed(str(error)) from None

    def check_staged(self):
        """S7: each release checks its own staged tree against its release manifest before the stop, so a damaged
        release fails here and not in the start or the rollback."""
        for release in (self.previous, self.release):
            manifest = (release / '.ready').read_text().strip()
            if release == self.release and self.manifest is not None and manifest != self.manifest:
                raise UpgradeFailed(f'The staged release {release.name} has another manifest than the bundle.')
            source = release / 'source'
            result = self.command([str(source / '.venv/bin/python'), '-I', '-B', str(source / 'scripts/release_bundle.py'),
                                   'check-staged', '--release', str(release), '--manifest-sha256', manifest],
                                  timeout=1800, check=False, cwd=source)
            if result.returncode != 0:
                raise UpgradeFailed(f'The staged release {release.name} failed its check: '
                                    + final_line(result.stderr or result.stdout or ''))

    def stop(self):
        self.done.append('stop')
        self.unit('stop')
        self.command(['systemctl', 'reset-failed', UNIT], check=False)
        if self.unit_state()[0] in ('active', 'activating', 'deactivating'):
            raise UpgradeFailed('The service did not stop.')
        self.journal.record('stop', 'succeeded')

    def capture(self):
        dumps = {}
        for database in self.databases:
            path = self.root / f'{database}.dump'
            with path.open('wb') as stream:
                path.chmod(0o600)
                result = self.client('pg_dump', '-Fc', database, stdout=stream)
                if result.returncode != 0:
                    raise UpgradeFailed('The database capture failed: ' + result.stderr.decode('utf-8', 'replace')[-300:])
                stream.flush()
                os.fsync(stream.fileno())
            dumps[database] = path.stat().st_size
        record = self.state / 'pins/run.json'
        if record.exists():
            shutil.copy2(record, self.root / 'run.json')
        markers = keep_selection_markers(self.state, self.root / 'markers')
        shutil.copy2(self.config_path, self.root / 'community.env')
        # All capture files and their directory entries are in this new operation folder on one filesystem.
        self.command(['/usr/bin/sync', '--file-system', str(self.root)], timeout=3600)
        self.done.append('capture')
        self.journal.record('capture', 'succeeded', bytes=dumps, markers=len(markers))

    def operator_target(self, database):
        """Public facts only (no password) for demo_root_operator.py; the postgres account reads it."""
        owner, identity = self.psql(database, OWNER_SQL).strip(), self.identity  # B7: the pinned identity
        target = self.postgres_home / f'.dezk-upgrade-{self.root.name}-{database}.json'
        target.write_text(json.dumps({'database': database, 'host': PG_SOCKET, 'port': self.port, 'owner': owner,
                                      'identity': identity, 'superuser': 'postgres'}))
        shutil.chown(target, 'postgres', 'postgres')
        target.chmod(0o600)
        self.targets.append(target)
        return target

    def schemas(self, database):
        target = json.dumps({'database': database, 'host': PG_SOCKET, 'port': self.port, 'superuser': 'postgres'})

        def schemas(command, name, member=None):
            output = self.as_postgres([self.source / 'scripts/demo_root_service_schemas.py', self.source, target,
                                       command, *([member] if member else [])], f'{database}-{name}')
            return json.loads(output) if command in ('plan', 'review', 'grant') else output
        return schemas

    def migrate(self):
        operator = self.source / 'scripts/demo_root_operator.py'
        target = self.operator_target(self.database)
        report = json.loads(self.as_postgres([operator, self.source, target, 'classify_release_migrations'], 'review'))
        guard = ConfigurationGuard(lambda sql: self.psql(self.database, sql), refuse=UpgradeFailed)
        configuration = guard.configuration(configuration_rule(report, refuse=UpgradeFailed))
        # S2: the review and the fingerprints only read. The rollback restores the databases only from here on.
        self.done.append('migrate')
        self.as_postgres([operator, self.source, target, 'migrate', '--noinput'], 'control-plane')
        applied = {}
        for database in self.databases:
            applied[database] = [member for member, _ in apply_service_schemas(self.schemas(database), refuse=UpgradeFailed)]
            self.schemas(database)('grant', 'service-grants')
        counts = guard.configuration_check(configuration)
        self.journal.record('migrate', 'succeeded', service_members=applied, configuration=counts)

    def grants(self):
        output = self.as_postgres([self.source / 'scripts/dezk_open_upgrade.py', 'grant-runtime',
                                   self.operator_target(self.database), self.runtime_role], 'grants')
        self.journal.record('grants', 'succeeded', **json.loads(output.splitlines()[-1]))

    def write_config(self, values):
        staged = self.config_path.with_name(self.config_path.name + '.new')
        with staged.open('w') as stream:
            stream.write(config_text(values))
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
        os.replace(staged, self.config_path)
        sync_directory(self.config_path.parent)

    def ready(self, log, run):
        """S4: a ready line of this start. The line names the run root of the start; a release from before that line
        names no run root, and then the run root must hold the access file that the world writes before the line."""
        lines = log.splitlines()
        if f'Dezk is ready. Run root: {run}' in lines:
            return True
        return not LEGACY_READY.isdisjoint(lines) and (Path(run) / 'interactive.json').is_file()

    def start_and_wait(self):
        """Start the service and wait until the world is ready; a restart or a stop fails the wait.

        S4: only a root process's line counts (``_UID=0``), it must belong to the run root of this start (the start
        script writes it; an earlier one is removed first), and the unit must be active with no restart after it."""
        since = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.now()))
        self.run_root.unlink(missing_ok=True)
        self.command(['systemctl', 'reset-failed', UNIT], check=False)
        self.unit('start')
        deadline = self.now() + self.ready_seconds
        while self.now() < deadline:
            try:
                run = self.run_root.read_text().strip()
            except OSError:
                run = ''
            seen = False
            if run:
                journal = self.command(['journalctl', '-q', '-t', 'dezk-community', '_UID=0', '--since', since,
                                        '-o', 'cat'], check=False, timeout=60)
                seen = journal.returncode == 0 and self.ready(journal.stdout, run)
            state, restarts = self.unit_state()
            if restarts or state not in ('active', 'activating') or seen and state != 'active':
                raise UpgradeFailed(f'The service stopped before it was ready ({state}, {restarts} restarts); '
                                    'see journalctl -t dezk-community.')
            if seen:
                return
            self.sleep(5)
        raise UpgradeFailed(f'The service was not ready in {self.ready_seconds} s.')

    def start(self):
        self.done.append('switch')
        self.write_config({**self.config, 'DEZK_RELEASE': str(self.source), 'DEZK_OPTIONS': ' '.join(self.options)})
        self.start_and_wait()
        self.journal.record('start', 'succeeded', release=self.release.name,
                            image_changed=self.images['previous'] != self.images['release'])

    def release_skills(self):
        """The new release's platform skill seeds, held with no click.
        It runs after a successful start. A failure does not roll back the upgrade; it returns the reason, and the
        upgrade then says so and exits with EXIT_SKILLS_NOT_PUBLISHED. None when the skills are published."""
        try:
            result = self.command([str(self.source / '.venv/bin/python'), '-I', '-B',
                                   str(self.source / 'scripts/dezk_open.py'), 'release-skills', '--state-root',
                                   str(self.state), '--reason', f'Skills of release {self.release.name[:12]}'],
                                  cwd=self.source)
            published = json.loads(result.stdout.strip().splitlines()[-1])
            self.journal.record('release-skills', 'succeeded', published=len(published.get('published', ())),
                                kept=published.get('kept'), left_out=published.get('left_out'))
            return None
        except (UpgradeFailed, UpgradeInterrupted, OSError, ValueError, IndexError, AttributeError,
                subprocess.SubprocessError) as exc:
            reason = final_line(exc) or type(exc).__name__
            self.note('release-skills', 'failed', reason=reason)
            return reason

    def restore_host_files(self):
        """B5: put back the host files that the installer kept before it wrote the new ones, and their enablement,
        then reload systemd, so the previous release starts with its own unit, start scripts, ``dezk-manage``,
        Firecracker and diagnostic guest image. ``manifest`` in the folder has one line for each kept item:
        ``unit NAME STATE [ACTIVE]``, ``file PATH COPY`` or ``absent PATH``, with tabs between the fields.
        New captures keep enablement and activity separately for the expiry timer."""
        folder = self.host_files
        lines = [line.split('\t') for line in (folder / 'manifest').read_text().splitlines() if line]
        for fields in lines:
            if (len(fields) not in (2, 3, 4) or fields[0] not in ('unit', 'file', 'absent')
                    or fields[0] == 'unit' and len(fields) < 3
                    or fields[0] == 'absent' and len(fields) != 2
                    or len(fields) == 4 and (fields[:2] != ['unit', EXPIRY_TIMER]
                        or fields[2] not in ('absent', 'enabled', 'disabled') or fields[3] not in ('active', 'inactive'))
                    or fields[0] != 'unit' and (not fields[1].startswith('/') or '..' in Path(fields[1]).parts)
                    or fields[0] == 'file' and (len(fields) != 3 or not re.fullmatch('[0-9]{1,4}', fields[2]))):
                raise UpgradeFailed(f'The kept host file list {folder / "manifest"} is malformed.')
        # Disable while the staged file still exists. Only stop a timer whose saved state requires it.
        for kind, name, *rest in lines:
            if kind != 'unit':
                continue
            if rest[0] == 'absent':
                load = self.command(['systemctl', 'show', '-p', 'LoadState', '--value', name], check=False)
                if load.stdout.strip() == 'not-found':
                    continue
            if rest[0] != 'enabled':
                self.command(['systemctl', 'disable', '-q', name])
            # Older captures kept enablement only. Keep their original restoration rule.
            if name == EXPIRY_TIMER and (rest[1:] == ['inactive'] or len(rest) == 1 and rest[0] != 'enabled'):
                self.command(['systemctl', 'stop', name])
        for kind, path, *rest in lines:
            path = Path(path)
            if kind == 'file':
                staged = path.with_name(path.name + '.restore')
                staged.unlink(missing_ok=True)
                shutil.copy2(folder / rest[0], staged, follow_symlinks=False)
                os.replace(staged, path)
            elif kind == 'absent' and (path.is_symlink() or path.is_file()):
                path.unlink()
        self.command(['systemctl', 'daemon-reload'])
        for kind, name, *rest in lines:
            if kind == 'unit' and rest[0] == 'enabled':
                self.command(['systemctl', 'enable', '-q', name])
            if kind == 'unit' and rest[1:] == ['active']:
                self.command(['systemctl', 'start', name])

    def rollback(self):
        """Put the previous release back with the database, the state and the host files that went with it.
        A rollback before the stop changes only the host files back and starts nothing."""
        if 'stop' in self.done:
            self.unit('stop')
            self.command(['systemctl', 'reset-failed', UNIT], check=False)
        restored = []
        if 'migrate' in self.done:
            stamp = self.root.name.split('-')[0]
            for database in self.databases:
                # B6: a scratch name of this operation; restore_fresh refuses one that exists.
                kept = restore_fresh(database=database, scratch=f'{database}_restore_{stamp}',
                                     kept=f'{database}_failed_{stamp}', client=self.client,
                                     dump_path=self.root / f'{database}.dump', refuse=UpgradeFailed)
                restored.append(kept)
        if 'capture' in self.done:
            if (self.root / 'run.json').exists():
                shutil.copy2(self.root / 'run.json', self.state / 'pins/run.json')
            restore_selection_markers(self.state, self.root / 'markers', refuse=UpgradeFailed)
            staged = self.config_path.with_name(self.config_path.name + '.new')
            shutil.copy2(self.root / 'community.env', staged)
            with staged.open('rb') as stream:
                os.fsync(stream.fileno())
            os.replace(staged, self.config_path)
            sync_directory(self.config_path.parent)
        if self.host_files is not None:
            self.restore_host_files()
        if 'stop' in self.done:
            self.start_and_wait()
        return restored

    def note(self, step, outcome, **detail):
        """B11: a journal row on the failure path; a row that cannot be written does not stop the rollback."""
        try:
            self.journal.record(step, outcome, **detail)
        except Exception as error:
            say(f'The journal could not record {step} {outcome}: {error}')
            return False
        return True

    def finish_operation(self):
        pending = self.root / 'pending'
        contents = pending.read_bytes()
        try:
            pending.unlink()
            sync_directory(self.root)
        except (OSError, UpgradeInterrupted):
            if not pending.exists():
                with pending.open('xb') as stream:
                    stream.write(contents)
                    stream.flush()
                    os.fsync(stream.fileno())
                sync_directory(self.root)
            raise

    def remove_targets(self, *, best_effort=False):
        for target in self.targets:
            try:
                target.unlink(missing_ok=True)
            except OSError as error:
                if not best_effort:
                    raise
                say(f'The upgrade could not remove {target}: {error}')

    @contextlib.contextmanager
    def held_lock(self):
        """B4: the host lock. The installer takes it before its first change and gives its open file
        (``--lock-fd``), so one lock covers the whole upgrade; a direct run opens it here."""
        if self.lock_fd is not None:
            given, named = os.fstat(self.lock_fd), os.stat(self.lock)
            if (given.st_dev, given.st_ino) != (named.st_dev, named.st_ino):
                raise UpgradeFailed(f'--lock-fd is not the open file {self.lock}.')
            stream = contextlib.nullcontext(self.lock_fd)
        else:
            self.lock.parent.mkdir(mode=0o755, exist_ok=True)
            stream = self.lock.open('w')
        with stream as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise UpgradeFailed('Another upgrade or install runs.') from None
            yield

    def execute(self):
        self.root = None
        self.targets = []
        # X1: a stop signal becomes an exception that the rollback handles.
        handlers = {number: signal.signal(number, self.interrupt) for number in STOP_SIGNALS} if self.signals else {}
        try:
            with self.held_lock():
                return self._execute()
        finally:
            for number, handler in handlers.items():
                signal.signal(number, handler)

    def _execute(self):
        self.upgrades.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.operation is not None:
            if (self.operation.parent != self.upgrades or self.operation.resolve(strict=True) != self.operation
                    or self.host_files is None or (self.operation / 'pending').read_text() != str(self.host_files) + '\n'):
                raise UpgradeFailed('The proposed operation does not name the backup of this installer.')
        earlier = unfinished_upgrade(self.upgrades, self.operation)
        if earlier is not None:
            raise UpgradeFailed(unfinished_text(earlier))
        self.root = self.operation
        if self.root is None:
            self.root = self.upgrades / (time.strftime('%Y%m%d%H%M%S', time.gmtime(self.now())) + '-' + self.source.parent.name[:12])
            self.root.mkdir(mode=0o700)
            with (self.root / 'pending').open('x') as stream:
                os.fsync(stream.fileno())
            sync_directory(self.root)
            sync_directory(self.upgrades)
        self.journal = Journal(self.root / 'journal.jsonl', echo=True, output=progress)
        step = 'preflight'
        try:
            self.preflight()
            if self.previous != self.release:
                for step in ('stop', 'capture', 'migrate', 'grants', 'start'):
                    getattr(self, step)()
                step = 'activate'
                # A signal after the journal fsync belongs to the serving release. Defer it until the
                # rollback handler has been left, including the journal's console output after fsync.
                self.defer_interrupt = True
                self.journal.record('activate', 'succeeded', release=self.release.name, previous=self.previous.name)
        except BaseException as error:
            # X1: no further signal stops the rollback; its children inherit the ignored signals.
            if self.signals:
                for number in STOP_SIGNALS:
                    signal.signal(number, signal.SIG_IGN)
            self.defer_interrupt, self.stop_signal = False, None
            # These temporary inputs are used only by the migration and grant commands.
            # Failure to remove one must not interrupt recovery of the previous release.
            self.remove_targets(best_effort=True)
            reason = str(error)[-500:] or type(error).__name__
            self.note(step, 'failed', reason=reason)
            if step != 'activate':
                self.note('activate', 'failed', at=step)
            try:
                restored = self.rollback()
            except BaseException as again:
                self.note('rollback', 'failed', reason=str(again)[-500:] or type(again).__name__)
                say(f'The upgrade failed at {step}: {reason}\nThe rollback also failed: {again}\n'
                    f'The capture and the journal are in {self.root}; see docs/community-install.md. A further upgrade '
                    f'or install refuses until you mark this upgrade as resolved: sudo touch {self.root}/{RESOLVED}')
                return 2
            if self.note('rollback', 'succeeded', kept_databases=restored):
                try:
                    self.finish_operation()
                except OSError as failure:
                    say(f'The rollback is complete. Check the operation in {self.root}: {failure}')
            if 'stop' in self.done:
                say(f'The upgrade failed at {step}: {reason}\nThe previous release {self.previous.name} serves again. '
                    f'The journal is in {self.root}.')
            else:
                say(f'The upgrade stopped at {step}: {reason}\nThe service was not stopped, and the release that '
                    f'served still serves. The journal is in {self.root}.')
            return 1
        # The release is durably activated (or already served). Cleanup must never reverse it.
        try:
            self.stop_signal = None
            self.defer_interrupt = False
            self.remove_targets()
            if self.host_files is not None:
                new_timer = f'unit\t{EXPIRY_TIMER}\tabsent\tinactive'
                if new_timer in (self.host_files / 'manifest').read_text().splitlines():
                    self.command(['systemctl', 'enable', '-q', '--now', EXPIRY_TIMER])
            self.finish_operation()
        except (OSError, UpgradeFailed, UpgradeInterrupted, subprocess.SubprocessError) as error:
            say(f'The release {self.release.name} serves. Check the expiry timer and the operation in {self.root}: {error}')
            return EXIT_ACTIVATED_NEEDS_ATTENTION
        if self.previous == self.release:
            progress(f'The install already serves {self.release.name}.', flush=True)
            return 0
        skills = self.release_skills()
        progress(f'Dezk Community Edition serves {self.release.name}. The previous release {self.previous.name}, '
                 f'its guest images and the capture in {self.root} are kept.', flush=True)
        if skills is not None:
            # The release serves, but its new and changed platform skills are not published.
            say(f'WARNING: the release skills were not published: {skills}\n'
                  f'The release serves without its new and changed platform skills. Publish them again, as root:\n'
                  f'  cd {self.source} && .venv/bin/python -I -B scripts/dezk_open.py release-skills '
                  f'--state-root {self.state} --reason {shlex.quote("Skills of release " + self.release.name[:12])}\n'
                  f'The journal is in {self.root}.')
            return EXIT_SKILLS_NOT_PUBLISHED
        return 0


def grant_runtime(target_path, role):
    """As the postgres account: grant the runtime role what the release's table rules name.

    The same grants as ``runtime_database_grants --apply``, with no operator action: the open edition writes no
    operator action row and its audit sink keeps no record (docs/editions.md decision 5). The service is stopped.
    It first revokes the rights of the release before that this release's table rules do not give: those on retired
    relations, and the write rights on the tables that no open code writes. A rollback to the release before
    restores the database with its grants, and that release's own grant step grants its rules again.
    """
    target = json.loads(Path(target_path).read_text())
    if target.get('superuser') != 'postgres' or os.geteuid() != pwd.getpwnam('postgres').pw_uid:
        raise SystemExit('grant-runtime runs as the postgres account.')
    sys.path.insert(0, str(REPOSITORY))
    os.environ['DJANGO_SETTINGS_MODULE'] = 'control_plane.settings'
    from django.conf import settings
    settings.DATABASES = {'default': {
        'ENGINE': 'django.db.backends.postgresql', 'NAME': target['database'], 'USER': 'postgres', 'PASSWORD': '',
        'HOST': target['host'], 'PORT': str(target['port']), 'CONN_MAX_AGE': 0,
        'OPTIONS': {'connect_timeout': 5, 'application_name': 'dezk-open-upgrade',
                    'options': '-crole=' + target['owner']}}}
    settings.CONTROL_PLANE_DATABASE_IDENTITY = target['identity']
    import django
    django.setup()
    from django.db import connection
    result = runtime_grant_step(connection, role, target['database'])
    print(json.dumps({'role': role, **result}, sort_keys=True))
    return 0


def runtime_grant_step(connection, role, database):
    """The grants of :func:`grant_runtime` on an open Django ``connection`` to ``database``, in one transaction:
    revoke the retired relations and the moved write rights, then grant what the strict check names as missing,
    then check again. Returns the journal fields: the count granted and the names of the revoked relations and of
    the tables whose write rights it revoked."""
    from django.db import transaction
    from control_plane.database_grants import (inspect_grants, require_current_schema, revoke_moved_rights,
                                               revoke_retired_relations)
    require_current_schema(connection)
    quote = connection.ops.quote_name
    with transaction.atomic(using=connection.alias):
        # An install from an older release can keep retired relations with runtime grants (docs/editions.md), and write
        # rights on tables that no open code writes; revoke them before the strict check.
        revoked = revoke_retired_relations(connection, role)
        moved = revoke_moved_rights(connection, role)
        missing = inspect_grants(connection, role)
        with connection.cursor() as cursor:
            for kind, name, right in missing:
                name = quote(database) if kind == 'database' else quote(name)
                if kind in ('table', 'sequence'):
                    name = 'public.' + name
                cursor.execute(f'GRANT {right} ON {kind.upper()} {name} TO {quote(role)}')
        if inspect_grants(connection, role):
            raise SystemExit('The runtime grants are still incomplete.')
    return {'granted': len(missing), 'revoked': revoked, 'revoked_writes': moved}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)
    upgrade = sub.add_parser('upgrade', help='Upgrade the install to the release of this source tree (root).')
    upgrade.add_argument('--lock-fd', type=int, help='Internal: the open host lock that the installer holds.')
    upgrade.add_argument('--host-files', type=Path, help='Internal: the host files that the installer kept.')
    upgrade.add_argument('--operation', type=Path, help='Internal: the pending operation created by the installer.')
    upgrade.add_argument('--manifest-sha256', help='Internal: the release manifest digest of the bundle.')
    grant = sub.add_parser('grant-runtime', help='Internal: the runtime grants, as the postgres account.')
    grant.add_argument('target', type=Path)
    grant.add_argument('role')
    args = parser.parse_args(argv)
    if args.command == 'grant-runtime':
        return grant_runtime(args.target, args.role)
    try:
        return Upgrade(lock_fd=args.lock_fd, host_files=args.host_files, manifest=args.manifest_sha256,
                       operation=args.operation).execute()
    except (StepRefused, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        say(f'dezk-open-upgrade: {error}')
        return 1


if __name__ == '__main__':
    sys.exit(main())
