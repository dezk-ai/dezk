"""Sharded Django test runner for CI: discover once, run one slice.

Several test modules import fixture classes from sibling test modules. Django's
single-process run de-duplicates those, but separate processes given module
labels would each run the imported class again. Discovering the complete
suite in every shard and keeping only this shard's slice preserves the exact
de-duplicated set. Sharding is by test module name so a module's tests share a
process. This runner has no effect unless TEST_SHARD_INDEX and
TEST_SHARD_COUNT are both set.
CI also separates real-deadline restore and lease-sensitive TLS composition tests from ordinary shards.
ADR 0214 moves migration-history tests to their own group.

Every run also gets a private temporary directory in memory when /dev/shm has
room. The private SQLite stores commit with synchronous FULL, and on a disk
each fsync dominated the suite; on tmpfs an fsync costs nothing while the files,
their modes, and their reopening stay real. An explicit TMPDIR is kept.
"""
from functools import cache
import json
import os
from pathlib import Path
import re
import shutil
import socketserver
import sys
import tempfile
import unittest
import zlib

from django.test import override_settings
from django.test.runner import DiscoverRunner

from workspaces.plugins import plugins
from control_plane import dezk_env

# The once-a-minute query volume report is for running services.
dezk_env.put(os.environ, 'DEZK_QUERY_VOLUME', '0')


RESTORE_DEADLINE_MODULES = frozenset({
    # The restore observation window and desktop timing comparisons failed
    # under eight ordinary shards in jobs 250405/250485.
    # Run complete modules serially; keep every assertion and deadline.
    'workspaces.test_desktop_gateway',
})

# ADR 0214: these modules and classes replay migration history or compare
# generated schema artifacts. They took about 520 s of the ordinary group on
# 2026-10-27 (job 287665). The ADR 0214 amendment of 2026-10-28 runs
# all of them on ci::full and in the nightly impact map only; a migration or
# migration tooling change runs the ones that name the changed file.
MIGRATION_HISTORY_LABELS = frozenset({
    'control_plane.test_compatible_squash',
    # Owner decision 2026-11-27: installs below an earlier upgrade baseline (tenancy 0165) no longer
    # upgrade, so the 0019-0022, 0155-0156 and 0165 history tests were removed.
})

# An internal issue, owner decision 2026-10-29: slow PostgreSQL qualifications that a change
# rarely touches. A merge train leaves them out unless it has ci::full; main,
# scheduled and ci::full pipelines run them in their usual required groups.
# ServiceSchemaMigrationTests runs in the migration-history job only, so a full
# run does not repeat it in the TLS job.
POSTGRESQL_NIGHTLY_LABELS = frozenset()

TEST_MODULE_GROUPS = (None, 'ordinary', 'restore-deadline', 'migration-history', 'impact-map')


def labelled(test, labels):
    module = type(test).__module__
    return module in labels or f'{module}.{type(test).__qualname__}' in labels


def migration_history(test):
    return labelled(test, MIGRATION_HISTORY_LABELS)


ROOT = Path(__file__).resolve().parents[1]


@cache
def separate_postgresql_labels(root=ROOT):
    """The labels that a separate PostgreSQL CI job runs, with the
    verified-TLS CA, a protected root profile or a real-deadline phase. The
    ordinary group runs on PostgreSQL too and leaves them out, so a test runs
    in one job only. The CI fragments of every group are the one source."""
    labels = set()
    if not (root / '.gitlab').is_dir():
        # docs/editions.md: the dezk repository has its own CI, with no separate PostgreSQL groups.
        return frozenset()
    for path in sorted((root / '.gitlab/postgresql-selections').glob('*.json')):
        labels.update(label for _order, label in json.loads(path.read_text())['tests'])
    if not labels:
        raise ValueError('The separate PostgreSQL CI selections are missing.')
    return frozenset(labels)


def separate_postgresql(test):
    labels, parts = separate_postgresql_labels(), test.id().split('.')
    return any('.'.join(parts[:end]) in labels for end in range(2, len(parts) + 1))


