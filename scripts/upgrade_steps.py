"""Upgrade steps shared by the upgrade adapters (ADR 0234 Environments).

Each upgrade keeps its own adapter (scripts/dezk_open_upgrade.py in the open edition); these functions are the
steps that must behave the same in each of them. A further step of another upgrade comes from the ``upgrade_steps``
part, and this module gives the names that the part lists (``FORMER_NAMES``) to earlier releases.
Every step is an application guard run by the root operator.
"""
from pathlib import Path


class StepRefused(RuntimeError):
    """A shared step refused; each adapter maps it to its own refusal type."""


def apply_service_schemas(schemas, *, refuse=StepRefused, planned=None):
    """Apply each pending service schema migration as its schema owner, then require none pending.

    ``schemas(command, name, member=None)`` runs ``scripts/demo_root_service_schemas.py`` as the
    PostgreSQL account and returns its decoded list. Returns the applied ``[member, pending]`` pairs.
    """
    if planned is None:  # An adapter can plan in its preflight and pass that plan.
        planned = [item for item in schemas('plan', 'service-migration-plan') if item['pending']]
    for item in planned:
        schemas('migrate', 'service-migration-apply', item['member'])
    remaining = [item['member'] for item in schemas('plan', 'service-migration-check') if item['pending']]
    if remaining:
        raise refuse('A pending service schema migration was not applied.')
    return [[item['member'], item['pending']] for item in planned]


# The company configuration that a migration must keep (ported from the former
# install upgrade in an internal issue): each table's rows keep their values in the columns they had, unless the
# release's migration review names a reviewed column drop, table drop or row addition.
# An adapter passes its own tables (``tables``) when its edition keeps more configuration.
CONFIG_TABLES = ('tenancy_organization', 'tenancy_membership', 'tenancy_membershiprole',
                 'tenancy_modelproviderkey', 'tenancy_modelendpoint', 'tenancy_modelselection',
                 'tenancy_hostnamepolicydocument')
# Each query counts violations and must return 0 after migration.
CONFIG_INVARIANTS = {
    'memberships without role rows': 'SELECT count(*) FROM tenancy_membership m WHERE NOT EXISTS '
                                     '(SELECT 1 FROM tenancy_membershiprole r WHERE r.membership_id=m.id)',
}


class ConfigurationChanged(StepRefused):
    """A migration changed company configuration that its review did not accept."""


def configuration_rule(report, *, refuse=StepRefused, tables=CONFIG_TABLES):
    """The configuration changes that a release migration review accepts.

    ``report`` is the JSON of ``classify_release_migrations``. A reviewed RemoveField leaves its
    column out of the comparison, a reviewed DeleteModel removes the table, and a reviewed row
    addition may add rows to its tables. Every other change of a configuration table refuses, and
    a pending migration that drops unreviewed rows refuses before anything runs.
    """
    if type(report) is not dict or report.get('format') != 'agent-platform.release-migration-class.v1':
        raise refuse('The migration review is unavailable.')
    dropped, added = report.get('dropped_rows'), report.get('added_rows')
    if (type(dropped) is not list or type(added) is not list
            or not all(type(item) is dict and item.get('reviewed') is True for item in dropped + added)):
        raise refuse('A pending migration drops or adds unreviewed rows.')
    configured = set(tables)
    columns, dropped_tables, additions = {}, set(), set()
    for item in dropped:
        if item['table'] in configured:
            if item['column'] is None:
                dropped_tables.add(item['table'])
            else:
                columns.setdefault(item['table'], set()).add(item['column'])
    for item in added:
        additions.update(set(item['tables']) & configured)
    return {'dropped_columns': {table: sorted(names) for table, names in sorted(columns.items())},
            'dropped_tables': sorted(dropped_tables), 'added_rows': sorted(additions)}


