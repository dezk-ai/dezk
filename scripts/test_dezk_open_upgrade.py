"""The Community Edition upgrade: scripts/dezk_open_upgrade.py, scripts/upgrade_steps.py and the upgrade and rerun
steps of scripts/dezk_community_install.sh (an internal issue moved these tests from control_plane/test_database_profile.py)."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from unittest.mock import patch

from django.test import SimpleTestCase

SCRIPTS = Path(__file__).resolve().parent
# The release-skills traceback of Community round 14; the last 300 characters start inside a frame line.
NOT_FOUND = "FileNotFoundError: [Errno 2] No such file or directory: '/var/lib/dezk/state/skills/seeds'"
TRACEBACK = ('Traceback (most recent call last):\n' + ''.join(
    f'  File "/usr/lib/python3.14/pathlib/__init__.py", line {836 + n}, in iterdir\n    with os.scandir(root) as it:\n'
    for n in range(6)) + NOT_FOUND + '\n')


def shell_function(text, name):
    """One shell function of a script, with its closing line."""
    return text[text.index(f'{name}() {{'):text.index('\n}\n', text.index(f'{name}() {{')) + 3]


class CommunityUpgradeTests(SimpleTestCase):
    """The Community Edition upgrade (scripts/dezk_open_upgrade.py, scripts/upgrade_steps.py) and the upgrade and rerun
    steps of its installer (scripts/dezk_community_install.sh). Each host and database command is a fake: these tests
    change no database, service or host file. The public tree holds them (Community hardening X2)."""

    def _ready_cases(self, root):
        this_run = root / 'runs/x'
        this_run.mkdir(parents=True, exist_ok=True)
        access = this_run / 'interactive.json'
        modern = f'Dezk is ready. Run root: {this_run}'
        cases = ((modern, True, True), ('unrelated\n' + modern + '\nmore output', True, True),
                 (modern + '0', False, False), ('Dezk is ready. Run root: /other', False, False),
                 ('diagnostic: ' + modern, False, False), (modern + ' trailing text', False, False),
                 ('Dezk is ready', False, False), ('previous: Dezk is ready.', False, False),
                 ('Dezk is ready.\nother output', False, True), ('Chat demo is ready.', False, False))
        return this_run, access, modern, cases

    def _upgrade_world(self):
        import contextlib
        import hashlib
        import io
        import json
        import shutil
        import signal
        import sys
        from types import SimpleNamespace
        self.enterContext(patch.object(sys, 'path', [str(SCRIPTS), *sys.path]))
        from scripts import upgrade_steps
        from scripts.upgrade_steps import StepRefused, restore_fresh
        from scripts import dezk_open_upgrade as community
        # docs/editions.md: the faked upgrades below write each open step and phase, and only those.
        written, record_row = set(), community.Journal.record

        def written_row(journal, step, outcome, **detail):
            written.add(step)
            return record_row(journal, step, outcome, **detail)
        self.enterContext(patch.object(community.Journal, 'record', written_row))
        from workspaces.volume_space import SpaceRefused
        root = Path(self.enterContext(TemporaryDirectory()))
        for commit in ('a' * 40, 'b' * 40):
            (root / commit / 'source/.venv/bin').mkdir(parents=True)
            (root / commit / 'source/.venv/bin/python').touch()
            (root / commit / '.ready').write_text(commit[0] * 64 + '\n')
        state = root / 'state'
        (state / 'profiles').mkdir(parents=True)
        (state / 'pins').mkdir()
        identity = str(uuid4())
        control = {'database': 'dezk_community', 'user': 'runtime_x', 'port': 55432,
                   'host': '127.0.0.1', 'database_identity': identity}
        from workspaces import runtime_postgresql_primitives as primitives, runtime_postgresql_profile as profiles
        from scripts.connector_database_launcher import SELECTION_MARKERS
        from dezk_open import open_start_arguments
        from workspaces.firecracker import ProviderDenied
        from workspaces.network_observation_selection import canonical
        from workspaces.web_search_cap_selection import FIELDS as connector_fields
        service_uid = os.getuid() or 50231
        private = primitives._private
        def fixture_private(info, *, directory=False, owner_uid=0):
            self.assertIn(owner_uid, (0, service_uid))
            return private(info, directory=directory, owner_uid=os.getuid())
        self.enterContext(patch.object(primitives, '_private', fixture_private))
        self.enterContext(patch.object(profiles, '_private', fixture_private))
        self.enterContext(patch.object(profiles, '_ca', side_effect=str))
        self.enterContext(patch('os.geteuid', return_value=0))
        connectors = state / 'connector'
        connectors.mkdir()
        connector_ids = {name: (str(uuid4()), str(uuid4())) for name in SELECTION_MARKERS}

        def write_record(path, value):
            path.write_bytes(canonical(value))
            path.chmod(0o600)

        def connector_pins():
            for provider, marker in SELECTION_MARKERS.items():
                identity, store = connector_ids[provider]
                budget = root / 'budgets' / f'{identity}-{store}-1'
                budget.mkdir(mode=0o700, parents=True, exist_ok=True)
                slots = [budget / str(slot) for slot in range(2)]
                for slot in slots:
                    slot.touch(mode=0o600)
                path = state / 'profiles' / f'connector-{provider}.json'
                document = dict(schema=1, service='connector-call-log', schema_version=2,
                                database='dezk_community', user=provider.replace('-', '_') + '_role',
                                host='127.0.0.1', port=55432, password=provider * 12, sslrootcert=str(root / 'ca'),
                                database_identity=identity, store=store, epoch=1, budget_directory=str(budget))
                write_record(path, document)
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                selected = {key: document[key] for key in connector_fields}
                binding = dict(selected, budget_directory=str(budget),
                               budget_identity=[[p.stat().st_dev, p.stat().st_ino] for p in [budget, *slots]])
                write_record(state / 'pins' / f'connector-{provider}-launch.json',
                             dict(schema=1, service='connector-call-log', provider=provider, operator='test',
                                  runtime_profile=str(path), profile_sha256=digest, binding=binding))
                state_paths = dict(quota=str(connectors / ('quota-mcp.db' if provider == 'mcp' else 'web-search-cap.db')),
                                   call_log=str(connectors / f'connector-calls-{provider}.db'))
                if provider == 'mcp':
                    state_paths['operations'] = str(connectors / 'mcp-write-approvals/mcp-writes.db')
                    marker_fields = dict(service='connector-bookkeeping', provider=provider, paths=state_paths)
                else:
                    marker_fields = dict(service=provider, **state_paths)
                write_record(connectors / marker, dict(schema=1, service_uid=service_uid, profile_sha256=digest,
                                                       binding=selected, **marker_fields))

        def world(**changes):
            """The state root's selected profiles and pins; B7 reads only these. `changes` breaks one of them."""
            shutil.rmtree(state / 'profiles'); shutil.rmtree(state / 'pins')
            (state / 'profiles').mkdir(); (state / 'pins').mkdir()
            controller = {'database': 'dezk_community', 'user': 'controller_x', 'port': 55432, 'host': '127.0.0.1'}
            for name, document, pin in (('control-plane', control, 'control-plane-baseline.json'),
                                        ('controller-admission', controller, 'controller-admission-launch.json')):
                path = state / 'profiles' / f'{name}.json'
                (state / 'pins' / pin).write_text(json.dumps({
                    'schema': 1, 'service': name, 'runtime_profile': str(path),
                    'profile_sha256': hashlib.sha256(json.dumps(document).encode()).hexdigest()}))
            (state / 'profiles/control-plane.json').write_text(json.dumps({**control, **changes.get('control', {})}))
            if changes.get('controller', '') is not None:
                (state / 'profiles/controller-admission.json').write_text(changes.get('controller') or json.dumps(controller))
            connector_pins()
            if changes.get('connector'):
                connector = state / 'profiles/connector-mcp.json'
                connector.write_text(json.dumps({'database': 'dezk_other', 'user': 'connector_x', 'port': 55432, 'host': '127.0.0.1'}))
            # The former upgrade added each profile of the folder with the same port.
            (state / 'profiles/stray.json').write_text(json.dumps({'database': 'someone_else', 'user': 'x', 'port': 55432}))
            (state / 'profiles/broken.json').write_text('{')
            (state / 'world.postgresql-selected').write_text('previous selection')
            (state / 'pins/control-plane-database.json').write_text(json.dumps(
                {'schema': 1, 'backend': 'postgresql', 'database': 'dezk_community', 'database_identity': identity}))
        config = root / 'community.env'
        before = (f'DEZK_RELEASE={root}/{"a" * 40}/source\nDEZK_RUN_PARENT=/var/lib/dezk/run\n'
                  f'DEZK_OPTIONS="--state-root {state} --desktop-artifacts {root}/{"a" * 40}/artifacts --port 18443"\n')
        host, kept, run_root = root / 'host', root / 'kept', root / 'run-root'
        steps, broken, live, at_start, starts = [], set(), {}, [], iter(range(1000))

        def run(argv, **_):
            text = ' '.join(map(str, argv))
            step = str(argv[-1]) if argv[-1] in ('plan', 'grant') else next((word for word in (
                'pg_dump', 'classify_release_migrations', ' migrate --noinput', 'grant-runtime', 'check-staged',
                'release-skills') if word in text), None)
            if argv[0] == 'systemctl' and argv[1] in ('start', 'stop', 'daemon-reload', 'enable', 'disable'):
                step = ' '.join(argv[:2]) + ('' if argv[-1] in (community.UNIT, 'daemon-reload') else ' ' + argv[-1])
                if '--now' in argv:
                    self.assertTrue(live.get('activated'))
            if step == 'pg_dump':
                _.get('stdout').write(b'captured database')
                live['dump_file'] = os.fstat(_['stdout'].fileno())
            if argv[0] == '/usr/bin/sync':
                step = 'persist capture'
                folder = Path(argv[-1])
                self.assertEqual(argv[1], '--file-system')
                self.assertEqual((folder / 'dezk_community.dump').read_bytes(), b'captured database')
                self.assertTrue((folder / 'run.json').is_file())
                self.assertEqual((folder / 'community.env').read_text(), before)
                markers = json.loads((folder / 'markers/manifest.json').read_text())
                self.assertEqual((folder / 'markers' / markers['world.postgresql-selected']['copy']).read_text(), 'previous selection')
            if step:
                steps.append(step.strip())
            if step == 'persist capture':
                live['capture'] = folder
            if step == ' migrate --noinput':
                (state / 'pins/run.json').write_text('{"run": "migrated"}')
                # A capture that changes after the capture step: its marker manifest is lost, or a dump changes.
                if 'lost markers' in broken:
                    (live['capture'] / 'markers/manifest.json').unlink()
                if 'lost marker copy' in broken:
                    kept_markers = json.loads((live['capture'] / 'markers/manifest.json').read_text())
                    (live['capture'] / 'markers' / kept_markers['world.postgresql-selected']['copy']).unlink()
                if 'changed dump' in broken:
                    with (live['capture'] / 'dezk_community.dump').open('ab') as stream:
                        stream.write(b'changed')
            if step in live.get('signals', {}):  # X1: a stop signal arrives during this step
                os.kill(os.getpid(), live['signals'].pop(step))
                if step == 'pg_dump':
                    steps.append('pg_dump returned')
            if step == 'systemctl start':
                # The start script writes the run root of the start. The previous release prints the former ready
                # line, so its run root holds the access file (S4).
                run = root / 'runs' / str(next(starts))
                run.mkdir(parents=True)
                run_root.write_text(f'{run}\n')
                if 'b' * 40 not in config.read_text():
                    (run / 'interactive.json').touch()
                at_start.append(sorted((path.name, path.read_text()) for path in host.iterdir()))
            out = {'classify_release_migrations': json.dumps({'format': 'agent-platform.release-migration-class.v1',
                                                              'dropped_rows': [], 'added_rows': []}),
                   'plan': '[]', 'grant': '[]', 'grant-runtime': '{"granted": 0, "role": "runtime_x"}',
                   'release-skills': '{"kept": 3, "left_out": [], "published": ["agent-todo"]}'}.get(step, '')
            if 'journalctl' in text:
                self.assertIn('_UID=0', argv)
                out = (f'Dezk is ready. Run root: {run_root.read_text().strip()}' if 'b' * 40 in config.read_text()
                       else 'Dezk is ready.')
            elif 'ActiveState' in text:
                out = 'ActiveState=active\nNRestarts=0' if steps[-1] == 'systemctl start' else 'ActiveState=inactive\nNRestarts=0'
            elif community.IDENTITY_SQL in text:
                out = live.get('identity', identity)
            elif 'pg_database_size' in text:
                out = '1048576'
            elif 'data_directory' in text:
                out = str(root)
            binary = 'runuser' in text
            # A failed release-skills prints a traceback; its last line is the reason.
            error = (TRACEBACK if step == 'release-skills' else 'refused')
            return SimpleNamespace(returncode=1 if step in broken else 0, stdout=out.encode() if binary else out,
                                   stderr=error.encode() if binary else error)
        guard = SimpleNamespace(configuration=lambda rule: {}, configuration_check=lambda value: {})
        original_record = community.Journal.record
        original_unlink = Path.unlink

        def unlink(path, *args, **kwargs):
            if live.get('activated') and path.name.startswith('.dezk-upgrade-'):
                if 'target removal' in broken:
                    raise OSError(5, 'temporary target removal failed')
                if 'target signal' in broken:
                    os.kill(os.getpid(), signal.SIGTERM)
            return original_unlink(path, *args, **kwargs)

        real_directory_sync = community.sync_directory
        def directory_sync(folder):
            journal = folder / 'journal.jsonl'
            if ('terminal directory sync' in broken and journal.is_file() and not (folder / 'pending').exists()
                    and ('activate', 'succeeded') in [(r['step'], r['outcome']) for r in community.Journal(journal).rows()]):
                raise OSError(5, 'terminal directory sync failed')
            return real_directory_sync(folder)

        def fsync(fd):
            if 'dump writeback' in broken and 'dump_file' in live and os.path.samestat(os.fstat(fd), live['dump_file']):
                raise OSError(28, 'No space left on device')
            os.fstat(fd)  # a real descriptor; the disk sync itself is not observable here and cost most of the time
        self.enterContext(patch('os.fsync', side_effect=fsync))

        def journal(self, step, outcome, **detail):
            if outcome == 'failed' and 'journal' in broken:  # B11: the journal volume is full
                raise OSError(28, 'No space left on device')
            if (step, outcome) == ('activate', 'succeeded') and 'activation journal' in broken:
                raise OSError(28, 'No space left on device')
            result = original_record(self, step, outcome, **detail)
            if (step, outcome) == ('activate', 'succeeded'):
                live['activated'] = True
            if (step, outcome) == ('activate', 'succeeded') and 'commit signal' in broken:
                os.kill(os.getpid(), signal.SIGTERM)
            return result

        ticks = iter(range(1_800_000_000, 1_900_000_000, 10))  # A new operation folder name for each upgrade.

        def upgrade(name, **options):
            return community.Upgrade(source=root / ('b' * 40) / 'source', config=config, upgrades=root / ('upgrades-' + name),
                                     sleep=lambda _: None, now=lambda: next(ticks), lock=root / 'lock',
                                     postgres_home=root, host_files=kept, run_root=run_root,
                                     **{'space': lambda *_: None, 'run': run, **options})

        def execute(name, failing=(), *, console=None, new_timer=False, **options):
            """One upgrade with the host files that the installer kept: the previous start script, and no timer."""
            shutil.rmtree(host, ignore_errors=True); shutil.rmtree(kept, ignore_errors=True)
            host.mkdir(); kept.mkdir()
            (host / 'start').write_text('new start\n'); (host / 'expiry.timer').write_text('new timer\n')
            (kept / '0').write_text('previous start\n')
            timer_state = 'absent\tinactive' if new_timer else 'absent'
            (kept / 'manifest').write_text(f'unit\tdezk-community.service\tenabled\nunit\tdezk-community-expiry.timer\t{timer_state}\n'
                                           + (f'unit\tdezk-community-pg-cert-renew.timer\t{timer_state}\n' if new_timer else '')
                                           + f'file\t{host}/start\t0\nabsent\t{host}/expiry.timer\n')
            config.write_text(before)
            live.pop('activated', None)
            (state / 'pins/run.json').write_text('{"run": "before"}')
            steps.clear(); broken.clear(); broken.update(failing); at_start.clear()
            item = upgrade(name, **options)
            warning = io.StringIO()
            with patch('os.geteuid', return_value=0), patch('shutil.chown'), \
                    patch('os.fsync', side_effect=fsync), patch.object(Path, 'unlink', unlink), \
                    patch.object(community, 'sync_directory', directory_sync), \
                    patch.object(community, 'ConfigurationGuard', return_value=guard), \
                    patch.object(community.Journal, 'record', journal), \
                    patch.object(sys.modules[community.restore_databases.__module__], 'restore_fresh', side_effect=lambda **kw: steps.append('restore') or kw['kept']), \
                    contextlib.redirect_stderr(warning), contextlib.redirect_stdout(console or io.StringIO()):
                status = item.execute()
            rows = [(row['step'], row['outcome']) for row in community.Journal(item.root / 'journal.jsonl').rows()]
            return item, status, rows, warning.getvalue()
        world()
        put_back = ['systemctl disable dezk-community-expiry.timer', 'systemctl stop dezk-community-expiry.timer',
                    'systemctl daemon-reload', 'systemctl enable']
        previous_files = [('start', 'previous start\n')]
        checks = ['check-staged', 'check-staged']
        installer = (SCRIPTS / 'dezk_community_install.sh').read_text()
        tools = root / 'tools'
        return SimpleNamespace(
            upgrade_steps=upgrade_steps, StepRefused=StepRefused, restore_fresh=restore_fresh,
            community=community, written=written, SpaceRefused=SpaceRefused, root=root, state=state,
            identity=identity, control=control, SELECTION_MARKERS=SELECTION_MARKERS,
            open_start_arguments=open_start_arguments, ProviderDenied=ProviderDenied,
            canonical=canonical, connectors=connectors, write_record=write_record,
            config=config, before=before, host=host, kept=kept, run_root=run_root,
            live=live, steps=steps, broken=broken, at_start=at_start, upgrade=upgrade,
            execute=execute, world=world, put_back=put_back, previous_files=previous_files,
            checks=checks, installer=installer, tools=tools, guard=guard,
        )

    def test_restore_fresh_and_upgrade_lifecycle(self):
        import hashlib
        import re
        import signal
        import sys
        from types import SimpleNamespace
        self.enterContext(patch.object(sys, 'path', [str(SCRIPTS), *sys.path]))
        from scripts import upgrade_steps
        from scripts.upgrade_steps import StepRefused, restore_fresh
        # docs/editions.md: the open journal refuses a step that is not an open step.
        with self.assertRaisesRegex(StepRefused, 'Unknown upgrade journal step'):
            upgrade_steps.Journal(Path(self.enterContext(TemporaryDirectory())) / 'journal.jsonl').record('rehearse', 'succeeded')
        calls, fail, existing = [], {}, set()

        def client(tool, *arguments, stdin=None):
            calls.append((tool, arguments[-1]))
            code = 1 if fail.get(tool) and fail[tool] in arguments[-1] else 0
            name = re.search("datname = '([a-z0-9_]+)'", arguments[-1])
            out = (b'1' if name and name[1] in existing else b'0') if 'count(*)' in arguments[-1] else b'owner_x'
            return SimpleNamespace(returncode=code, stdout=out, stderr=b'refused')
        dump = Path(self.enterContext(TemporaryDirectory())) / 'capture.dump'
        dump.write_bytes(b'dump')
        self.assertEqual(restore_fresh(database='cp', scratch='cp_restore', kept='cp_replaced', client=client,
                                       dump_path=dump), 'cp_replaced')
        renames = [statement for tool, statement in calls if tool == 'psql' and 'RENAME' in statement]
        self.assertEqual(renames, ['ALTER DATABASE cp RENAME TO cp_replaced', 'ALTER DATABASE cp_restore RENAME TO cp'])
        self.assertIn(('createdb', 'cp_restore'), calls)
        self.assertNotIn('dropdb', [tool for tool, _ in calls])
        for broken in ({'pg_restore': 'cp_restore'}, {'psql': 'cp_restore RENAME TO cp'}):
            calls.clear(); fail.clear(); fail.update(broken)
            with self.subTest(broken=broken), self.assertRaises(StepRefused):
                restore_fresh(database='cp', scratch='cp_restore', kept='cp_replaced', client=client, dump_path=dump)
            self.assertEqual(calls[-1], ('dropdb', 'cp_restore'))
            if 'psql' in broken:  # the real database got its name back
                self.assertIn(('psql', 'ALTER DATABASE cp_replaced RENAME TO cp'), calls)
        # Community hardening B6: a database that has the scratch or the kept name refuses the restore, and the restore
        # drops only the scratch database that it created: not one that createdb refused.
        for name, broken in (('cp_restore', {}), ('cp_replaced', {}), (None, {'createdb': 'cp_restore'})):
            calls.clear(); fail.clear(); fail.update(broken); existing.clear(); existing.add(name)
            with self.subTest(existing=name, broken=broken), self.assertRaisesRegex(
                    StepRefused, f'The database {name} already exists' if name else 'could not be created'):
                restore_fresh(database='cp', scratch='cp_restore', kept='cp_replaced', client=client, dump_path=dump)
            self.assertNotIn('dropdb', [tool for tool, _ in calls])
        w = self._upgrade_world()
        community, checks, put_back, previous_files = w.community, w.checks, w.put_back, w.previous_files
        config, before, execute, host, live, root, state, steps, at_start = (
            w.config, w.before, w.execute, w.host, w.live, w.root, w.state, w.steps, w.at_start)
        for failing in ((), (' migrate --noinput',), ('classify_release_migrations',), ('release-skills',),
                        ('check-staged',), (' migrate --noinput', 'journal'), ('SIGTERM',),
                        ('dump writeback',), ('persist capture',), (' migrate --noinput', 'lost markers'),
                        (' migrate --noinput', 'changed dump'), (' migrate --noinput', 'lost marker copy')):
            if 'SIGTERM' in failing:
                # X1: SIGTERM in the capture rolls back, and a SIGINT in the rollback does not stop it.
                live['signals'] = {'pg_dump': signal.SIGTERM, 'systemctl daemon-reload': signal.SIGINT}
            item, status, rows, warning = execute(''.join(failing).replace(' ', '-'), failing)
            with self.subTest(failing=failing):
                if failing == ('release-skills',):
                    # The release serves, but the upgrade says that its skills are not published, and how to
                    # publish them, and exits 3; it does not roll back.
                    self.assertEqual(status, community.EXIT_SKILLS_NOT_PUBLISHED)
                    self.assertEqual(rows[-2:], [('activate', 'succeeded'), ('release-skills', 'failed')])
                    self.assertIn(f'DEZK_RELEASE={root}/{"b" * 40}/source', config.read_text())
                    self.assertIn('WARNING: the release skills were not published: ' + NOT_FOUND + '\n', warning)
                    self.assertEqual(community.Journal(item.root / 'journal.jsonl').rows()[-1]['reason'], NOT_FOUND)
                    self.assertIn('scripts/dezk_open.py release-skills --state-root', warning)
                    continue
                if {'lost markers', 'changed dump', 'lost marker copy'} & set(failing):
                    # A capture that is not whole refuses the rollback before a database is restored or a release starts.
                    self.assertEqual((status, rows[-1]), (2, ('rollback', 'failed')), warning)
                    self.assertNotIn('restore', steps)
                    self.assertNotIn('systemctl start', steps)
                    self.assertEqual((state / 'pins/run.json').read_text(), '{"run": "migrated"}')
                    self.assertIn({'lost markers': 'has no manifest of selection markers', 'changed dump': 'changed after the capture step',
                                   'lost marker copy': 'has no copy of selection marker world.postgresql-selected'}[failing[1]], warning)
                    continue
                self.assertEqual(status, 1 if failing else 0, warning)
                self.assertNotIn('WARNING', warning)
                if not failing:
                    self.assertEqual((item.root / 'dezk_community.dump').stat().st_mode & 0o777, 0o600)
                    self.assertEqual(steps, [*checks, 'systemctl stop', 'pg_dump', 'persist capture', 'classify_release_migrations',
                                             'migrate --noinput', 'plan', 'plan', 'grant', 'grant-runtime',
                                             'systemctl start', 'release-skills'])
                    # After the activation the new release holds its platform skill seeds, as an install does.
                    self.assertEqual(rows[-2:], [('activate', 'succeeded'), ('release-skills', 'succeeded')])
                    self.assertIn(f'--desktop-artifacts {root}/{"b" * 40}/artifacts', config.read_text())
                    self.assertIn(f'DEZK_RELEASE={root}/{"b" * 40}/source', config.read_text())
                    # B7: only the databases of the selected profiles; S4: the ready line names this start's run root.
                    self.assertEqual(community.Journal(item.root / 'journal.jsonl').rows()[0]['databases'], ['dezk_community'])
                    # The capture row gives the digest of each capture file, as the install upgrade does.
                    capture = next(row for row in community.Journal(item.root / 'journal.jsonl').rows() if row['step'] == 'capture')
                    self.assertEqual(capture['sha256'], {'dezk_community': hashlib.sha256(b'captured database').hexdigest()})
                    self.assertEqual(sorted(path.name for path in host.iterdir()), ['expiry.timer', 'start'])
                    continue
                self.assertEqual(config.read_text(), before)
                self.assertEqual((state / 'pins/run.json').read_text(), '{"run": "before"}')
                # B5: the previous host files and their enablement are back, and systemd reloaded, before the start.
                self.assertEqual(sorted(path.name for path in host.iterdir()), ['start'])
                self.assertEqual(rows[-1], ('rollback', 'succeeded'))
                if failing == ('check-staged',):
                    # S7: a staged release that fails its check refuses in the preflight; the service never stopped.
                    self.assertEqual(steps, ['check-staged', *put_back])
                    self.assertEqual(rows, [('preflight', 'failed'), ('activate', 'failed'), ('rollback', 'succeeded')])
                    self.assertIn('The service was not stopped', warning)
                    continue
                self.assertEqual(at_start[-1], previous_files)
                self.assertEqual(steps[-len(put_back) - 1:], [*put_back, 'systemctl start'])
                if failing == ('classify_release_migrations',):
                    # S2: a review refusal only read, so no database is restored.
                    self.assertNotIn('restore', steps)
                    self.assertEqual(rows[-3:], [('migrate', 'failed'), ('activate', 'failed'), ('rollback', 'succeeded')])
                elif failing in (('dump writeback',), ('persist capture',)):
                    self.assertNotIn('classify_release_migrations', steps)
                    self.assertNotIn('migrate --noinput', steps)
                    self.assertNotIn('restore', steps)
                    self.assertNotIn(('capture', 'succeeded'), rows)
                    self.assertEqual(rows[-3:], [('capture', 'failed'), ('activate', 'failed'), ('rollback', 'succeeded')])
                    self.assertIn('The upgrade failed at capture', warning)
                elif failing == ('SIGTERM',):
                    self.assertEqual(steps[2:6], ['systemctl stop', 'pg_dump', 'pg_dump returned', 'systemctl stop'])
                    self.assertEqual(rows[-3:], [('capture', 'failed'), ('activate', 'failed'), ('rollback', 'succeeded')])
                    self.assertIn('The upgrade failed at capture: The upgrade received SIGTERM.', warning)
                    self.assertEqual(live['signals'], {})
                else:
                    self.assertEqual(steps[-8:], ['migrate --noinput', 'systemctl stop', 'restore', *put_back, 'systemctl start'])
                    if 'journal' in failing:
                        # B11: the failure rows could not be written; the rollback ran all the same and said so.
                        self.assertNotIn(('migrate', 'failed'), rows)
                        self.assertIn('The journal could not record migrate failed', warning)
                        self.assertIn('The previous release ' + 'a' * 40 + ' serves again', warning)
                    else:
                        self.assertEqual(rows[-3:], [('migrate', 'failed'), ('activate', 'failed'), ('rollback', 'succeeded')])
        self.assertEqual(w.written, set(upgrade_steps.STEPS + upgrade_steps.PHASES))

    def test_preflight_and_pins(self):
        import contextlib
        import fcntl
        import hashlib
        import io
        import json
        import sys
        from types import SimpleNamespace
        w = self._upgrade_world()
        community, upgrade_steps, SpaceRefused, ProviderDenied, guard = (
            w.community, w.upgrade_steps, w.SpaceRefused, w.ProviderDenied, w.guard)
        SELECTION_MARKERS, open_start_arguments, canonical = (
            w.SELECTION_MARKERS, w.open_start_arguments, w.canonical)
        config, before, execute, upgrade, world, write_record = (
            w.config, w.before, w.execute, w.upgrade, w.world, w.write_record)
        connectors, identity, kept, live, previous_files, put_back = (
            w.connectors, w.identity, w.kept, w.live, w.previous_files, w.put_back)
        root, run_root, state, steps, at_start, broken = (
            w.root, w.run_root, w.state, w.steps, w.at_start, w.broken)
        # B7, B11: each refusal of the preflight comes before the stop: a missing or malformed selected profile, a
        # connector profile that differs from its pin, another database or identity than the install pinned, and too
        # little space for the capture.
        def full(*_):
            raise SpaceRefused('The database capture needs 9.0 GiB and must leave 2.0 GiB free, but the volume has 1.0 GiB free.')
        def shared_space(path, needed, action):
            if needed > 1048576:
                raise SpaceRefused('The shared volume cannot hold both copies.')

        for case, changes, options, refusal in (
                ('no controller profile', {'controller': None}, {}, 'controller-admission.json is missing or malformed'),
                ('malformed controller profile', {'controller': '{"database": 1}'}, {}, 'controller-admission.json is malformed'),
                ('connector profile changed', {'connector': True}, {}, 'differs from its pin'),
                ('other pinned database', {'control': {'database': 'dezk_old'}}, {}, 'names another database than the install pinned'),
                ('other role', {'control': {'user': 'another_login'}}, {}, 'differs from its pin'),
                ('other controller database', {'controller': json.dumps(
                    {'database': 'other_database', 'user': 'controller_x', 'port': 55432, 'host': '127.0.0.1'})}, {}, 'differs from its pin'),
                ('same filesystem', {}, {'space': shared_space}, 'shared volume cannot hold both copies'),
                ('other identity', {'identity': str(uuid4())}, {}, 'has another identity than the install pinned'),
                ('no space', {}, {'space': full}, 'The database capture needs 9.0 GiB')):
            world(**{key: value for key, value in changes.items() if key != 'identity'})
            live['identity'] = changes.get('identity', identity)
            item, status, rows, warning = execute(case.replace(' ', '-'), **options)
            with self.subTest(case=case):
                self.assertEqual((status, rows[0]), (1, ('preflight', 'failed')), warning)
                self.assertIn(refusal, warning)
                self.assertEqual(steps, put_back)
        world()
        live.pop('identity')
        # The optional members may select a second local database. An edited profile is refused before it is used.
        inspect = upgrade('profile-pins')
        inspect.state = state
        for member, filename in (('browser-execution', 'browser-execution-database.json'),
                                 ('network-observation', 'network-observation-launch.json'), ('alert-notifier', 'alert-database.json')):
            world()
            profile = state / 'profiles' / f'{member}.json'
            value = {'database': 'dezk_service', 'user': 'service_role', 'host': '127.0.0.1', 'port': 55432}
            profile.write_text(json.dumps(value))
            digest = hashlib.sha256(profile.read_bytes()).hexdigest()
            receipt = {'fresh': {'profile_sha256': digest}}
            pin = ({'profile_path': str(profile), 'selection_sha256': hashlib.sha256(canonical(receipt)).hexdigest()}
                   if member == 'alert-notifier' else {'runtime_profile': str(profile), 'profile_sha256': digest})
            (state / 'pins' / filename).write_text(json.dumps({'service': member, **pin}))
            with self.subTest(profile=member), patch('workspaces.alert_selection.selection', return_value=receipt):
                inspect.select_databases()
                self.assertEqual(inspect.databases, ['dezk_community', 'dezk_service'])
                profile.write_text(json.dumps({**value, 'database': 'other_world'}))
                with self.assertRaisesRegex(community.UpgradeFailed, 'differs from its pin'):
                    inspect.select_databases()
        world()
        with self.subTest(case='activation journal is full'):
            item, status, rows, _ = execute('terminal-journal', ('activation journal',))
            self.assertEqual((status, rows[-1], config.read_text()), (1, ('rollback', 'succeeded'), before))
            self.assertEqual(at_start[-1], previous_files)
        for fault in ('terminal directory sync', 'commit signal', 'target signal', 'target removal'):
            with self.subTest(committed=fault):
                item, status, rows, warning = execute('committed-' + fault.replace(' ', '-'), (fault, 'journal'))
                self.assertIn(('activate', 'succeeded'), rows)
                self.assertNotIn('restore', steps)
                self.assertFalse(any(step == 'rollback' for step, _ in rows))
                self.assertIn(f'DEZK_RELEASE={root}/{"b" * 40}/source', config.read_text())
                self.assertEqual(status, 0 if fault == 'commit signal' else 4)
                if fault != 'commit signal':
                    self.assertIn('serves', warning)
                    self.assertEqual(community.unfinished_upgrade(item.upgrades), item.root)
        for timer_failure in (False, True):
            for timer_step in ('systemctl enable dezk-community-expiry.timer',
                               'systemctl enable dezk-community-pg-cert-renew.timer'):
                if not timer_failure and timer_step != 'systemctl enable dezk-community-expiry.timer':
                    continue
                with self.subTest(new_timer_failure=(timer_failure, timer_step)):
                    item, status, rows, _ = execute(f'new-timer-{timer_failure}-{timer_step.split()[-1]}',
                                                    (timer_step,) if timer_failure else (), new_timer=True)
                    self.assertIn(('activate', 'succeeded'), rows)
                    self.assertIn('systemctl enable dezk-community-expiry.timer', steps)
                    if not timer_failure or timer_step == 'systemctl enable dezk-community-pg-cert-renew.timer':
                        self.assertIn('systemctl enable dezk-community-pg-cert-renew.timer', steps)
                    self.assertNotIn('restore', steps)
                    self.assertEqual((status, (item.root / 'pending').exists()), (4 if timer_failure else 0, timer_failure))
                    self.assertEqual(community.unfinished_upgrade(item.upgrades), item.root if timer_failure else None)
        for fault in ('duplicate', 'unknown', 'missing', 'provider', 'extra-key', 'marker', 'marker-bytes', 'budget',
                      'flattened-budget', 'stale'):
            world()
            pin = state / 'pins/connector-mcp-launch.json'
            value = json.loads(pin.read_text())
            if fault in ('duplicate', 'unknown'):
                write_record(state / 'pins/connector-other-launch.json', value if fault == 'duplicate' else
                             {**value, 'provider': 'other'})
            elif fault == 'missing':
                pin.unlink()
            elif fault == 'marker':
                (connectors / SELECTION_MARKERS['mcp']).unlink()
            elif fault == 'marker-bytes':
                path = connectors / SELECTION_MARKERS['mcp']
                path.write_bytes(path.read_bytes() + b'\n')
            elif fault == 'provider':
                write_record(pin, {**value, 'provider': 'web-search'})
            elif fault == 'extra-key':
                write_record(pin, {**value, 'another_selection': True})
            elif fault in ('budget', 'flattened-budget'):
                identity_pairs = value['binding']['budget_identity']
                if fault == 'budget':
                    identity_pairs[0][1] += 1
                else:
                    value['binding']['budget_identity'] = [inode for _, inode in identity_pairs]
                write_record(pin, value)
            else:
                path = Path(value['runtime_profile'])
                write_record(path, {**json.loads(path.read_text()), 'database': 'another_install'})
                value['binding']['database'] = 'another_install'
                write_record(pin, {**value, 'profile_sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
            with self.subTest(connector=fault):
                with self.assertRaises(ProviderDenied):
                    open_start_arguments(SimpleNamespace(), state)
                item, status, rows, warning = execute('damaged-connector-' + fault)
                self.assertEqual((status, rows[0]), (1, ('preflight', 'failed')), warning)
                self.assertEqual(steps, put_back)
        world()
        selection = open_start_arguments(SimpleNamespace(), state).connector_databases
        self.assertEqual(set(selection.providers), {'mcp', 'web-search'})
        self.assertEqual({entry['binding']['database'] for entry in selection.providers.values()}, {'dezk_community'})
        with self.subTest(case='stdout closes after activation is durable'):
            class ClosedTerminal(io.StringIO):
                def write(self, line):
                    if 'activate: succeeded' in line:
                        raise BrokenPipeError
                    return super().write(line)
            item, status, rows, _ = execute('closed-console', console=ClosedTerminal())
            self.assertEqual((status, rows[-2], (item.root / 'pending').exists()), (0, ('activate', 'succeeded'), False))
        for timer in ('dezk-community-expiry.timer', 'dezk-community-pg-cert-renew.timer'):
            for enabled in ('enabled', 'disabled'):
                for active in ('active', 'inactive'):
                    (kept / 'manifest').write_text(f'unit\t{timer}\t{enabled}\t{active}\n')
                    actions = []
                    def systemctl(argv, actions=actions, **kwargs):
                        self.assertNotEqual(kwargs.get('check'), False)
                        actions.append(argv[1])
                    restore = upgrade('expiry-state')
                    with self.subTest(python_timer=(timer, enabled, active)), patch.object(restore, 'command', systemctl):
                        restore.restore_host_files()
                        self.assertIn('enable' if enabled == 'enabled' else 'disable', actions)
                        self.assertIn('start' if active == 'active' else 'stop', actions)
                        self.assertNotIn('start' if active == 'inactive' else 'stop', actions)
        timer = 'dezk-community-expiry.timer'
        # Put back the legacy manifest for the remaining downgrade scenarios.
        (kept / 'manifest').write_text(f'unit\t{timer}\tabsent\n')
        with self.subTest(case='host replacement began before preflight'):
            operation = root / 'pending-upgrades' / 'existing'
            operation.mkdir(parents=True)
            (operation / 'pending').write_text(str(kept) + '\n')
            self.assertEqual(community.unfinished_upgrade(operation.parent), operation)
            (operation / 'resolved').touch()
            self.assertIsNone(community.unfinished_upgrade(operation.parent))
        # S-f of an internal merge request: after a failed rollback (exit 2), a further upgrade refuses with a plain message until the
        # operator marks that upgrade as resolved; then it runs.
        with patch.object(community, 'ConfigurationGuard', return_value=guard), patch('os.geteuid', return_value=0), \
                patch('shutil.chown'), \
                patch.object(sys.modules[community.restore_databases.__module__], 'restore_fresh', side_effect=community.UpgradeFailed('The restore failed.')), \
                contextlib.redirect_stderr(io.StringIO()) as warning, contextlib.redirect_stdout(io.StringIO()):
            config.write_text(before); steps.clear(); broken.clear(); broken.add(' migrate --noinput')
            failed = upgrade('rerun')
            self.assertEqual(failed.execute(), 2)
            self.assertIn(f'sudo touch {failed.root}/resolved', warning.getvalue())
            broken.clear()
            with self.assertRaisesRegex(community.UpgradeFailed, f'An earlier upgrade did not finish: {failed.root}. '
                                        'Its rollback failed'):
                upgrade('rerun').execute()
            (failed.root / 'resolved').touch()
            config.write_text(before); (state / 'pins/run.json').write_text('{"run": "before"}')
            self.assertEqual(upgrade('rerun').execute(), 0)
            # B4: another holder of the host lock refuses the upgrade; the installer's open lock (--lock-fd) is the lock,
            # and an open file of another name is not.
            with (root / 'lock').open('w') as held, (root / 'other').open('w') as other:
                fcntl.flock(held, fcntl.LOCK_EX)
                for options, refusal in (({}, 'Another upgrade or install runs'),
                                         ({'lock_fd': other.fileno()}, '--lock-fd is not the open file')):
                    with self.subTest(lock=options), self.assertRaisesRegex(community.UpgradeFailed, refusal):
                        upgrade('locked', **options).execute()
                config.write_text(before)
                self.assertEqual(upgrade('given', lock_fd=held.fileno()).execute(), 0)
        # S4: a ready line counts only for this start's run root; a former line without a run root counts when that run
        # root holds the access file; a ready line before an active unit fails the wait.
        ready = upgrade('ready').ready
        this_run, access, modern, ready_cases = self._ready_cases(root)
        for present in (False, True):
            if present:
                access.touch()
            for log, without_file, with_file in ready_cases:
                with self.subTest(reader='upgrade', log=log, present=present):
                    self.assertIs(ready(log, str(this_run)), with_file if present else without_file)

        def activating(argv, **_):
            if argv[:2] == ['systemctl', 'start']:
                run_root.write_text(f'{root}/runs/x\n')
            out = ('ActiveState=activating\nNRestarts=0' if 'ActiveState' in argv
                   else f'Dezk is ready. Run root: {root}/runs/x' if argv[0] == 'journalctl' else '')
            return SimpleNamespace(returncode=0, stdout=out, stderr='')
        with self.assertRaisesRegex(community.UpgradeFailed, 'The service stopped before it was ready'):
            upgrade('waiting', run=activating).start_and_wait()
        def incomplete_journal(argv, **kwargs):
            result = activating(argv, **kwargs)
            if argv[0] == 'journalctl':
                result.returncode = 1
            if 'ActiveState' in argv:
                result.stdout = 'ActiveState=active\nNRestarts=0'
            return result
        with self.subTest(reader='upgrade', journal_failed=True), self.assertRaisesRegex(community.UpgradeFailed, 'was not ready'):
            upgrade('journal-read', run=incomplete_journal, ready_seconds=30).start_and_wait()
        config.write_text(before)
        self.assertTrue(w.written.issubset(set(upgrade_steps.STEPS + upgrade_steps.PHASES)))
        self.assertIn('preflight', w.written)

    def test_installer_host_files_and_timers(self):
        import subprocess
        w = self._upgrade_world()
        root, state, config, before, tools = w.root, w.state, w.config, w.before, w.tools
        config.write_text(before)
        timer = 'dezk-community-expiry.timer'
        # Dezk-manage runs manage.py of the release that community.env names, as root, with the open
        # edition and the world's control-plane profile, and gives it the arguments unchanged.
        tools = root / 'tools'
        tools.mkdir()
        manage = root / 'dezk-manage'
        manage.write_text((SCRIPTS / 'dezk-manage').read_text().replace('CONFIG=/etc/dezk/community.env', f'CONFIG={config}'))
        source = root / ('a' * 40) / 'source'
        (source / 'manage.py').touch()
        # The new names only; the former names stay unset.
        (source / '.venv/bin/python').write_text('#!/bin/sh\nprintf "%s\\n" "$PWD" "$DEZK_EDITION" "$DEZK_DB_CLIENT" '
                                                 '"${AGENT_PLATFORM_DB_CLIENT-unset}" "$DEZK_DB_PROFILE" "$@"\n')
        (source / '.venv/bin/python').chmod(0o755)

        def dezk_manage(*argv, uid=0):
            (tools / 'id').write_text(f'#!/bin/sh\necho {uid}\n')
            (tools / 'id').chmod(0o755)
            return subprocess.run(['bash', str(manage), *argv], capture_output=True, text=True, timeout=30,
                                  env={'PATH': f'{tools}:/usr/bin:/bin'})
        argv = ('company_lock', 'my co', 'lock', '--reason', ' two  spaces "q" $(id) * ;')
        result = dezk_manage(*argv)
        self.assertEqual((result.returncode, result.stdout.splitlines()),
                         (0, [str(source), 'open', 'operator', 'unset', f'{state}/profiles/control-plane.json',
                              '-B', '-E', '-s', 'manage.py', *argv]))
        self.assertIn('Run as root', dezk_manage(*argv, uid=1000).stderr)
        for text, refusal in ((None, 'No Community Edition install'), (before.replace(f'DEZK_RELEASE={source}', 'DEZK_RELEASE=/x'), 'no staged release'),
                              (before.replace(f'--state-root {state}', f'--state-root {root}/x'), 'no control-plane profile')):
            config.unlink(missing_ok=True)
            if text:
                config.write_text(text)
            result = dezk_manage(*argv)
            with self.subTest(refusal=refusal):
                self.assertEqual((result.returncode, result.stdout), (1, ''))
                self.assertIn(refusal, result.stderr)
        # An internal issue, Community hardening B4 and B5: before the first host file changes, the installer keeps the enablement
        # of the unit and the timer, the wrapper, start scripts and units, and each guest tool file that it replaces, in
        # a folder of this upgrade. The exit trap puts them back when the upgrade did not switch (failed or rolled back):
        # the timer of a release that had none goes off and its file goes. A switch drops the copies; a failed rollback
        # (exit 2) keeps them. The upgrade program gets the open host lock, the folder and the manifest digest.
        installer = (SCRIPTS / 'dezk_community_install.sh').read_text()
        installed = root / 'installed'
        installed.mkdir()
        files = {name: installed / name for name in ('start', 'stop-post', 'dezk-manage', 'dezk-community.service',
                                                     'dezk-community-expiry.timer', 'dezk-community-pg-cert-renew.timer')}
        guest = installed / 'firecracker'
        (tools / 'systemctl').write_text('#!/bin/sh\necho "systemctl $*" >> "$LOG"\n[ "$1" != is-active ] || exit "${ACTIVE:-0}"\n'
                                         'if [ "$1" = show ]; then printf "LoadState=%s\\nUnitFileState=%s\\nActiveState=%s\\n" '
                                         '"${LOAD:-not-found}" "${ENABLED:-}" "${TIMER_ACTIVE:-inactive}"; exit 0; fi\n'
                                         '[ "$1 $2" != "is-enabled dezk-community.service" ] || echo enabled\n')
        (tools / 'systemctl').chmod(0o755)
        (tools / 'id').write_text('#!/bin/sh\necho 0\n')
        new_source = root / ('b' * 40) / 'source'
        for status, switched in ((1, False), (0, True), (3, True), (2, False), (4, True), (143, True)):
            for name, path in files.items():
                path.write_text(f'previous {name}\n')
            files['dezk-community-expiry.timer'].unlink()
            files['dezk-community-pg-cert-renew.timer'].unlink()
            guest.write_text('previous firecracker\n')
            config.write_text(before)
            (root / 'systemctl.log').unlink(missing_ok=True)
            upgrade_python = (f'#!/bin/sh\necho "$@" > {root}/upgrade-arguments\n'
                              'while [ "$#" -gt 0 ]; do if [ "$1" = --operation ]; then '
                              f'case {status} in 2|4|143) ;; *) rm -f "$2/pending";; esac; break; fi; shift; done\n'
                              f'[ "{int(switched)}" = 1 ] && sed -i "s#{"a" * 40}#{"b" * 40}#" "{config}"\n'
                              f'[ {status} != 143 ] || kill -TERM "$$"\nexit {status}\n')
            (new_source / '.venv/bin/python').write_text(upgrade_python)
            (new_source / '.venv/bin/python').chmod(0o755)
            stubs = ('host_settings() { :; }\nstage_release() { :; }\nlog() { :; }\n'
                     f'install_guest_tools() {{ unfinished_upgrade > {root}/before-host-file; '
                     f'keep_host_file {guest}; echo new > {guest}; }}\n'
                     'write_unit() { for f in "${HOST_FILES[@]}"; do echo new > "$f"; done; }\n')
            script = (f'set -euo pipefail\nCONFIG={config}\nSTATE_ROOT={state}\nPRIVATE={root}/private\nDEZK={root}\n'
                      f'UPGRADES={root}/no-upgrades\nUNIT=dezk-community.service\nEXPIRY_TIMER=dezk-community-expiry.timer\n'
                      f'PG_CERT_RENEW_TIMER=dezk-community-pg-cert-renew.timer\n'
                      f'source={new_source}\ncommit={"b" * 40}\nmanifest={"m" * 64}\nbackup= copy=\n'
                      f'HOST_FILES=({" ".join(str(path) for path in files.values())})\n'
                      + ''.join(shell_function(installer, name) for name in (
                          'on_exit', 'unfinished_upgrade', 'start_host_files', 'keep_host_file', 'restore_host_files',
                          'finish_host_files', 'upgrade_install'))
                      + stubs)
            if status in (0, 4):
                # The parent receives TERM in wait. The child completes before the parent handles it.
                # Bash keeps the child's status for a second wait even after its process has gone.
                script += ('interrupted_wait=0\nwait() { if [ "$interrupted_wait" = 0 ]; then interrupted_wait=1; '
                           'builtin wait "$1" || :; kill -TERM "$BASHPID"; return 143; fi; builtin wait "$1"; }\n')
                # Deliver another TERM after on_exit has read the result, before it masks signals itself.
                bundle_copy = root / f'copy-{status}'
                signal_receipt = root / f'exit-signal-{status}'
                bundle_copy.mkdir()
                script += (f'copy={bundle_copy}\nset() {{ if [[ ${{FUNCNAME[1]:-}} == on_exit && "$*" == +e ]]; then '
                           f'echo delivered > {signal_receipt}; kill -TERM "$BASHPID"; fi; builtin set "$@"; }}\n')
            script += 'trap on_exit EXIT\nupgrade_install\nexit\n'
            result = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=30,
                                    env={'PATH': f'{tools}:/usr/bin:/bin', 'LOG': str(root / 'systemctl.log')})
            with self.subTest(status=status, switched=switched):
                self.assertEqual(result.returncode, status, result.stderr)
                if status in (0, 4):
                    self.assertTrue(signal_receipt.is_file())
                    self.assertFalse(bundle_copy.exists())
                expected = {name: 'new\n' if switched else f'previous {name}\n' for name in files}
                if not switched:
                    del expected['dezk-community-expiry.timer']
                    del expected['dezk-community-pg-cert-renew.timer']
                self.assertEqual({name: path.read_text() for name, path in files.items() if path.exists()}, expected)
                self.assertEqual(guest.read_text(), 'new\n' if switched else 'previous firecracker\n')
                arguments = (root / 'upgrade-arguments').read_text().split()
                kept_files = Path(arguments[arguments.index('--host-files') + 1])
                operation = Path((root / 'before-host-file').read_text().strip())
                self.assertIn('--operation', arguments)
                self.assertEqual(str(operation), arguments[arguments.index('--operation') + 1])
                self.assertEqual((operation / 'pending').exists(), status in (2, 4, 143))
                self.assertEqual(arguments[3:6] + arguments[-2:], ['upgrade', '--lock-fd', '9', '--manifest-sha256', 'm' * 64])
                self.assertEqual((kept_files.parent, kept_files.exists()), (root / 'private', status in (2, 4, 143)))
                log = (root / 'systemctl.log').read_text().splitlines()
                self.assertEqual(log[0], 'systemctl is-enabled dezk-community.service')
                self.assertIn('show', log[1])
                self.assertIn(timer, log[1])
                self.assertIn('show', log[2])
                self.assertIn('dezk-community-pg-cert-renew.timer', log[2])
                self.assertEqual(log[3:], [] if switched else [
                    'systemctl show -p LoadState --value dezk-community-expiry.timer',
                    'systemctl disable -q dezk-community-expiry.timer', 'systemctl stop dezk-community-expiry.timer',
                    'systemctl show -p LoadState --value dezk-community-pg-cert-renew.timer',
                    'systemctl disable -q dezk-community-pg-cert-renew.timer', 'systemctl stop dezk-community-pg-cert-renew.timer',
                    'systemctl daemon-reload', 'systemctl enable -q dezk-community.service'])
                self.assertEqual('the previous host files stay in' in result.stderr, status in (2, 4, 143))
                (operation / 'pending').unlink(missing_ok=True)
        # The child owns the switch. An exit trap after a committed/no-op child or an interrupted child
        # must not restore old files just because the serving config can no longer be read.
        for trapped, child, retain in ((4, '4', True), (1, '4', True), (1, '0', False), (143, '', True)):
            backup = root / f'host-files-{trapped}-{child}'
            backup.mkdir()
            decision = (f'CONFIG={root}/unavailable source={new_source} backup={backup} upgrade_started=1 '
                        f'upgrade_result={child}\n' + shell_function(installer, 'finish_host_files') + shell_function(installer, 'on_exit')
                        + f'\nunfinished_upgrade() {{ :; }}\nrestore_host_files() {{ touch {backup}/reversed; return 1; }}\n'
                        + 'trap on_exit EXIT\ntrap "exit 1" TERM\n'
                        + ('kill -TERM "$BASHPID"\n' if trapped == 1 else f'exit {trapped}\n'))
            with self.subTest(exit_trap=(trapped, child)):
                result = subprocess.run(['bash', '-c', decision], capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, int(child) if child else trapped, result.stderr)
                self.assertFalse((backup / 'reversed').exists())
                self.assertEqual(backup.exists(), retain)
        # Stage the real unit writer in a disposable layout. Existing timers keep their previous schedule.
        unit_writer = (shell_function(installer, 'pg_cert_renew_text')
                       + shell_function(installer, 'install_pg_cert_renew').replace('/etc/systemd/system/', str(installed) + '/')
                       + shell_function(installer, 'write_unit').replace('/etc/systemd/system/', str(installed) + '/'))
        for enabled in ('enabled', 'disabled'):
            for active in ('active', 'inactive'):
                matrix = root / f'timer-{enabled}-{active}'
                matrix.mkdir()
                log_path = matrix / 'services'
                setup = (f'set -euo pipefail\nlog() {{ :; }}\nPRIVATE={matrix}/private UPGRADES={matrix}/upgrades backup= commit=x\n'
                         f'UNIT=dezk-community.service EXPIRY_TIMER={timer} EXPIRY_UNIT=expiry.service\n'
                         f'PG_CERT_RENEW={matrix}/pg-cert-renew PG_CERT_RENEW_UNIT=dezk-community-pg-cert-renew.service\n'
                         f'PG_CERT_RENEW_TIMER=dezk-community-pg-cert-renew.timer PG_TLS_DIR={matrix}/pg-tls\n'
                         f'PG_VERSION=18 PG_CLUSTER=dezk PG_PORT=55432\n'
                         f'START={matrix}/start STOP_POST={matrix}/stop-post EXPIRE={matrix}/expire '
                         f'CONFIG={config} STATE_ROOT={state} DEZK={matrix} MANAGE={matrix}/dezk-manage '
                         f'PG_UNIT=postgresql.service source={SCRIPTS.parent}\n'
                         'HOST_FILES=()\ninstall() { [ "$1" = -d ] || cp "$source/scripts/dezk-manage" "$MANAGE.new"; }\n')
                case = setup + ''.join(shell_function(installer, name) for name in
                                       ('start_host_files', 'keep_host_file', 'restore_host_files', 'expire_text')) + unit_writer
                case += (f'\nmkdir -p "$PRIVATE" "$UPGRADES"\nstart_host_files\ncp "$backup/manifest" {matrix}/manifest\n'
                         f'write_unit\ncp "$LOG" {matrix}/staged\nrestore_host_files\n')
                with self.subTest(shell_timer=(enabled, active)):
                    result = subprocess.run(['bash', '-c', case], capture_output=True, text=True, timeout=20,
                                            env={'PATH': f'{tools}:/usr/bin:/bin', 'LOG': str(log_path),
                                                 'LOAD': 'loaded', 'ENABLED': enabled, 'TIMER_ACTIVE': active})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    manifest_lines = (matrix / 'manifest').read_text().splitlines()
                    self.assertIn(f'unit\t{timer}\t{enabled}\t{active}', manifest_lines)
                    self.assertIn(f'unit\tdezk-community-pg-cert-renew.timer\t{enabled}\t{active}', manifest_lines)
                    commands = (matrix / 'staged').read_text().splitlines()
                    self.assertFalse(any((timer in line or 'dezk-community-pg-cert-renew.timer' in line)
                                         and line.split()[1] in ('start','enable','stop','disable')
                                         for line in commands))
                    restored = log_path.read_text().splitlines()[len(commands):]
                    for managed_timer in (timer, 'dezk-community-pg-cert-renew.timer'):
                        self.assertIn('systemctl ' + ('enable' if enabled == 'enabled' else 'disable') + ' -q ' + managed_timer, restored)
                        self.assertIn('systemctl ' + ('start' if active == 'active' else 'stop') + ' ' + managed_timer, restored)
        # The expiry wrapper runs `expire` of the release that community.env names. A manual return to a release
        # from before the expiry keeps the timer, and that release has no such command: the run expires nothing and
        # exits 0 with one line. A release that cannot list its commands fails the run.
        text = subprocess.run(['bash', '-c', f'STATE_ROOT={state}\n' + shell_function(installer, 'expire_text') + 'expire_text\n'],
                              capture_output=True, text=True, timeout=30, check=True).stdout
        expire = root / 'dezk-community-expire'
        expire.write_text(text.replace('/etc/dezk/community.env', str(config)))
        config.write_text(before)
        expire_argv = [str(source), '-I', '-B', '-u', 'scripts/dezk_open.py', 'expire', '--state-root', str(state)]
        usage = 'echo "usage: dezk_open.py [-h] {%s} ..."; exit 0'
        for listing, run, status, output in (
                (usage % 'install,start,release-skills,expire', 'printf "%s\\n" "$PWD" "$@"', 0, expire_argv),
                (usage % 'install,start,release-skills', 'echo "invalid choice: $5" >&2; exit 2', 0,
                 [f'The release {source} has no expire command, so no record expired. Disable dezk-community-expiry.timer.']),
                ('exit 1', 'exit 0', 1, [])):
            (source / '.venv/bin/python').write_text(f'#!/bin/sh\nif [ "$4" = --help ]; then {listing}; fi\n{run}\n')
            result = subprocess.run(['bash', str(expire)], capture_output=True, text=True, timeout=30,
                                    env={'PATH': '/usr/bin:/bin'})
            with self.subTest(listing=listing):
                self.assertEqual((result.returncode, result.stdout.splitlines()), (status, output), result.stderr)

    def test_pg_cert_renewal(self):
        import subprocess
        root = Path(self.enterContext(TemporaryDirectory()))
        installer = (SCRIPTS / 'dezk_community_install.sh').read_text()
        tools = root / 'tools'
        tools.mkdir()
        (tools / 'systemctl').write_text('#!/bin/sh\necho "systemctl $*" >> "$LOG"\n[ "$1" != is-active ] || exit "${ACTIVE:-0}"\n'
                                         'if [ "$1" = show ]; then printf "LoadState=%s\\nUnitFileState=%s\\nActiveState=%s\\n" '
                                         '"${LOAD:-not-found}" "${ENABLED:-}" "${TIMER_ACTIVE:-inactive}"; exit 0; fi\n'
                                         '[ "$1 $2" != "is-enabled dezk-community.service" ] || echo enabled\n')
        (tools / 'systemctl').chmod(0o755)
        # Verify the PostgreSQL TLS server certificate renewal installer, unit, timer, trust boundary, and 60-day renewal behavior.
        pg_root = root / 'pg-cert-fixture'
        pg_sysd = pg_root / 'systemd'
        pg_sysd.mkdir(parents=True)
        pg_renew = pg_root / 'dezk-community-pg-cert-renew'
        pg_priv = pg_root / 'private'
        pg_conf = pg_root / 'pg-conf'
        pg_tls = pg_root / 'pg-tls'
        pg_priv.mkdir()
        pg_conf.mkdir()
        install_fn = shell_function(installer, 'install_pg_cert_renew').replace('/etc/systemd/system/', str(pg_sysd) + '/')
        install_env = (f'set -euo pipefail\nlog() {{ :; }}\nPG_CERT_RENEW={pg_renew}\n'
                       f'PG_CERT_RENEW_UNIT=dezk-community-pg-cert-renew.service\n'
                       f'PG_CERT_RENEW_TIMER=dezk-community-pg-cert-renew.timer\n'
                       f'PRIVATE={pg_priv}\nPG_TLS_DIR={pg_tls}\nPG_VERSION=18\nPG_CLUSTER=dezk\nPG_PORT=55432\n'
                       f'PG_UNIT=postgresql@18-dezk.service\n'
                       + shell_function(installer, 'pg_cert_renew_text') + install_fn
                       + '\ninstall_pg_cert_renew\n')
        subprocess.run(['bash', '-c', install_env], check=True, timeout=20,
                       env={'PATH': f'{tools}:/usr/bin:/bin', 'LOG': str(pg_root / 'systemctl.log')})
        unit_text = (pg_sysd / 'dezk-community-pg-cert-renew.service').read_text()
        self.assertIn(f'ExecStart={pg_renew}\n', unit_text)
        self.assertIn(f'Environment=PG_TLS_DIR={pg_tls}\n', unit_text)
        self.assertIn('OnCalendar=daily\n', (pg_sysd / 'dezk-community-pg-cert-renew.timer').read_text())
        self.assertNotIn('sudo', pg_renew.read_text())
        reload_log = pg_root / 'pg-reloaded'
        subprocess.run(['bash', '-c', f'''set -euo pipefail
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 \
  -subj '/CN=PG Test CA' -keyout {pg_priv}/pg-ca.key -out {pg_priv}/pg-ca.crt 2>/dev/null
openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -subj '/CN=127.0.0.1' \
  -keyout {pg_conf}/server.key -out {pg_priv}/server.csr 2>/dev/null
printf 'subjectAltName=IP:127.0.0.1\\nbasicConstraints=CA:FALSE\\nextendedKeyUsage=serverAuth\\n' > {pg_priv}/ext
openssl x509 -req -in {pg_priv}/server.csr -CA {pg_priv}/pg-ca.crt -CAkey {pg_priv}/pg-ca.key -CAcreateserial \
  -days 730 -extfile {pg_priv}/ext -out {pg_conf}/server.crt 2>/dev/null
'''], check=True)
        serial_long = subprocess.run(['openssl', 'x509', '-serial', '-noout', '-in', str(pg_conf / 'server.crt')],
                                     capture_output=True, text=True, check=True).stdout
        pg_env = {'PATH': os.environ['PATH'], 'PRIVATE_DIR': str(pg_priv), 'PG_CONF_DIR': str(pg_conf),
                  'PG_TLS_DIR': str(pg_tls), 'PG_OWNER': '', 'PG_RELOAD_CMD': f'echo reloaded >> {reload_log}; echo t'}
        # A symlinked PG_TLS_DIR must be refused without touching its target.
        sentinel = pg_root / 'sentinel'
        sentinel.mkdir()
        (sentinel / 'keep').write_text('safe')
        bad_tls = pg_root / 'bad-tls'
        bad_tls.symlink_to(sentinel)
        res_symlink = subprocess.run(['bash', str(pg_renew)], capture_output=True, text=True, timeout=10,
                                     env={**pg_env, 'PG_TLS_DIR': str(bad_tls)})
        self.assertNotEqual(res_symlink.returncode, 0)
        self.assertEqual((sentinel / 'keep').read_text(), 'safe')
        res_skip = subprocess.run(['bash', str(pg_renew)], capture_output=True, text=True, timeout=10, env=pg_env)
        self.assertEqual((res_skip.returncode, res_skip.stdout, reload_log.exists()), (0, '', False), res_skip.stderr)
        self.assertEqual(subprocess.run(['openssl', 'x509', '-serial', '-noout', '-in', str(pg_conf / 'server.crt')],
                                        capture_output=True, text=True, check=True).stdout, serial_long)
        subprocess.run(['bash', '-c', f'''set -euo pipefail
openssl x509 -req -in {pg_priv}/server.csr -CA {pg_priv}/pg-ca.crt -CAkey {pg_priv}/pg-ca.key -CAcreateserial \
  -days 1 -extfile {pg_priv}/ext -out {pg_conf}/server.crt 2>/dev/null
'''], check=True)
        serial_short = subprocess.run(['openssl', 'x509', '-serial', '-noout', '-in', str(pg_conf / 'server.crt')],
                                      capture_output=True, text=True, check=True).stdout
        pg_tls.mkdir(exist_ok=True)
        pg_tls.chmod(0o755)
        (pg_tls / 'current.new').symlink_to('interrupted')
        (pg_conf / 'server.key.new').symlink_to('current/broken')
        (pg_conf / 'server.crt.new').symlink_to('current/broken')
        res_fail = subprocess.run(['bash', str(pg_renew)], capture_output=True, text=True, timeout=10,
                                  env={**pg_env, 'PG_RELOAD_CMD': 'echo f'})
        self.assertNotEqual(res_fail.returncode, 0)
        self.assertTrue((pg_priv / 'pg-cert-reload.pending').is_file())
        self.assertTrue((pg_tls / 'current').is_symlink())
        self.assertFalse((pg_conf / 'tls').exists())
        self.assertTrue((pg_conf / 'server.crt').is_symlink() and (pg_conf / 'server.key').is_symlink())
        self.assertEqual((pg_conf / 'server.key').resolve().parent, (pg_tls / 'current').resolve())
        self.assertFalse((pg_tls / 'current.new').exists() or (pg_tls / 'current.new').is_symlink())
        for stale in ('server.key.new', 'server.crt.new'):
            self.assertFalse((pg_conf / stale).exists() or (pg_conf / stale).is_symlink())
        self.assertEqual((pg_conf / 'server.key').resolve().stat().st_mode & 0o777, 0o600)
        self.assertEqual((pg_priv / 'pg-server.key').stat().st_mode & 0o777, 0o600)
        serial_after = subprocess.run(['openssl', 'x509', '-serial', '-noout', '-in', str(pg_conf / 'server.crt')],
                                      capture_output=True, text=True, check=True).stdout
        self.assertNotEqual(serial_after, serial_short)
        res_retry = subprocess.run(['bash', str(pg_renew)], capture_output=True, text=True, timeout=10, env=pg_env)
        self.assertEqual(res_retry.returncode, 0, res_retry.stderr)
        self.assertIn('PostgreSQL TLS server certificate reload completed', res_retry.stdout)
        self.assertEqual(reload_log.read_text(), 'reloaded\n')
        self.assertFalse((pg_priv / 'pg-cert-reload.pending').exists())
        self.assertEqual(subprocess.run(['openssl', 'x509', '-serial', '-noout', '-in', str(pg_conf / 'server.crt')],
                                        capture_output=True, text=True, check=True).stdout, serial_after)
        self.assertEqual(len([p for p in pg_tls.iterdir() if not p.is_symlink()]), 1)
        # Verify the default reload command uses runuser (not sudo) with socket and port parameters.
        pg_tools = pg_root / 'tools'
        pg_tools.mkdir()
        runuser_log = pg_root / 'runuser.log'
        (pg_tools / 'runuser').write_text(f'#!/bin/sh\necho "$*" >> {runuser_log}\necho t\n')
        (pg_tools / 'runuser').chmod(0o755)
        (pg_tls / 'current.new').symlink_to('interrupted2')
        res_force = subprocess.run(['bash', str(pg_renew), '--force'], capture_output=True, text=True, timeout=10,
                                   env={'PATH': f'{pg_tools}:{os.environ["PATH"]}', 'PRIVATE_DIR': str(pg_priv),
                                        'PG_CONF_DIR': str(pg_conf), 'PG_TLS_DIR': str(pg_tls), 'PG_OWNER': ''})
        self.assertEqual(res_force.returncode, 0, res_force.stderr)
        self.assertEqual(runuser_log.read_text().strip(),
                         '-u postgres -- psql -h /var/run/postgresql -p 55432 -d postgres -v ON_ERROR_STOP=1 -qAtX -c SELECT pg_reload_conf();')
        self.assertFalse((pg_tls / 'current.new').exists() or (pg_tls / 'current.new').is_symlink())
        self.assertEqual((pg_conf / 'server.key').resolve().stat().st_mode & 0o777, 0o600)
        self.assertNotEqual(subprocess.run(['openssl', 'x509', '-serial', '-noout', '-in', str(pg_conf / 'server.crt')],
                                           capture_output=True, text=True, check=True).stdout, serial_after)
        self.assertEqual(len([p for p in pg_tls.iterdir() if not p.is_symlink()]), 1)
        subprocess.run(['openssl', 'verify', '-CAfile', str(pg_priv / 'pg-ca.crt'), str(pg_conf / 'server.crt')],
                       check=True, capture_output=True)

    def test_bundle_and_cli_hardening(self):
        import fcntl
        import hashlib
        import json
        import shutil
        import subprocess
        import sys
        root = Path(self.enterContext(TemporaryDirectory()))
        run_root = root / 'run'
        run_root.mkdir()
        config = root / 'community.env'
        installer = (SCRIPTS / 'dezk_community_install.sh').read_text()
        installed = root / 'installed'
        installed.mkdir()
        guest = installed / 'firecracker'
        guest.write_text('old guest\n')
        self.enterContext(patch.object(sys, 'path', [str(SCRIPTS), *sys.path]))
        tools = root / 'tools'
        tools.mkdir()
        (tools / 'systemctl').write_text('#!/bin/sh\necho "systemctl $*" >> "$LOG"\n[ "$1" != is-active ] || exit "${ACTIVE:-0}"\n'
                                         'if [ "$1" = show ]; then printf "LoadState=%s\\nUnitFileState=%s\\nActiveState=%s\\n" '
                                         '"${LOAD:-not-found}" "${ENABLED:-}" "${TIMER_ACTIVE:-inactive}"; exit 0; fi\n'
                                         '[ "$1 $2" != "is-enabled dezk-community.service" ] || echo enabled\n')
        (tools / 'systemctl').chmod(0o755)
        (tools / 'id').write_text('#!/bin/sh\necho 0\n')
        (tools / 'id').chmod(0o755)
        this_run, access, modern, ready_cases = self._ready_cases(root)
        # Community release hardening (owner, 2026-12-01). Each check below runs before the first package or host change.
        prelude = ('set -euo pipefail\nlog() { echo "log: $*"; }\nfail() { echo "fail: $*" >&2; exit 1; }\n'
                   + installer[installer.index('BUNDLE_NAMES='):installer.index('\n', installer.index('BUNDLE_NAMES='))] + '\n')

        def shell(body, *functions, replace=(), env=None):
            text = prelude + ''.join(shell_function(installer, name) for name in functions) + body
            for old, new in replace:
                text = text.replace(old, new)
            return subprocess.run(['bash', '-c', text], capture_output=True, text=True, timeout=60,
                                  env={'PATH': '/usr/bin:/bin', **(env or {})})
        # Only Noble uses the bundled PGDG packages. Resolute gets PostgreSQL 18
        # from Ubuntu. Unsupported hosts refuse before apt or any host change.
        host_bundle = root / 'host-package-fixture'
        host_debs = host_bundle / 'community/debs'
        host_debs.mkdir(parents=True)
        (host_debs / 'noble.deb').touch()
        (host_bundle / 'community.json').write_text('{}')
        apt_log = root / 'apt-invocations'
        os_release = root / 'os-release'
        for distro, version, expected in (
                ('ubuntu', '24.04', str(host_debs / 'noble.deb')),
                ('ubuntu', '26.04', 'postgresql-18 postgresql-client-18'),
                ('ubuntu', '25.10', None), ('debian', '26.04', None)):
            with self.subTest(host=(distro, version)):
                apt_log.unlink(missing_ok=True)
                os_release.write_text(f'ID={distro}\nVERSION_ID={version}\n')
                result = shell(
                    f'bundle={host_bundle}\nPG_VERSION=18\n'
                    'id() { echo 0; }\nuname() { echo x86_64; }\nstat() { echo cgroup2fs; }\n'
                    'getent() { return 0; }\napt_sources() { echo sources; }\n'
                    f'apt-get() {{ echo "$*" >> {apt_log}; }}\n'
                    'systemctl() { :; }\ndpkg-query() { echo 18; }\ncheck_host\ninstall_packages\n',
                    'check_host', 'install_packages', replace=(
                        ('/etc/os-release', str(os_release)), ('/dev/kvm', '/dev/null'),
                        ('/etc/postgresql-common', str(host_bundle / 'postgresql-common'))))
                if expected is None:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('supports Ubuntu', result.stderr)
                    self.assertFalse(apt_log.exists())
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(apt_log.read_text().splitlines()[-1],
                                     f'install -y -q --no-install-recommends {expected}')
        # A failed snapshot must prevent replacement even inside the conditional used by install_guest_tools.
        with self.subTest(case='host copy failed'):
            evidence = root / 'backup-check'
            evidence.mkdir()
            (evidence / 'manifest').touch()
            result = shell(f'backup={evidence}\ncp() {{ return 1; }}\n'
                           f'if keep_host_file {guest}; then touch {evidence}/replaced; fi\n', 'keep_host_file')
            self.assertEqual((result.returncode, (evidence / 'replaced').exists(),
                              (evidence / 'manifest').read_text()), (0, False, ''), result.stderr)
        # Exercise the real guest-tool caller. A failed snapshot of a binary, link, or image stops the installer.
        guest_source, guest_bundle = evidence / 'source', evidence / 'bundle'
        (guest_source / 'workspaces').mkdir(parents=True)
        payloads = {'firecracker/firecracker': ('FC_SHA', b'#!/bin/sh\necho fixture\n'),
                    'firecracker/jailer': ('JAILER_SHA', b'jailer'), 'smoke/ubuntu-24.04.squashfs': ('ROOT_SHA', b'image'),
                    'smoke/vmlinux-6.18.44': ('KERNEL_SHA', b'kernel')}
        pins = []
        for name, (constant, data) in payloads.items():
            destination = guest_bundle / 'community' / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            pins.append(f'{constant} = "{hashlib.sha256(data).hexdigest()}"\n')
        (guest_source / 'workspaces/firecracker.py').write_text(''.join(pins))
        for index, name in enumerate(('fc/firecracker', 'bin/firecracker', 'images/ubuntu-24.04.squashfs')):
            folder = evidence / str(index)
            (folder / 'images').mkdir(parents=True)
            failed = folder / name
            result = shell(f'source={guest_source}\nbundle={guest_bundle}\nSMOKE={folder}/images\n'
                           f'keep_host_file() {{ echo "$1" >> {folder}/copies; [ "$1" != "{failed}" ]; }}\n'
                           f'log() {{ :; }}\ninstall_guest_tools\ntouch {folder}/activated\n', 'install_guest_tools',
                           replace=(('/usr/local/lib/firecracker/v1.17.0', str(folder / 'fc')),
                                    ('/usr/local/bin', str(folder / 'bin'))))
            with self.subTest(failed_backup=name):
                self.assertEqual((result.returncode, failed.exists(), (folder / 'activated').exists()), (1, False, False))
                self.assertEqual((folder / 'copies').read_text().splitlines()[-1], str(failed))
        with self.subTest(case='admin link uses the installed address'):
            path = root / 'setup-origin-state'
            (path / 'operator').mkdir(parents=True)
            (path / 'pins').mkdir()
            (path / 'pins/first-administrator').write_text('administrator')
            link = path / 'operator/first-administrator-link'
            for origin, address in (('', 'https://127.0.0.1:18443'),
                                    ('https://dezk.example.test', 'https://dezk.example.test')):
                import dezk_open
                for action in ('install', 'start'):
                    argv = [action, '--state-root', '/var/lib/agent-platform/state/community',
                            '--root', '/var/tmp/setup-origin-run']
                    if action == 'install':
                        argv.extend(['--synthetic-member', '--operator-profile', str(root / 'profile'),
                                     '--database', 'dezk_community'])
                    if origin:
                        argv.extend(['--public-origin', origin])
                    with patch.object(dezk_open.os, 'geteuid', return_value=0), patch.object(
                            dezk_open, action, side_effect=dezk_open.world_options):
                        options = dezk_open.main(argv)
                    self.assertEqual('--public-origin' in options, bool(origin))
                    if origin:
                        self.assertEqual(options[options.index('--public-origin') + 1], origin)
                first_path = '/accounts/invitation/password/?invitation=first-test-token'
                second_path = '/accounts/invitation/password/?invitation=reissued-test-token'
                link.write_text(first_path)
                result = shell(
                    f'STATE_ROOT={path}\nCONFIG={path}/community.env\nRUN_PARENT={root}\n'
                    f'source={root}/source\nrelease={root}/release\nSMOKE={root}/smoke\n'
                    f'port=18443 reserve=4 public_origin={origin!r}\n'
                    f'RUN_ROOT_FILE={root}/run-root\nUNIT=fixture\n'
                    'id() { echo 0; }\ntake_lock() { :; }\nunfinished_upgrade() { :; }\n'
                    f'systemctl() {{ :; }}\nwait_ready() {{ echo "{second_path}" > "{link}"; }}\n'
                    'write_config\nprint_admin_link\npublic_origin=\nreissue_link\nlog() { echo "$1"; }\n'
                    'wait_ready() { rm "$STATE_ROOT/operator/reset-first-administrator-authenticator"; }\n'
                    'reset_authenticator\nwait_ready() { :; }\n(reset_authenticator) || echo "refused $?"\n',
                    'world_options', 'write_config', 'installed_option', 'print_admin_link', 'admin_request',
                    'reissue_link', 'reset_authenticator',
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(address + first_path, result.stdout)
                self.assertIn(address + second_path, result.stdout)
                self.assertEqual('quick-setup/#remote-access' in result.stdout, not origin)
                self.assertEqual(result.stdout.count('sets up an authenticator app again'), 1)
                self.assertIn('refused 1', result.stdout)
                self.assertFalse(link.exists())
                self.assertFalse((path / 'operator/reset-first-administrator-authenticator').exists())
        with self.subTest(case='admin link after failed rollback'):
            admin_state = root / 'admin-state'
            (admin_state / 'pins').mkdir(parents=True)
            (admin_state / 'pins/first-administrator').write_text('set')
            op = admin_state / 'upgrades' / 'in-progress'
            op.mkdir(parents=True)
            (op / 'pending').touch()
            result = shell(f'STATE_ROOT={admin_state}\nUPGRADES={op.parent}\nCONFIG={config}\n'
                           f'RUN_ROOT_FILE={run_root}\nUNIT=dummy\nid() {{ echo 0; }}\ntake_lock() {{ :; }}\n'
                           f'systemctl() {{ touch {admin_state}/restarted; }}\nwait_ready() {{ :; }}\n'
                           'print_admin_link() { :; }\nreissue_link\n', 'unfinished_upgrade', 'admin_request',
                           'reissue_link')
            self.assertEqual((result.returncode, (admin_state / 'restarted').exists(),
                              (admin_state / 'operator/reissue-first-administrator').exists()), (1, False, False))
            self.assertIn(str(op), result.stderr)
        with self.subTest(case='signal sent to the installer alone'):
            source_stub = root / 'signal-worker'
            worker = source_stub / '.venv/bin/python'
            worker.parent.mkdir(parents=True)
            worker.write_text(f'#!{sys.executable}\nimport os, signal, sys, time\nfrom pathlib import Path\n'
                              f'def stop(*_):\n    Path({str(source_stub / "stopped")!r}).touch()\n    sys.exit(42)\n'
                              'signal.signal(signal.SIGTERM, stop)\nos.kill(os.getppid(), signal.SIGTERM)\n'
                              'time.sleep(1)\n')
            worker.chmod(0o755)
            result = shell(f'source={source_stub}\nUPGRADES={root}\ncommit=x manifest=x backup=x operation=x\n'
                           'host_settings() { :; }\nstage_release() { :; }\nstart_host_files() { :; }\n'
                           'install_guest_tools() { :; }\nwrite_unit() { :; }\nlog() { :; }\n'
                           "trap 'exit 1' TERM\nupgrade_install\n", 'upgrade_install')
            self.assertEqual((result.returncode, (source_stub / 'stopped').exists()), (42, True), result.stderr)
        # B1: the script copies every file of release.json and community.json into a root-only folder, checks each copy
        # (a regular file reached with no link, its size and SHA-256), and uses only the copy. A changed release archive
        # stops it before an extraction; the copy goes at exit.
        hard = root / 'hardening'
        given = hard / 'bundle'
        (given / 'community/debs').mkdir(parents=True)
        payload = {'source.tar.gz': b'source', 'operations.json': b'{}', 'community/debs/pg.deb': b'deb'}
        for name, data in payload.items():
            (given / name).write_bytes(data)

        def record(data):
            return {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
        release = {'release_commit': 'c' * 40, 'files': {name: record(data) for name, data in payload.items() if '/' not in name}}
        (given / 'release.json').write_text(json.dumps(release))
        (given / 'community.json').write_text(json.dumps({
            'schema': 1, 'release_manifest_sha256': hashlib.sha256((given / 'release.json').read_bytes()).hexdigest(),
            'files': {'community/debs/pg.deb': record(b'deb')}}))
        (given / 'community/debs/unlisted.deb').write_bytes(b'not named')
        digest = hashlib.sha256((given / 'community.json').read_bytes()).hexdigest()

        def verify(expected=''):
            return shell(f'DEZK={hard}/dezk\nBUNDLES=$DEZK/bundles\nbundle={given}\nmanifest_expected={expected}\n'
                         'verify_bundle\necho "$bundle $commit"; find "$bundle" -type f -printf "%P %m\\n" | sort\n',
                         'on_exit', 'verify_bundle', replace=(('-o root -g root ', ''),))
        result = verify(digest)
        self.assertEqual(result.returncode, 0, result.stderr)
        copy, commit = result.stdout.splitlines()[1].split()
        self.assertEqual((Path(copy).parent, commit), (hard / 'dezk/bundles', 'c' * 40))
        self.assertEqual(result.stdout.splitlines()[2:], ['community.json 600', 'community/debs/pg.deb 600',
                                                          'operations.json 600', 'release.json 600', 'source.tar.gz 600'])
        self.assertFalse(Path(copy).exists())
        self.assertEqual((hard / 'dezk/bundles').stat().st_mode & 0o777, 0o700)
        (given / 'source.tar.gz').write_bytes(b'sourcE')
        community_files = {'community/debs/pg.deb': record(b'deb')}

        def manifests(release_files, community_files=community_files, follow=True):
            """Write release.json, and community.json with its digest unless `follow` is false."""
            (given / 'release.json').write_text(json.dumps({**release, 'files': release_files}))
            if follow:
                (given / 'community.json').write_text(json.dumps({
                    'schema': 1, 'files': community_files,
                    'release_manifest_sha256': hashlib.sha256((given / 'release.json').read_bytes()).hexdigest()}))
        # Each case keeps the changes of the cases before it.
        for change, refusal in (('', 'source.tar.gz differs from release.json'),
                                ('larger', 'source.tar.gz differs from release.json'),
                                ('link', 'source.tar.gz, or a link on its path'),
                                ('folder', 'community/debs/pg.deb, or a link on its path'),
                                ('digest', 'The community.json digest differs from --manifest-sha256'),
                                ('release only', 'release.json differs from community.json'),
                                ('itself', 'The release manifest names an unknown file: release.json'),
                                ('traversal', 'community.json names an unknown file: community/debs/../../x'),
                                ('space', 'The bundle copy needs 1073741824 MiB'),
                                ('unknown', 'The release manifest names an unknown file: x.py')):
            if change == 'larger':
                (given / 'source.tar.gz').write_bytes(b'source' + b'x' * (3 << 20))
            elif change == 'link':
                (hard / 'elsewhere').write_bytes(b'source')
                (given / 'source.tar.gz').unlink()
                (given / 'source.tar.gz').symlink_to(hard / 'elsewhere')
            elif change == 'folder':
                (given / 'source.tar.gz').unlink()
                (given / 'source.tar.gz').write_bytes(b'source')
                (given / 'community').rename(hard / 'community')
                (given / 'community').symlink_to(hard / 'community')
            elif change == 'release only':
                manifests({**release['files'], 'operations.json': record(b'{}')} | {'source.tar.gz': record(b'other')},
                          follow=False)
            elif change == 'itself':
                manifests({'release.json': record(b'{}')})
            elif change == 'traversal':
                manifests(release['files'], {'community/debs/../../x': record(b'deb')})
            elif change == 'space':
                manifests({**release['files'], 'source.tar.gz': {**record(b'source'), 'bytes': 1 << 50}})
            elif change == 'unknown':
                manifests({'x.py': record(b'x')})
            result = verify('d' * 64 if change == 'digest' else '')
            with self.subTest(change=change):
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(refusal, result.stderr)
                self.assertIn('the script stopped before any package or host change', result.stderr)
                self.assertEqual(list((hard / 'dezk/bundles').iterdir()), [])
                self.assertFalse((hard / 'dezk/x').exists() or (hard / 'x').exists())
        # S14: the digest of the apt sources needs no sources.list and no file in sources.list.d; with no source at all
        # the script says so.
        apt = hard / 'apt'
        (apt / 'sources.list.d').mkdir(parents=True)
        for files, status in (({'sources.list.d/ubuntu.sources': 'Types: deb'}, 0), ({'sources.list': 'deb x'}, 0), ({}, 1)):
            for path in [*apt.glob('*'), *apt.glob('*/*')]:
                if path.is_file():
                    path.unlink()
            for name, text in files.items():
                (apt / name).write_text(text)
            result = shell('apt_sources\n', 'apt_sources', replace=(('/etc/apt', str(apt)),))
            with self.subTest(apt=files):
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertRegex(result.stdout if status == 0 else result.stderr,
                                 '^[0-9a-f]{64}\n$' if status == 0 else 'The host has no apt source')
        # B2: an installed host that serves another release needs --upgrade; one that serves this release keeps its port
        # and memory reserve; an incomplete install stops the script; a new install needs its administrator.
        layout = hard / 'layout'
        installed = (f'DEZK_RELEASE={layout}/runtime/releases/{"c" * 40}/source\nDEZK_RUN_PARENT=/var/lib/dezk/run\n'
                     f'DEZK_OPTIONS="--state-root {layout}/state --port 18500 --host-memory-reserve-gib 6 --duration 86400"\n')
        other = installed.replace('c' * 40, 'e' * 40)
        for case, options, files, status, expected in (
                ('fresh', 'admin_email=a@b', {}, 0, 'world=\n'),
                ('fresh without an administrator', '', {}, 1, 'A new install needs --admin-email'),
                ('fresh upgrade', 'upgrade=1', {}, 1, 'No install to upgrade'),
                ('same release', '', {'config': installed}, 0, 'port=18500 reserve=6 world=1'),
                ('same release, same port', 'port=18500 port_given=1', {'config': installed}, 0, 'port=18500 reserve=6 world=1'),
                ('same release, other port', 'port=18443 port_given=1', {'config': installed}, 1, 'This install uses --port 18500'),
                ('same release, other reserve', 'reserve=4 reserve_given=1', {'config': installed}, 1,
                 'This install uses --memory-reserve-gib 6'),
                ('same release, other manifest', '', {'config': installed, 'ready': 'z' * 64}, 1,
                 f'This host serves release {"c" * 40} from another release manifest than the one of this bundle'),
                ('same release, no stage', '', {'config': installed, 'ready': None}, 1, 'or its stage is not complete'),
                ('other release', '', {'config': other}, 1,
                 f'This host serves release {"e" * 40}. To change it to release {"c" * 40}, run the script again with --upgrade.'),
                ('other release, upgrade', 'upgrade=1', {'config': other}, 0, 'world=1'),
                ('configuration only', 'admin_email=a@b', {'config': installed, 'world': False}, 1, 'This host holds an incomplete install'),
                ('world only', 'admin_email=a@b', {}, 1, 'This host holds an incomplete install'),
                # S-f of an internal merge request: an earlier upgrade with no end in its journal stops a rerun and an upgrade, until the
                # operator marks it as resolved.
                ('unfinished upgrade', '', {'config': installed, 'upgrade': 'unfinished'}, 1,
                 f'An earlier upgrade did not finish: {layout}/upgrades/1-x. Its rollback failed'),
                ('unfinished upgrade, upgrade', 'upgrade=1', {'config': other, 'upgrade': 'unfinished'}, 1,
                 'mark that upgrade as resolved with: sudo touch'),
                ('resolved upgrade', '', {'config': installed, 'upgrade': 'resolved'}, 0, 'port=18500 reserve=6 world=1')):
            shutil.rmtree(layout, ignore_errors=True)
            (layout / 'etc').mkdir(parents=True)
            if 'config' in files:
                (layout / 'etc/community.env').write_text(files['config'])
            if files.get('world', True) and (files or case == 'world only'):
                (layout / 'state/profiles').mkdir(parents=True)
                (layout / 'state/profiles/control-plane.json').write_text('{}')
            if 'upgrade' in files:
                (layout / 'upgrades/1-x').mkdir(parents=True)
                (layout / 'upgrades/1-x/journal.jsonl').write_text(''.join(json.dumps(dict(step=step, outcome=outcome, **detail)) + '\n' for step, outcome, detail in (
                    ('preflight', 'succeeded', {'previous': 'e', 'release': 'c'}), ('migrate', 'failed', {}),
                    ('activate', 'failed', {}), ('rollback', 'failed', {}))))
                if files['upgrade'] == 'resolved':
                    (layout / 'upgrades/1-x/resolved').touch()
            if files.get('ready', 'm' * 64):
                (layout / f'runtime/releases/{"c" * 40}').mkdir(parents=True)
                (layout / f'runtime/releases/{"c" * 40}/.ready').write_text(files.get('ready', 'm' * 64))
            result = shell(f'CONFIG={layout}/etc/community.env\nSTATE_ROOT={layout}/state\nRUNTIME_ROOT={layout}/runtime\n'
                           f'UPGRADES={layout}/upgrades\nPG_DATABASE=dezk_community\ncommit={"c" * 40}\nmanifest={"m" * 64}\nport=18443 reserve=4 port_given= reserve_given=\n'
                           f'upgrade= admin_email= synthetic=0 key_file= model=() world_exists=\n{options}\n'
                           'check_layout\necho "port=$port reserve=$reserve world=$world_exists"\n',
                           'unfinished_upgrade', 'installed_option', 'check_layout')
            with self.subTest(case=case):
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn(expected, result.stdout if status == 0 else result.stderr)
        # S1: every option is checked before the host check, so before a change; a model key file is a root-only regular
        # file in a folder that only root can write, read with no link followed, and kept until the install succeeds.
        for argv, refusal in ((['--model-base-url', 'http://m'], 'Give --model-base-url and --model together'),
                              (['--model', 'm'], 'Give --model-base-url and --model together'),
                              (['--loopback-model', '--model-base-url', 'http://m', '--model', 'm'], 'not both'),
                              (['--model-kind', 'openai'], '--model-kind needs --model-base-url'),
                              (['--model-base-url', 'http://m', '--model', 'm', '--model-kind', 'x'], '--model-kind is ollama'),
                              (['--model-base-url', 'm', '--model', 'm'], 'an http:// or https:// address'),
                              (['--model-key-file', '/k'], '--model-key-file needs --model-key-env'),
                              (['--upgrade', '--port', '18500'], 'An upgrade keeps the port'),
                              (['--port', '70000'], 'from 1 to 65535'),
                              (['--public-origin', 'http://dezk.example.test'], 'an HTTPS address'),
                              (['--public-origin', 'https://user@dezk.example.test'], 'an HTTPS address'),
                              (['--public-origin', 'https://dezk.example.test/path'], 'an HTTPS address'),
                              (['--public-origin', 'https://dezk.example.test:65536'], 'from 1 to 65535'),
                              (['--upgrade', '--public-origin', 'https://dezk.example.test'], 'keeps the installed'),
                              (['--manifest-sha256', 'abc'], '64 lowercase hex digits'),
                              (['--model-base-url', 'http://m', '--model', 'm', '--model-key-env', 'PATH'],
                               '--model-key-env PATH is a name that the script or a command uses'),
                              (['--model-base-url', 'http://m', '--model', 'm', '--model-key-env', 'KEY'],
                               'Run as root|supports Ubuntu|No /dev/kvm|No bundle directory')):
            result = subprocess.run(['bash', str(SCRIPTS / 'dezk_community_install.sh'), str(hard / 'none'), *argv],
                                    capture_output=True, text=True, timeout=30, env={'PATH': '/usr/bin:/bin', 'KEY': 'k'})
            with self.subTest(argv=argv):
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertRegex(result.stderr, refusal)
        keys = hard / 'keys'
        keys.mkdir()
        (keys / 'link').symlink_to(keys / 'key')
        for change, status, expected in (('', 0, 'key=secret-key'), ('mode', 1, 'mode 0600'), ('link', 1, 'or a link'),
                                         ('folder', 1, f'only root can write; {keys} is not'),
                                         ('ancestor', 1, f'only root can write; {hard} is not'),
                                         ('no folder', 1, f'The folder {keys}/none of --model-key-file does not exist'),
                                         ('empty', 1, 'at most 64 KiB'), ('replaced', 0, 'is not the file that the script read')):
            (keys / 'key').write_text('\n' if change == 'empty' else 'secret-key\n')
            (keys / 'key').chmod(0o644 if change == 'mode' else 0o600)
            keys.chmod(0o770 if change == 'folder' else 0o700)
            hard.chmod(0o777 if change == 'ancestor' else 0o755)
            path = keys / {'link': 'link', 'no folder': 'none/key'}.get(change, 'key')
            # After the read, a writer puts another file at the name; the script then keeps it.
            replace_file = f'mv {keys}/other {keys}/key\n' if change == 'replaced' else ''
            (keys / 'other').write_text('other\n')
            result = shell(f'key_env=KEY key_file={path} key= key_id= world_exists=\nread_model_key\necho "key=$key"\n'
                           f'{replace_file}remove_key_file\n', 'read_model_key', 'remove_key_file',
                           replace=(('st_uid != 0', 'st_uid != os.getuid()'), ("if folder == '/':", f"if folder == '{root}':")))
            with self.subTest(key=change):
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn(expected, result.stdout if status == 0 else result.stderr)
                # The script deletes the key file only after a read, and only the file that it read.
                self.assertEqual((keys / 'key').exists(), change != '', change)
        hard.chmod(0o755)
        # B4: one host lock for each run, taken after the host check and before the bundle copy, the first change; a
        # second run refuses while the first one holds it.
        lock = hard / 'run/upgrade.lock'
        self.assertEqual(shell(f'LOCK={lock}\ntake_lock\necho locked\n', 'take_lock').stdout, 'locked\n')
        with lock.open('w') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            result = shell(f'LOCK={lock}\ntake_lock\necho locked\n', 'take_lock')
        self.assertEqual(result.returncode, 1)
        self.assertIn('Another install or upgrade runs on this host', result.stderr)
        main = installer[installer.rindex('\ncheck_host\n'):]
        self.assertLess(main.index('take_lock'), main.index('verify_bundle'))
        # S4: the installer waits for a ready line of a root process that names the run root of the new start, and then
        # for an active unit; a stale line, an unchanged run root or a stopped unit is not ready.
        (tools / 'journalctl').write_text('#!/bin/sh\necho "journalctl $*" >> "$LOG"\nprintf "%s\\n" "$LINES"\n'
                                         'exit "${JOURNAL_STATUS:-0}"\n')
        (tools / 'journalctl').chmod(0o755)
        for present in (False, True):
            if present:
                access.touch()
            else:
                access.unlink(missing_ok=True)
            for lines, without_file, with_file in ready_cases:
                result = shell(f'ready_line "{this_run}" 0\n', 'ready_line',
                               env={'PATH': f'{tools}:/usr/bin:/bin', 'LINES': lines, 'LOG': str(root / 'systemctl.log')})
                with self.subTest(reader='installer', lines=lines, present=present):
                    self.assertEqual(result.returncode, 0 if (with_file if present else without_file) else 1)
        result = shell(f'ready_line "{this_run}" 0\n', 'ready_line',
                       env={'PATH': f'{tools}:/usr/bin:/bin', 'LINES': modern, 'LOG': str(root / 'systemctl.log'), 'JOURNAL_STATUS': '1'})
        self.assertEqual(result.returncode, 1)
        (hard / 'run-root').write_text('/r/1\n')
        for lines, before, active, status in (('Dezk is ready. Run root: /r/1', '/r/0', 0, 0),
                                              ('Dezk is ready. Run root: /r/0', '/r/0', 0, 1),
                                              ('Dezk is ready. Run root: /r/1', '/r/1', 0, 1),
                                              ('Dezk is ready. Run root: /r/1', '/r/0', 3, 1)):
            (root / 'systemctl.log').unlink(missing_ok=True)
            result = shell(f'RUN_ROOT_FILE={hard}/run-root\nUNIT=u\nwait_ready {before} 0\necho "ready $ready_run"\n',
                           'ready_line', 'wait_ready', replace=(('seq 1 180', 'seq 1 2'), ('sleep 5', ':')),
                           env={'PATH': f'{tools}:/usr/bin:/bin', 'LINES': lines, 'ACTIVE': str(active),
                                'LOG': str(root / 'systemctl.log')})
            with self.subTest(lines=lines, before=before, active=active):
                self.assertEqual((result.returncode, result.stdout), (status, 'ready /r/1\n' if status == 0 else ''),
                                 result.stderr)
                journal = [line for line in (root / 'systemctl.log').read_text().splitlines() if line.startswith('journalctl -q')]
                self.assertTrue(all('_UID=0' in line.split() for line in journal))
                self.assertEqual(bool(journal), before != '/r/1')

    def test_quick_setup(self):
        import subprocess
        root = Path(self.enterContext(TemporaryDirectory()))
        installer = (SCRIPTS / 'dezk_community_install.sh').read_text()
        # The quick setup (scripts/dezk_quick_setup.sh) against a fake release and a fake Ollama catalog: it runs the
        # installer with the chosen model and no self-computed --manifest-sha256, and a download that differs from
        # SHA256SUMS stops it before the installer runs.
        import hashlib
        import http.server
        import json
        import tarfile
        import threading
        quick = root / 'quick-setup'
        files, tools, home = quick / 'release', quick / 'tools', quick / 'home'
        for folder in (files / 'smoke', tools, home):
            folder.mkdir(parents=True)
        bundle = quick / 'dezk-community-1.0'
        bundle.mkdir()
        (bundle / 'community.json').write_text(json.dumps({'files': {
            f'community/smoke/{name}': {'source': f'https://example.test/smoke/{name}'}
            for name in ('ubuntu-24.04.squashfs', 'vmlinux-6.18.44')}}))
        (bundle / 'dezk_community_install.sh').write_text(
            '#!/bin/bash\n[ "${1:-}" = --help ] && { echo "usage: BUNDLE --admin-email E"; exit 0; }\n'
            'test -s community/smoke/ubuntu-24.04.squashfs && printf "%s\\n" "$@" > "$INSTALLED"\n')
        (bundle / 'dezk_community_install.sh').chmod(0o755)
        with tarfile.open(files / 'dezk-community-1.0.tar.gz', 'w:gz') as archive:
            archive.add(bundle, arcname=bundle.name)
        for name, data in (('desktop.squashfs', b'desktop'), ('vmlinux-6.18.44', b'kernel'),
                           ('smoke/ubuntu-24.04.squashfs', b'smoke'), ('smoke/vmlinux-6.18.44', b'smoke kernel')):
            (files / name).write_bytes(data)
        (files / 'SHA256SUMS').write_text(''.join(
            f'{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n'
            for path in (files / 'dezk-community-1.0.tar.gz', files / 'desktop.squashfs', files / 'vmlinux-6.18.44',
                         bundle / 'community.json')))
        (tools / 'curl').write_text(
            '#!/bin/bash\nout= url=\nwhile [ $# -gt 0 ]; do case "$1" in -o) out=$2; shift 2;; '
            '--proto|--proto-redir) shift 2;; -*) shift;; *) url=$1; shift;; esac; done\n'
            'case "$url" in https://github.com/dezk-ai/dezk/releases/download/v1/*) src=$FAKE/${url##*/};; '
            'https://example.test/smoke/*) src=$FAKE/smoke/${url##*/};; *) exit 22;; esac\n'
            '[ -f "$src" ] || exit 22\nif [ -n "$out" ]; then cp "$src" "$out"; else cat "$src"; fi\n')
        (tools / 'sudo').write_text('#!/bin/bash\n[ "$1" = -v ] && exit 0\nexec "$@"\n')
        for tool in ('curl', 'sudo'):
            (tools / tool).chmod(0o755)

        class Catalog(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({'models': [{'name': 'qwen-test:1b'}]}).encode()
                self.send_response(200 if self.path == '/api/tags' else 404)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Catalog)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        catalog = f'http://127.0.0.1:{server.server_address[1]}'
        installed = quick / 'installed'
        for case, tamper in (('verified', False), ('differs from SHA256SUMS', True)):
            if tamper:
                (files / 'desktop.squashfs').write_bytes(b'changed')
            result = subprocess.run(
                ['bash', str(SCRIPTS / 'dezk_quick_setup.sh'), 'v1'], input=f'4\n{catalog}\n1\nadmin@example.test\n',
                capture_output=True, text=True, timeout=60,
                env={'PATH': f'{tools}:/usr/bin:/bin', 'HOME': str(home), 'FAKE': str(files), 'INSTALLED': str(installed)})
            with self.subTest(case=f'quick setup {case}'):
                if tamper:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('FAILED', result.stdout + result.stderr)
                    self.assertFalse(installed.exists())
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(installed.read_text().splitlines(),
                                     ['.', '--admin-email', 'admin@example.test', '--model-kind', 'ollama',
                                      '--model-base-url', catalog, '--model', 'qwen-test:1b'])
                    installed.unlink()
        # A staging that an earlier run began and did not finish is removed and staged again; an unready release
        # folder that no run began is refused and kept.
        import shutil
        import tempfile
        releases = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'releases'
        release, marker = releases / ('c' * 40), releases / ('.staging-' + 'c' * 40)
        begin = (f'set -euo pipefail\nlog() {{ :; }}\nfail() {{ echo "$*" >&2; exit 1; }}\n'
                 f'{shell_function(installer, "begin_staging")}begin_staging {release}\n')
        for case, marked, code in (('unfinished', True, 0), ('foreign', False, 1), ('absent', False, 0)):
            releases.mkdir(exist_ok=True)
            marker.unlink(missing_ok=True)
            if case == 'absent':
                shutil.rmtree(release)
            else:
                (release / 'source').mkdir(parents=True, exist_ok=True)
            if marked:
                marker.touch()
            result = subprocess.run(['bash', '-c', begin], capture_output=True, text=True, timeout=30)
            with self.subTest(staging=case):
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual(release.exists(), case == 'foreign')
                self.assertEqual(marker.exists(), code == 0)
                if code:
                    self.assertIn('no earlier run of this script began it', result.stderr)

    def test_adr_gate_and_agent_review(self):
        import importlib.util
        import subprocess
        import sys as _sys
        if str(SCRIPTS) not in _sys.path:
            _sys.path.insert(0, str(SCRIPTS))
        import check_adr_gate

        head_sha = 'a' * 40
        stale_sha = 'b' * 40
        bot_ok = {'commit_id': head_sha, 'state': 'APPROVED', 'author_association': 'CONTRIBUTOR',
                  'user': {'login': 'dezk-claude[bot]', 'type': 'Bot'}, 'submitted_at': '2026-12-21T01:00:00Z', 'id': 1}
        ext_ok = {'commit_id': head_sha, 'state': 'APPROVED', 'author_association': 'COLLABORATOR',
                  'user': {'login': 'outside', 'type': 'User'}, 'submitted_at': '2026-12-21T02:00:00Z', 'id': 2}
        human_stale = {'commit_id': stale_sha, 'state': 'APPROVED', 'author_association': 'MEMBER',
                       'user': {'login': 'dangerg', 'type': 'User'}, 'submitted_at': '2026-12-21T03:00:00Z', 'id': 3}
        human_ok = {'commit_id': head_sha, 'state': 'APPROVED', 'author_association': 'MEMBER',
                    'user': {'login': 'dangerg', 'type': 'User'}, 'submitted_at': '2026-12-21T04:00:00Z', 'id': 4}
        human_dismissed = {'commit_id': head_sha, 'state': 'DISMISSED', 'author_association': 'MEMBER',
                           'user': {'login': 'dangerg', 'type': 'User'}, 'submitted_at': '2026-12-21T05:00:00Z', 'id': 5}
        human_same_req = {'commit_id': head_sha, 'state': 'CHANGES_REQUESTED', 'author_association': 'MEMBER',
                          'user': {'login': 'dangerg', 'type': 'User'}, 'submitted_at': '2026-12-21T05:30:00Z', 'id': 6}
        human_req = {'commit_id': head_sha, 'state': 'CHANGES_REQUESTED', 'author_association': 'OWNER',
                     'user': {'login': 'owner', 'type': 'User'}, 'submitted_at': '2026-12-21T06:00:00Z', 'id': 7}
        self.assertFalse(check_adr_gate.maintainer_approved([bot_ok, ext_ok, human_stale], head_sha))
        self.assertTrue(check_adr_gate.maintainer_approved([bot_ok, human_ok], head_sha))
        self.assertFalse(check_adr_gate.maintainer_approved([human_ok, human_dismissed], head_sha))
        self.assertFalse(check_adr_gate.maintainer_approved([human_ok, human_same_req], head_sha))
        self.assertFalse(check_adr_gate.maintainer_approved([human_ok, human_req], head_sha))

        # The GitHub review workflow ships in this repository's .github only; a tree that holds this test elsewhere
        # does not run that workflow, so it has no script to check.
        post = SCRIPTS.parent / '.github/agent-review/post.py'
        if not post.exists():
            return
        post_spec = importlib.util.spec_from_file_location('agent_review_post', post)
        agent_review_post = importlib.util.module_from_spec(post_spec)
        post_spec.loader.exec_module(agent_review_post)
        repo = 'dezk-ai/dezk'
        base_pull = {
            'draft': False, 'auto_merge': None, 'user': {'login': 'dezk-gemini[bot]'},
            'head': {'repo': {'full_name': repo}}, 'labels': [],
        }
        self.assertTrue(agent_review_post.should_enable_auto_merge(base_pull, repo))
        self.assertFalse(agent_review_post.should_enable_auto_merge(dict(base_pull, draft=True), repo))
        self.assertFalse(agent_review_post.should_enable_auto_merge(dict(base_pull, auto_merge={'enabled_by': {}}), repo))
        self.assertFalse(agent_review_post.should_enable_auto_merge(dict(base_pull, head={'repo': {'full_name': 'fork/dezk'}}), repo))
        self.assertFalse(agent_review_post.should_enable_auto_merge(dict(base_pull, user={'login': 'KrzysztofStaron'}), repo))
        self.assertFalse(agent_review_post.should_enable_auto_merge(dict(base_pull, labels=[{'name': 'agent::hold'}]), repo))

        with TemporaryDirectory() as adr_repo:
            adr_root = Path(adr_repo)
            subprocess.run(['git', 'init', '-q'], cwd=adr_root, check=True)
            git_env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'GIT_AUTHOR_NAME': 't',
                       'GIT_AUTHOR_EMAIL': 't@e.test', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@e.test'}
            adr_dir = adr_root / 'docs/adr'
            adr_dir.mkdir(parents=True)
            (adr_dir / '0001-a.md').write_text('# One\n\n- Status: Accepted\n\nBody.\n')
            (adr_dir / '0002-b.md').write_text('# Two\n\n- Status: Accepted\n\nBody.\n')
            (adr_dir / '0003-c.md').write_text('# Three\n\n- Status: Proposed\n\nBody.\n')
            subprocess.run(['git', 'add', '.'], cwd=adr_root, env=git_env, check=True)
            subprocess.run(['git', 'commit', '-q', '-m', 'base'], cwd=adr_root, env=git_env, check=True)
            base_rev = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=adr_root, text=True).strip()
            (adr_dir / '0003-c.md').write_text('# Three\n\n- Status: Proposed\n\nEdited prose.\n')
            subprocess.run(['git', 'add', '.'], cwd=adr_root, env=git_env, check=True)
            subprocess.run(['git', 'commit', '-q', '-m', 'prose'], cwd=adr_root, env=git_env, check=True)
            prose_rev = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=adr_root, text=True).strip()
            self.assertEqual(check_adr_gate.adr_reasons(check_adr_gate.git_changes(base_rev, prose_rev, cwd=adr_root)), [])
            (adr_dir / '0001-a.md').rename(adr_dir / '0001-renamed.md')
            (adr_dir / '0002-b.md').unlink()
            (adr_dir / '0003-c.md').write_text('# Three\n\n- Status: Accepted\n\nEdited prose.\n')
            (adr_dir / '0004-new.md').write_text('# Four\n\n- Status: Proposed\n\nNew.\n')
            subprocess.run(['git', 'add', '-A'], cwd=adr_root, env=git_env, check=True)
            subprocess.run(['git', 'commit', '-q', '-m', 'adr changes'], cwd=adr_root, env=git_env, check=True)
            head_rev = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=adr_root, text=True).strip()
            self.assertEqual(
                sorted(check_adr_gate.adr_reasons(check_adr_gate.git_changes(base_rev, head_rev, cwd=adr_root))),
                [
                    'docs/adr/0001-a.md is renamed to docs/adr/0001-renamed.md.',
                    'docs/adr/0002-b.md is removed.',
                    'docs/adr/0003-c.md changes its Status line.',
                    'docs/adr/0004-new.md is a new decision record.',
                ],
            )

        gql_calls = []
        agent_review_post.enable_auto_merge(
            'PR_node_1', head_sha, 'tok',
            caller=lambda m, p, t, payload: gql_calls.append((m, p, t, payload)) or {'data': {'enablePullRequestAutoMerge': {}}},
        )
        self.assertEqual(gql_calls[0][:3], ('POST', '/graphql', 'tok'))
        self.assertEqual(gql_calls[0][3]['variables'], {'id': 'PR_node_1', 'head': head_sha})
        self.assertIn('expectedHeadOid: $head', gql_calls[0][3]['query'])
        with self.assertRaises(ValueError):
            agent_review_post.enable_auto_merge('PR_node_1', head_sha, 'tok',
                                                caller=lambda *a: {'errors': [{'message': 'blocked'}]})