def postgresql_nightly_runs(environ=os.environ):
    """Only a merge train without ci::full leaves the nightly labels out; any
    other or unknown pipeline runs them."""
    if environ.get('CI_MERGE_REQUEST_EVENT_TYPE') != 'merge_train':
        return True
    return 'ci::full' in environ.get('CI_MERGE_REQUEST_LABELS', '').split(',')


def in_group(test, group):
    """ordinary: the default PostgreSQL shards, without the tests of the
    separate PostgreSQL jobs. impact-map: every test outside
    restore-deadline, the separate PostgreSQL jobs and the PostgreSQL nightly
    labels, for the nightly coverage map; those jobs need their own fixtures
. None: every test."""
    module = type(test).__module__
    if group is None:
        return True
    if group == 'restore-deadline':
        return module in RESTORE_DEADLINE_MODULES
    if module in RESTORE_DEADLINE_MODULES:
        return False
    if group == 'impact-map':
        return not separate_postgresql(test) and not labelled(test, POSTGRESQL_NIGHTLY_LABELS)
    if group == 'migration-history':
        return migration_history(test)
    return not migration_history(test) and not separate_postgresql(test)


# Four-shard timings on 2026-10-22 placed every module of eight seconds or
# more, largest first, on the least loaded shard after the hashed remainder.
# Keep the rest on the stable hash so newly added modules need no manifest edit.
# The last two entries evened the shards after the faster password hasher.
FOUR_SHARD_OVERRIDES = {
    'workspaces.test_chat_service': 2,
    'publication.test_idle_maintenance': 3,
    'publication.test_node_sources': 0,
    'publication.test_renewals': 2,
    'workspaces.test_bot_effects': 3,
    'tenancy.test_connector_catalog': 1,
    'workspaces.test_guardian_readiness': 2,
    'workspaces.test_world_provisioning': 3,
    'tenancy.test_sign_in': 1,
    # The protected PostgreSQL job's four shards ran 154, 358, 441 and 175 s
    # in job 288056 (2026-10-27). Its modules of seven seconds or more are
    # placed largest first on the least loaded shard, after SPLIT_MODULES.
    'workspaces.test_controller_execution': 2,
    'workspaces.test_node_process_schema': 1,
    'workspaces.test_connector_database_delivery': 0,
}

# One module held 277 s of the protected job's 986 s in job 288056. Its tests
# are dealt round-robin across the shards instead of keeping the module on one.
# Each test uses the shard's private databases and reserved service uids.
SPLIT_MODULES = frozenset({
})

# Six-shard placements. The ordinary entries come from a local six-shard
# PostgreSQL run of the ordinary group (2026-10-29, load about 18):
# modules of four seconds or more, largest first, on the least loaded shard
# after the hashed remainder and the fixed verified-TLS entries.
# The verified-TLS PostgreSQL entries keep their job 281578 placement.
SIX_SHARD_OVERRIDES = {
    'workspaces.test_bot_effects': 0,
    'workspaces.test_chat_service': 0,
    'workspaces.test_model_worker_postgresql': 2,
    'workspaces.test_model_ledger_postgresql': 4,
    'control_plane.test_database_profile': 2,
    'workspaces.test_world_provisioning': 3,
    'publication.test_fingerprint_sweep': 1,
    'publication.test_publisher_query_counts': 5,
    'publication.test_node_poll': 3,
    'tenancy.test_model_endpoints': 1,
    'publication.test_node_network': 2,
    'tenancy.test_company_drawer': 4,
    'workspaces.test_network_observation_postgresql': 2,
    'publication.test_authority_changes': 4,
    'workspaces.test_desktop_node_authority': 5,
    'workspaces.test_model_endpoint': 2,
    # Verified-TLS PostgreSQL selection.
    'workspaces.test_conversation_records_current': 0,
    'workspaces.test_room_store': 5,
    'workspaces.test_bot_store': 2,
    'workspaces.test_schedule_store': 3,
    'workspaces.test_browser_execution': 4,
    'workspaces.test_connector_call_schema': 5,
    'workspaces.test_namespace_retirement': 4,
    'workspaces.test_skill_store': 3,
    'workspaces.test_mcp_approval_schema': 1,
    'workspaces.test_controller_execution': 4,
    'workspaces.test_controller_repair_audit': 3,
    'publication.test_idle_maintenance': 1,
    'publication.test_node_sources': 2,
    'publication.test_renewals': 4,
    'tenancy.test_connector_catalog': 2,
    'tenancy.test_connector_routes': 4,
    'publication.test_content_cadence': 4,
}