class ConfigurationGuard:
    """Fingerprint the configuration tables before a migration and compare them after it.

    ``sql(query)`` runs one query on the selected database and returns ``psql -At`` text. An
    upgrade runs it on each database that it migrates. This is an application guard, not a boundary.
    """
    def __init__(self, sql, *, refuse=StepRefused, tables=CONFIG_TABLES, invariants=None):
        self.sql, self.refuse, self.tables = sql, refuse, tuple(tables)
        self.invariants = CONFIG_INVARIANTS if invariants is None else invariants

    def require(self, condition, message, kind=None):
        if not condition:
            raise (kind or self.refuse)(message)

    def fingerprint(self, table, columns, last_id=None):
        import re
        self.require(type(columns) is list and 0 < len(columns) <= 256 and len(set(columns)) == len(columns)
                     and all(type(name) is str and re.fullmatch(r'[a-z_][a-z0-9_]{0,62}', name) for name in columns),
                     'The configuration column projection is unavailable.')
        projection = ','.join('"' + name + '"' for name in columns)
        bound = '' if last_id is None else ' WHERE "id"<=' + str(int(last_id))
        # Compare exactly the original columns; an additive null column is not a changed old value.
        row = self.sql("SELECT count(*),md5(COALESCE(string_agg(to_jsonb(t)::text,E'\\n' ORDER BY "
                       "to_jsonb(t)::text),'')) FROM (SELECT " + projection + ' FROM ' + table + bound
                       + ') t').strip().split('|')
        self.require(len(row) == 2, 'The configuration fingerprint is unavailable.')
        return int(row[0]), row[1]

    def columns(self, table):
        return self.sql("SELECT attname FROM pg_attribute WHERE attrelid='public." + table
                        + "'::regclass AND attnum>0 AND NOT attisdropped ORDER BY attnum").split()

    def configuration(self, rule):
        """Capture the configuration tables under the reviewed rule, before the migration."""
        tables = {}
        for table in self.tables:
            live = self.columns(table)
            dropped = set(rule['dropped_columns'].get(table, ()))
            self.require(dropped <= set(live), 'A reviewed dropped column is not in its table.')
            columns = [name for name in live if name not in dropped]
            count, value = self.fingerprint(table, columns)
            tables[table] = {'count': count, 'digest': value, 'columns': columns}
            if table in rule['added_rows']:
                self.require('id' in columns, 'A reviewed row addition needs a row identifier.')
                tables[table]['last_id'] = int(self.sql('SELECT COALESCE(max("id"),0) FROM ' + table).strip())
        return {'rule': rule, 'tables': tables}

    def configuration_check(self, before):
        """Refuse each configuration change after the migration that the reviewed rule does not accept.

        Each kept row keeps its values in the columns it had, less the reviewed drops. Only a table
        with a reviewed row addition may gain rows, after its last row identifier. Raises
        ConfigurationChanged; returns the row counts before and after.
        """
        rule, result = before['rule'], {}
        changed = ConfigurationChanged
        for table in self.tables:
            old = before['tables'][table]
            if table in rule['dropped_tables']:
                self.require(self.sql("SELECT to_regclass('public." + table + "') IS NULL").strip() == 't',
                             'A reviewed table drop did not apply.', changed)
                result[table] = {'before': old['count'], 'after': None}
                continue
            live = set(self.columns(table))
            self.require(not live & set(rule['dropped_columns'].get(table, ())),
                         'A reviewed column drop did not apply.', changed)
            self.require(set(old['columns']) <= live,
                         f'Company configuration in {table} lost a column during migration.', changed)
            kept = self.fingerprint(table, old['columns'], old.get('last_id'))
            count = int(self.sql('SELECT count(*) FROM ' + table).strip()) if 'last_id' in old else kept[0]
            self.require(kept == (old['count'], old['digest']) and count >= old['count'],
                         f'Company configuration in {table} changed during migration.', changed)
            result[table] = {'before': old['count'], 'after': count}
        for name, query in self.invariants.items():
            self.require(self.sql(query).strip() == '0',
                         'The migrated configuration breaks an invariant: ' + name + '.', changed)
        return result


# The step names every upgrade adapter records. An adapter records the steps it
# performs, in this order; the phases close an operation. These are the steps of the open upgrade
# (scripts/dezk_open_upgrade.py); the install upgrade of a launch service records more (docs/editions.md).
STEPS = ('preflight', 'stop', 'capture', 'migrate', 'grants', 'start', 'release-skills')
PHASES = ('activate', 'rollback')
OUTCOMES = ('succeeded', 'failed')


class Journal:
    """Append-only JSON lines, one row per step with its exact outcome, fsynced before return."""
    # The step and phase names that this journal records; the install upgrade of a launch service gives its own.
    NAMES = STEPS + PHASES

    def __init__(self, path, *, echo=False, output=print):
        self.path = Path(path)
        self.echo = echo
        self.output = output

    def record(self, step, outcome, **detail):
        import json
        import os
        import time
        if step not in self.NAMES or outcome not in OUTCOMES or {'time', 'step', 'outcome'} & set(detail):
            raise StepRefused('Unknown upgrade journal step or outcome.')
        row = dict(time=round(time.time(), 3), step=step, outcome=outcome, **detail)
        with self.path.open('a') as stream:
            stream.write(json.dumps(row, sort_keys=True) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        if self.echo:
            self.output(f"[{time.strftime('%H:%M:%S')}] {step}: {outcome}" + (f' {detail}' if detail else ''), flush=True)
        return row

    def rows(self):
        import json
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]


