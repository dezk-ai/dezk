"""Phase timing for one ordinary full-train shard. Budget timers remain those of unittest.

CPU time covers the shard's Python process, including its threads. Cgroup CPU
counter deltas cover the process's cgroup, which can be shared by all workers
in a test job container. Module fixtures and asyncio runner teardown are
included in the unattributed wall time.
"""
from collections import Counter, defaultdict
from contextlib import contextmanager, suppress
import json
from pathlib import Path, PurePosixPath
from time import perf_counter, process_time
from unittest.mock import patch

from django.test import SimpleTestCase


CPU_COUNTERS = ('nr_periods', 'nr_throttled', 'throttled_usec')


def cpu_counters():
    """Read only the current process's cgroup v2 counters, when available."""
    try:
        group = next(line[3:] for line in Path('/proc/self/cgroup').read_text().splitlines()
                     if line.startswith('0::/'))
        if '..' in PurePosixPath(group).parts:
            return None
        path = Path('/sys/fs/cgroup', group.lstrip('/'), 'cpu.stat')
        values = dict(line.split() for line in path.read_text().splitlines())
        return path, {key: int(values[key]) for key in CPU_COUNTERS}
    except (OSError, KeyError, StopIteration, ValueError):
        return None


def cpu_delta(before, after):
    if before is not None and after is not None and before[0] == after[0]:
        delta = {key: after[1][key] - before[1][key] for key in CPU_COUNTERS}
        if min(delta.values()) >= 0:
            return delta
    return None


def outside_case(row):
    return row['class_setup_wall_s'] + row['class_cleanup_wall_s'] + row['django_outer_wall_s'] - row['django_case_wall_s']


def rounded(row):
    return {key: round(value, 6) for key, value in row.items()}


def profiled_suite(base):
    class PhaseSuite(base):
        @contextmanager
        def phase(self, cls, name):
            start_wall, start_cpu = perf_counter(), process_time()
            try:
                yield
            finally:
                wall, cpu = perf_counter() - start_wall, process_time() - start_cpu
                self.phases[cls][f'{name}_wall_s'] += wall
                self.phases[cls][f'{name}_worker_cpu_s'] += cpu

        def _handleClassSetUp(self, case, result):
            cls = type(case)
            if getattr(result, '_previousTestClass', None) is cls:
                return super()._handleClassSetUp(case, result)
            with self.phase(cls, 'class_setup'):
                return super()._handleClassSetUp(case, result)

        def _tearDownPreviousClass(self, case, result):
            prior = getattr(result, '_previousTestClass', None)
            if prior is None or type(case) is prior:
                return super()._tearDownPreviousClass(case, result)
            with self.phase(prior, 'class_cleanup'):
                return super()._tearDownPreviousClass(case, result)

        def run(self, result, debug=False):
            self.phases = defaultdict(Counter)
            start_test, add_duration = result.startTest, result.addDuration
            django_setup_and_call = SimpleTestCase._setup_and_call
            active_case, case_cpu_at = None, None

            def start(case):
                nonlocal active_case, case_cpu_at
                start_test(case)
                active_case, case_cpu_at = case, process_time()

            def duration(case, elapsed):
                cpu = process_time() - case_cpu_at if active_case is case else 0
                row = self.phases[type(case)]
                row['case_wall_s'] += elapsed
                row['case_worker_cpu_s'] += cpu
                if isinstance(case, SimpleTestCase):
                    row['django_case_wall_s'] += elapsed
                    row['django_case_worker_cpu_s'] += cpu
                add_duration(case, elapsed)

            suite_result = result

            def django_case(case, result, debug=False):
                if result is not suite_result:
                    return django_setup_and_call(case, result, debug)
                with self.phase(type(case), 'django_outer'):
                    return django_setup_and_call(case, result, debug)

            before = cpu_counters()
            start_wall, start_cpu = perf_counter(), process_time()
            try:
                with (patch.object(result, 'startTest', start), patch.object(result, 'addDuration', duration),
                      patch.object(SimpleTestCase, '_setup_and_call', django_case)):
                    return super().run(result, debug)
            finally:
                wall, cpu = perf_counter() - start_wall, process_time() - start_cpu
                try:
                    self.report(result, wall, cpu, cpu_delta(before, cpu_counters()))
                except Exception as error:
                    # Preserve the test result even when diagnostics fail.
                    with suppress(OSError):
                        print('SHARD_PHASE_REPORT_ERROR', type(error).__name__, flush=True)

        def report(self, result, wall, cpu, throttling):
            totals = Counter()
            for row in self.phases.values():
                totals.update(row)
            totals['suite_wall_s'] = wall
            totals['suite_worker_cpu_s'] = cpu
            totals['django_outside_case_wall_s'] = totals['django_outer_wall_s'] - totals['django_case_wall_s']
            totals['django_outside_case_worker_cpu_s'] = (
                totals['django_outer_worker_cpu_s'] - totals['django_case_worker_cpu_s'])
            totals['unattributed_wall_s'] = wall - totals['case_wall_s'] - outside_case(totals)
            classes = sorted(self.phases, key=lambda cls: outside_case(self.phases[cls]), reverse=True)[:10]
            report = {'tests_run': result.testsRun, 'totals': rounded(totals), 'largest_outer_classes': [
                {'class': f'{cls.__module__}.{cls.__qualname__}',
                 'outside_case_wall_s': round(outside_case(self.phases[cls]), 6), **rounded(self.phases[cls])}
                for cls in classes], 'worker_cgroup_cpu_delta': throttling}
            print('SHARD_PHASE_REPORT', json.dumps(report), flush=True)

    return PhaseSuite