def _with_plugin_groups():
    """docs/editions.md: the commercial edition's plugin adds the CI test groups of its own modules."""
    global RESTORE_DEADLINE_MODULES, MIGRATION_HISTORY_LABELS, POSTGRESQL_NIGHTLY_LABELS, SPLIT_MODULES
    global FOUR_SHARD_OVERRIDES, SIX_SHARD_OVERRIDES
    for groups in plugins('test_groups'):
        RESTORE_DEADLINE_MODULES |= groups.RESTORE_DEADLINE_MODULES
        MIGRATION_HISTORY_LABELS |= groups.MIGRATION_HISTORY_LABELS
        POSTGRESQL_NIGHTLY_LABELS |= groups.POSTGRESQL_NIGHTLY_LABELS
        SPLIT_MODULES |= groups.SPLIT_MODULES
        FOUR_SHARD_OVERRIDES = {**FOUR_SHARD_OVERRIDES, **groups.FOUR_SHARD_OVERRIDES}
        SIX_SHARD_OVERRIDES = {**SIX_SHARD_OVERRIDES, **groups.SIX_SHARD_OVERRIDES}


_with_plugin_groups()

def shard_for_module(module, count):
    if count == 6 and module in SIX_SHARD_OVERRIDES:
        return SIX_SHARD_OVERRIDES[module]
    if count == 4 and module in FOUR_SHARD_OVERRIDES:
        return FOUR_SHARD_OVERRIDES[module]
    return zlib.crc32(module.encode()) % count


def migration_history_durations():
    path = ROOT / '.gitlab/migration-history-durations.json'
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def migration_history_shard(tests, index, count):
    durations = migration_history_durations()

    def seconds(test):
        # The median measured duration is a fair estimate for an unknown case.
        return durations.get(test.id(), 41)

    shards = [[] for _ in range(count)]
    loads = [0] * count
    for test in sorted(tests, key=lambda test: (-seconds(test), test.id())):
        shard = min(range(count), key=loads.__getitem__)
        shards[shard].append(test)
        loads[shard] += seconds(test)
    return sorted(shards[index], key=lambda test: test.id())