def restore_fresh(*, database, scratch, kept, client, dump_path, refuse=StepRefused):
    """Restore a capture into a fresh database and swap it in for ``database``.

    ``pg_restore --clean`` over the real database leaves objects that the capture does not hold,
    such as a table that a refused migration created. Here the capture is restored into
    ``scratch``, made with the real database's owner, access list and database-level settings;
    then the real database is renamed to ``kept`` (left for inspection, not dropped) and
    ``scratch`` takes its name. ``client(tool, *arguments, stdin=None)`` runs one PostgreSQL
    client tool as the environment's operator connection and returns the completed process.
    The service must be stopped. A failure before the swap leaves the real
    database unchanged and drops the scratch database.
    Each caller gives a ``scratch`` name of its own operation. A database that already has the ``scratch`` or the
    ``kept`` name refuses the restore, and the call drops only the scratch database that it created
    (Community hardening B6).
    """
    import re
    names = (database, scratch, kept)
    if not all(re.fullmatch('[a-z0-9_]{1,63}', name) for name in names) or len(set(names)) != 3:
        raise refuse('The restore database names are invalid.')

    def run(failure, tool, *arguments, stdin=None):
        result = client(tool, *arguments, stdin=stdin)
        if result.returncode != 0:
            message = result.stderr.decode('utf-8', 'replace') if isinstance(result.stderr, bytes) else str(result.stderr)
            raise refuse(failure + ': ' + message.strip()[-300:])
        out = result.stdout
        return out.decode().strip() if isinstance(out, bytes) else (out or '').strip()

    def sql(failure, statement):
        return run(failure, 'psql', '-d', 'postgres', '-qAtX', '-v', 'ON_ERROR_STOP=1', '-c', statement)
    for name in (kept, scratch):
        if sql('The restore database names are unavailable',
               f"SELECT count(*) FROM pg_database WHERE datname = '{name}'") != '0':
            raise refuse(f'The database {name} already exists. The restore does not remove a database that it did not create.')
    owner = sql('The database owner is unavailable',
                f"SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = '{database}'")
    # createdb refuses a name that exists, so a database that another session makes after the check is not dropped.
    run('The restore database could not be created', 'createdb', '-O', owner, scratch)
    swapped = False
    try:
        sql('The restore database access list and settings could not be copied',
            f"UPDATE pg_database SET datacl = (SELECT datacl FROM pg_database WHERE datname = '{database}') "
            f"WHERE datname = '{scratch}'; "
            f"INSERT INTO pg_db_role_setting (setdatabase, setrole, setconfig) "
            f"SELECT (SELECT oid FROM pg_database WHERE datname = '{scratch}'), setrole, setconfig "
            f"FROM pg_db_role_setting WHERE setdatabase = (SELECT oid FROM pg_database WHERE datname = '{database}')")
        with open(dump_path, 'rb') as source:
            run('The capture could not be restored', 'pg_restore', '--exit-on-error', '-d', scratch, stdin=source)
        sql('Sessions on the database could not be ended',
            f"SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE datname = '{database}' "
            f"AND pid <> pg_backend_pid()")
        sql('The database could not be set aside', f'ALTER DATABASE {database} RENAME TO {kept}')
        swapped = True
        sql('The restored database could not take the name', f'ALTER DATABASE {scratch} RENAME TO {database}')
    except BaseException:
        if swapped:
            # Put the real database back under its name before reporting the failure.
            client('psql', '-d', 'postgres', '-qAtX', '-c', f'ALTER DATABASE {kept} RENAME TO {database}')
        client('dropdb', scratch)  # The database that this call created.
        raise
    return kept



def stop_service(unit, *, run, active, before=(), refuse=StepRefused):
    """Stop the units in ``before``, then ``unit``, and clear the failed state of ``unit``.

    ``run(argv, timeout)`` runs one command and returns the completed process.
    ``active()`` tells if ``unit`` still runs; then the stop refuses.
    """
    for name in (*before, unit):
        result = run(['systemctl', 'stop', name], timeout=360)
        if result.returncode != 0:
            raise refuse(f'systemctl stop {name} failed: ' + _tail(result))
    run(['systemctl', 'reset-failed', unit], timeout=10)
    if active():
        raise refuse('The service did not stop.')


def require_capture_space(*, capture, data, size, require=None, copy='rollback copy', refuse=StepRefused):
    """Before the stop, the capture and a second copy of the databases must fit with the volume reserve.

    The capture goes to the ``capture`` folder; the second copy (``copy``) is restored into the database volume,
    the ``data`` folder. Each is at most ``size`` bytes. When both folders are on one filesystem, that filesystem
    must hold two copies. ``require`` is ``workspaces.volume_space.require`` or a test double of it.
    """
    from workspaces.volume_space import SpaceRefused, require as volume_require
    require = require or volume_require
    capture, data = Path(capture), Path(data)
    try:
        if data.stat().st_dev == capture.stat().st_dev:
            require(capture, 2 * size, f'The database capture and {copy}')
        else:
            require(capture, size, 'The database capture')
            require(data, size, f'The {copy} of the databases')
    except SpaceRefused as error:
        raise refuse(str(error)) from None


def capture_databases(*, root, dumps, dump, state, run, run_record=None, markers, copies=(), refuse=StepRefused):
    """Capture the databases and the state that goes with them, and put all of it on disk before a migration.

    ``dumps`` maps each database to its capture file in ``root``.
    ``dump(database, stream)`` writes one database to ``stream`` and returns the completed process.
    ``run_record`` is the copy of the run record ``pins/run.json`` of ``state``; a pending revision refuses.
    ``markers`` is the folder for the selection markers, and ``copies`` are more ``(source, target)`` files.
    ``run(argv, timeout)`` runs one command and returns the completed process.
    The last step syncs the filesystem of ``root``, so a power loss after the stop still leaves a whole capture.
    The result gives the size and the SHA-256 digest of each capture file and the number of markers.
    """
    import hashlib
    import os
    import shutil
    root, state = Path(root), Path(state)
    record = state / 'pins/run.json'
    if run_record is not None and record.with_name('run.json.new').exists():
        raise refuse('The run record has a pending revision; the capture is not consistent.')
    sizes, digests = {}, {}
    for database, path in dumps.items():
        path = Path(path)
        with path.open('wb') as stream:
            path.chmod(0o600)
            result = dump(database, stream)
            if result.returncode != 0:
                raise refuse('The database capture failed: ' + _tail(result))
            stream.flush()
            os.fsync(stream.fileno())
        with path.open('rb') as stream:  # A large capture is hashed in parts, not read into memory.
            digests[database] = hashlib.file_digest(stream, 'sha256').hexdigest()
        sizes[database] = path.stat().st_size
    if run_record is not None and record.exists():
        shutil.copy2(record, run_record)
    kept = keep_selection_markers(state, markers)
    for source, target in copies:
        shutil.copy2(source, target)
    # All capture files and their folder entries are in the new operation folder on one filesystem.
    synced = run(['/usr/bin/sync', '--file-system', str(root)], timeout=3600)
    if synced.returncode != 0:
        raise refuse('The database capture could not be synced: ' + _tail(synced))
    return {'bytes': sizes, 'sha256': digests, 'markers': len(kept)}


def restore_databases(*, dumps, scratch, kept, client, refuse=StepRefused):
    """Restore each capture of ``dumps`` with ``restore_fresh``; return the names of the replaced databases.

    ``scratch`` and ``kept`` are the name suffixes of this operation, for example ``restore_<stamp>``.
    """
    return [restore_fresh(database=database, scratch=f'{database}_{scratch}', kept=f'{database}_{kept}',
                          client=client, dump_path=path, refuse=refuse) for database, path in dumps.items()]


def verify_capture(*, dumps, sha256, markers=None, refuse=StepRefused):
    """Check that a capture is whole before a rollback restores any part of it.

    Each capture file of ``dumps`` must exist and have the digest that ``sha256`` recorded for its database.
    When ``markers`` is given, the manifest of the kept selection markers and each copy that it names must exist.
    So a missing or changed capture refuses before the first database is replaced.
    """
    import hashlib
    for database, path in dumps.items():
        path = Path(path)
        if not path.is_file():
            raise refuse(f'The capture of {database} is missing: {path}.')
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != sha256.get(database):
                raise refuse(f'The capture of {database} changed after the capture step: {path}.')
    if markers is not None:
        import json
        manifest = Path(markers) / 'manifest.json'
        if not manifest.is_file():
            raise refuse(f'The capture has no manifest of selection markers: {markers}.')
        for relative, entry in json.loads(manifest.read_text()).items():
            if not (Path(markers) / entry['copy']).is_file():
                raise refuse(f'The capture has no copy of selection marker {relative}: {markers}.')