def _tests(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _tests(item)
        else:
            yield item


MEMORY_ROOT = '/dev/shm'
# The full suite peaked at about 430 MB across eight shards on 2026-10-10.
MEMORY_FREE_BYTES = 1 << 30


def memory_temp_root(root=MEMORY_ROOT, free_bytes=MEMORY_FREE_BYTES):
    """A new private directory on tmpfs, or None to keep the default."""
    if os.environ.get('TMPDIR'):
        return None
    try:
        if shutil.disk_usage(root).free < free_bytes:
            return None
        # A short name: tests put Unix sockets under it, limited to 107 bytes.
        return tempfile.mkdtemp(prefix='ap-', dir=root)
    except OSError:
        return None



FRONTEND_INCLUDES = ('tenancy/templates/tenancy/chat_assets.html', 'tenancy/templates/tenancy/security_assets.html',
                     'tenancy/templates/tenancy/page_frame_assets.html', 'tenancy/templates/tenancy/desktop_frame.html')
FRONTEND_STATIC = 'tenancy/static'
# ADR 0224: the build also stages the page compiler for the model worker.
PAGE_COMPILER_MANIFEST = '.artifacts/page-compiler/manifest.json'
_STATIC_REFERENCE = re.compile(r"""\{%\s*static\s+['"]([^'"]+)['"]\s*%\}""")


def frontend_built(root):
    """Each generated include exists and names at least one bundle, and every
    bundle it names exists under the static directory, and the page compiler is staged."""
    static = (root / FRONTEND_STATIC).resolve()
    # frontend/stage-page-compiler.mjs only stages the Linux native TypeScript compiler on Linux hosts.
    if sys.platform.startswith('linux') and not (root / PAGE_COMPILER_MANIFEST).is_file():
        return False
    for name in FRONTEND_INCLUDES:
        include = root / name
        if not include.is_file():
            return False
        references = _STATIC_REFERENCE.findall(include.read_text(encoding='utf-8', errors='replace'))
        if not references:
            return False
        for reference in references:
            bundle = (static / reference).resolve()
            if not bundle.is_relative_to(static) or not bundle.is_file():
                return False
    return True


def ensure_frontend_build(root=None):
    """The built frontend is not in git (2026-10-11); pages include its generated
    script tags. Build it once when a checkout has none, or when an include
    names a bundle that is missing, so the suite renders the real include. A
    stale build is rebuilt by the browser tests, not here."""
    import subprocess
    from pathlib import Path
    root = Path(root or Path(__file__).resolve().parents[1])
    if frontend_built(root):
        return False
    npm = shutil.which('npm')
    if npm is None:
        raise RuntimeError('The frontend is not built and npm is missing: run '
                           'npm --prefix frontend ci && npm --prefix frontend run build.')
    if not (root / 'frontend/node_modules').is_dir():
        subprocess.run([npm, '--prefix', str(root / 'frontend'), 'ci', '--no-audit', '--no-fund'], check=True)
    subprocess.run([npm, '--prefix', str(root / 'frontend'), 'run', 'build'], check=True)
    if not frontend_built(root):
        raise RuntimeError('The frontend build did not write the bundles that its includes name.')
    return True


TEST_PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
TEST_SERVE_POLL_SECONDS = 0.01


class ShardedRunner(DiscoverRunner):
    def load_tests_for_label(self, label, discover_kwargs):
        try:
            return super().load_tests_for_label(label, discover_kwargs)
        except unittest.SkipTest as error:
            # Explicit loading must retain the same skip as module discovery.
            # Traceback metadata resolves class/method labels without importing
            # the optional module again after its failed first import.
            modules = []
            trace = error.__traceback__
            while trace is not None:
                name = trace.tb_frame.f_globals.get('__name__')
                if isinstance(name, str) and (label == name or label.startswith(name + '.')):
                    modules.append(name)
                trace = trace.tb_next

            @unittest.skip(str(error))
            class SkippedLabel(unittest.TestCase):
                def runTest(self):
                    pass

                def id(self):
                    return label

            SkippedLabel.__module__ = max(modules, key=len, default=label)
            return self.test_suite([SkippedLabel()])

    def setup_test_environment(self, **kwargs):
        if 'TEST_SHARD_INDEX' not in os.environ:
            ensure_frontend_build()
        self._impact = None
        if os.environ.get('TEST_IMPACT_DIR'):
            from .impact_coverage import ImpactRecorder
            self._impact = ImpactRecorder(os.environ['TEST_IMPACT_DIR'], '{}.{}'.format(
                os.environ.get('TEST_MODULE_GROUP', 'all'), os.environ.get('TEST_SHARD_INDEX', '0')))
            self.test_suite = self._impact.suite_class(self.test_suite)
            self._impact.start()
        self._memory_temp = memory_temp_root()
        if self._memory_temp is not None:
            # Child processes started by tests inherit the same directory.
            os.environ['TMPDIR'] = tempfile.tempdir = self._memory_temp
        super().setup_test_environment(**kwargs)
        # A production-strength hash costs about 90 ms; tests check behaviour, not hash strength.
        # Test sessions use one password path for every role; the guard's test turns it on.
        self._fast_hasher = override_settings(PASSWORD_HASHERS=TEST_PASSWORD_HASHERS, ADMIN_PASSWORD_SIGN_IN=True)
        self._fast_hasher.enable()
        self._fast_flush = os.environ.get('TEST_FAST_FLUSH') != '0'
        if self._fast_flush:
            from .test_database_flush import install
            install()
        # A server that serve_forever() runs sees shutdown() only at its next poll, 0.5 s by default.
        # Tests stop many servers that the code under test starts with the default, so they poll more often.
        # This changes only how soon a server stops, not what it serves.
        self._serve_poll = socketserver.BaseServer.serve_forever.__defaults__
        socketserver.BaseServer.serve_forever.__defaults__ = (TEST_SERVE_POLL_SECONDS,)
        # A test that forgets its patch never stops a service or changes a database of this computer.
        from testing.host_commands import HostCommandGuard
        self._host_commands = HostCommandGuard()
        self._host_commands.install()
        # A test may leave state in the audit emitter of an extension that the next test would see. So each
        # test starts without it, whatever ran before it in its shard.
        self._start_test = unittest.TestResult.startTest

        def start_test(result, test, start=self._start_test, guard=self._host_commands):
            guard.report_fixtures(result)
            from tenancy.audit_sink import reset_test_state
            reset_test_state()
            return start(result, test)
        unittest.TestResult.startTest = start_test
        self._stop_test = unittest.TestResult.stopTest

        def stop_test(result, test, stop=self._stop_test, guard=self._host_commands):
            guard.report(result, test)
            return stop(result, test)
        unittest.TestResult.stopTest = stop_test
        self._stop_run = unittest.TestResult.stopTestRun

        def stop_run(result, stop=self._stop_run, guard=self._host_commands):
            guard.report_fixtures(result)
            return stop(result)
        unittest.TestResult.stopTestRun = stop_run

    def get_databases(self, suite):
        databases = super().get_databases(suite)
        from django.db import connections
        # PostgreSQL fixtures on plain unittest cases connect to the default test
        # database by name. A selected shard of only those cases must create it.
        if connections['default'].vendor == 'postgresql':
            databases.setdefault('default', False)
        return databases

    def teardown_test_environment(self, **kwargs):
        self._fast_hasher.disable()
        socketserver.BaseServer.serve_forever.__defaults__ = self._serve_poll
        unittest.TestResult.startTest = self._start_test
        unittest.TestResult.stopTest = self._stop_test
        unittest.TestResult.stopTestRun = self._stop_run
        self._host_commands.uninstall()
        if self._fast_flush:
            from .test_database_flush import uninstall
            uninstall()
        super().teardown_test_environment(**kwargs)
        if self._impact is not None:
            self._impact.stop()
        if self._memory_temp is not None:
            shutil.rmtree(self._memory_temp, ignore_errors=True)
            os.environ.pop('TMPDIR', None)
            tempfile.tempdir = None

    def run_suite(self, suite, **kwargs):
        if os.environ.get('TEST_SHARD_PHASES') == '1' and self.parallel < 2:
            from testing.shard_phase_report import profiled_suite
            suite = profiled_suite(type(suite))(suite)
        return super().run_suite(suite, **kwargs)

    def build_suite(self, test_labels=None, **kwargs):
        suite = super().build_suite(test_labels, **kwargs)
        group = os.environ.get('TEST_MODULE_GROUP')
        if group not in TEST_MODULE_GROUPS:
            raise ValueError('Invalid test module group.')
        tests = [test for test in _tests(suite) if in_group(test, group)]
        if not postgresql_nightly_runs():
            tests = [test for test in tests if not labelled(test, POSTGRESQL_NIGHTLY_LABELS)]
        index, count = os.environ.get('TEST_SHARD_INDEX'), os.environ.get('TEST_SHARD_COUNT')
        if index is None or count is None:
            return self.test_suite(tests)
        index, count = int(index), int(count)
        if not 0 <= index < count:
            raise ValueError('Invalid test shard selection.')
        if group == 'migration-history':
            # Each case builds its own private database, so distribute cases
            # by duration even when several of them belong to the same module.
            return self.test_suite(migration_history_shard(tests, index, count))
        def dealt(test):
            # The impact-map run holds the migration-history tests too; one
            # module of them took 834 s on a single shard in job 288092.
            return (type(test).__module__ in SPLIT_MODULES
                    or (group == 'impact-map' and migration_history(test)))

        split = sorted(filter(dealt, tests), key=lambda test: test.id())
        kept = [test for test in tests if not dealt(test)
                and shard_for_module(type(test).__module__, count) == index]
        return self.test_suite(kept + split[index::count])