def restore_run_state(state, *, run_record, markers, required=False, markers_optional=False, refuse=StepRefused):
    """Put back the run record and the selection markers that a capture kept, each with an atomic replace.

    The restored run record keeps the owner of the record that it replaces.
    A missing run record copy refuses only if ``required``.
    A missing manifest of selection markers refuses, except when ``markers_optional`` names a capture format that
    kept no markers (a capture of an earlier release); then the result is False.
    """
    import os
    import shutil
    state, run_record, markers = Path(state), Path(run_record), Path(markers)
    record = state / 'pins/run.json'
    if run_record.exists():
        record.with_name('run.json.new').unlink(missing_ok=True)
        staged = record.with_name('run.json.restore')
        staged.unlink(missing_ok=True)
        shutil.copy2(run_record, staged)
        if record.exists() and os.geteuid() == 0:
            status = record.stat()
            os.chown(staged, status.st_uid, status.st_gid)
        with staged.open('rb') as stream:
            os.fsync(stream.fileno())
        os.replace(staged, record)
        _sync_folder(record.parent)
    elif required:
        raise refuse('This operation kept no run record; restore it by hand before a start.')
    if not (markers / 'manifest.json').exists():
        if markers_optional:
            return False
        raise refuse(f'The capture has no manifest of selection markers: {markers}.')
    restore_selection_markers(state, markers, refuse=refuse)
    return True


def _tail(result, limit=300):
    message = result.stderr.decode('utf-8', 'replace') if isinstance(result.stderr, bytes) else str(result.stderr or '')
    return message.strip()[-limit:]


def _sync_folder(path):
    import os
    descriptor = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)

# A release start rewrites some state-root selection markers forward (the controller and
# repair-audit markers) and can create new ones. A rollback restores the database, so it must also
# put back the markers that went with it; otherwise the previous release refuses its start.
SELECTION_MARKER_SUFFIXES = ('postgresql-selected', 'postgresql-selected.json', 'repair-selected')
SELECTION_MARKER_DEPTH = 3


def selection_markers(state):
    """The selection markers of a state root, as relative paths, without following links."""
    import os
    state = Path(state)
    found = []
    for directory, folders, files in os.walk(state):
        depth = len(Path(directory).relative_to(state).parts)
        if depth >= SELECTION_MARKER_DEPTH:
            folders[:] = []
            continue
        found += [str((Path(directory) / name).relative_to(state)) for name in files
                  if name.endswith(SELECTION_MARKER_SUFFIXES) and not (Path(directory) / name).is_symlink()]
    return sorted(found)


def keep_selection_markers(state, into):
    """Copy each selection marker with its owner and mode into ``into``; return the manifest."""
    import json, os
    into = Path(into)
    into.mkdir(mode=0o700, exist_ok=True)
    manifest = {}
    for relative in selection_markers(state):
        source = Path(state) / relative
        status = source.lstat()
        name = f'{len(manifest):03d}'
        (into / name).write_bytes(source.read_bytes())
        os.chmod(into / name, 0o600)
        manifest[relative] = {'copy': name, 'uid': status.st_uid, 'gid': status.st_gid, 'mode': status.st_mode & 0o7777}
    (into / 'manifest.json').write_text(json.dumps(manifest, sort_keys=True))
    os.chmod(into / 'manifest.json', 0o600)
    return manifest


def restore_selection_markers(state, kept, *, refuse=StepRefused):
    """Put back exactly the kept markers: each kept one with its bytes, owner and mode, and remove
    a marker that the newer release created. Each write is an atomic replace."""
    import json, os
    state, kept = Path(state), Path(kept)
    manifest = json.loads((kept / 'manifest.json').read_text())
    for relative in selection_markers(state):
        if relative not in manifest:
            (state / relative).unlink()
    for relative, entry in manifest.items():
        target = state / relative
        if not target.parent.is_dir() or target.parent.is_symlink():
            raise refuse(f'The folder of selection marker {relative} is missing.')
        staged = target.with_name(target.name + '.restore')
        staged.unlink(missing_ok=True)
        staged.write_bytes((kept / entry['copy']).read_bytes())
        if os.geteuid() == 0:
            os.chown(staged, entry['uid'], entry['gid'])
        os.chmod(staged, entry['mode'])
        os.replace(staged, target)
    return sorted(manifest)


def __getattr__(name):
    """A former name of this module that the ``upgrade_steps`` part gives now (docs/editions.md). Earlier releases
    import these names from here; without the part there is none."""
    if not name.startswith('_'):
        try:
            from workspaces.extensions import launch_part
        except ImportError:  # A caller without the repository on its path reaches no launch service.
            raise AttributeError(f'module {__name__!r} has no attribute {name!r}') from None
        steps = launch_part('upgrade_steps')
        if steps is not None and name in steps().FORMER_NAMES:
            return getattr(steps(), name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
