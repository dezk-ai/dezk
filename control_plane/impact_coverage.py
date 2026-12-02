"""Per-test-module coverage for the merge-train test selection map (ADR 0214).

The nightly CI run sets TEST_IMPACT_DIR. Each shard then records which
project source files every test module executed, as a coverage context named
after the test module. Class and module fixtures run in their own module's
context. Code that runs in a child process is not recorded; the selection adds
test modules that name a changed module for that reason.

The map is a workflow input, not a security boundary. A missing, stale or
invalid map makes the merge train run the complete suite.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ('control_plane', 'publication', 'schema_authority', 'scripts', 'tenancy', 'workspaces')
MAP_VERSION = 1


class ImpactRecorder:
    def __init__(self, directory, name):
        import coverage
        # The sys.monitoring core records a line once per process, so a later
        # test module would never see the shared code it runs. The C tracer
        # records each line in every context that executes it.
        os.environ['COVERAGE_CORE'] = 'ctrace'
        Path(directory).mkdir(parents=True, exist_ok=True)
        self._coverage = coverage.Coverage(
            data_file=str(Path(directory) / f'impact.{name}'),
            source=[str(ROOT / package) for package in PACKAGES], branch=False)
        self._context = None

    def start(self):
        self._coverage.start()

    def switch(self, module):
        if module != self._context:
            self._context = module
            self._coverage.switch_context(module)

    def stop(self):
        self._coverage.stop()
        self._coverage.save()

    def suite_class(self, base=unittest.TestSuite):
        recorder = self

        class ImpactSuite(base):
            def _handleModuleFixture(self, test, result):
                recorder.switch(type(test).__module__)
                return super()._handleModuleFixture(test, result)

            def _tearDownPreviousClass(self, test, result):
                previous = getattr(result, '_previousTestClass', None)
                if previous is not None:
                    recorder.switch(previous.__module__)
                return super()._tearDownPreviousClass(test, result)

            def _handleClassSetUp(self, test, result):
                recorder.switch(type(test).__module__)
                return super()._handleClassSetUp(test, result)

            def run(self, result, debug=False):
                start_test = result.startTest

                def started(test):
                    recorder.switch(type(test).__module__)
                    return start_test(test)

                result.startTest = started
                try:
                    return super().run(result, debug)
                finally:
                    result.startTest = start_test

        return ImpactSuite


def build_map(data_files, commit, root=ROOT):
    """Combine shard data into {source path: [test module, ...]} for the selector."""
    import coverage
    data = coverage.CoverageData(no_disk=True)
    for path in data_files:
        part = coverage.CoverageData(basename=str(path))
        part.read()
        data.update(part)
    modules = sorted(context for context in data.measured_contexts() if context)
    index = {module: number for number, module in enumerate(modules)}
    files = {}
    for measured in sorted(data.measured_files()):
        path = Path(measured).resolve()
        if not path.is_relative_to(root):
            continue
        relative = path.relative_to(root).as_posix()
        data.set_query_contexts(None)
        contexts = set()
        for names in data.contexts_by_lineno(measured).values():
            contexts.update(name for name in names if name)
        if contexts:
            files[relative] = sorted(index[name] for name in contexts)
    return {
        'version': MAP_VERSION,
        'commit': commit,
        'created': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'modules': modules,
        'files': files,
    }


def main(argv):
    from argparse import ArgumentParser

    parser = ArgumentParser(description=build_map.__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('commit')
    parser.add_argument('output', type=Path)
    parser.add_argument('--require-group', action='append', default=[])
    args = parser.parse_args(argv[1:])
    data_files = sorted(args.directory.glob('impact.*'))
    if not data_files:
        raise SystemExit(f'No impact coverage data in {args.directory}.')
    groups = {path.name.split('.')[1] for path in data_files}
    missing = sorted(set(args.require_group) - groups)
    if missing:
        raise SystemExit(f'Missing impact coverage for {", ".join(missing)}.')
    result = build_map(data_files, args.commit)
    args.output.write_text(json.dumps(result, separators=(',', ':')))
    print(f"Impact map: {len(result['files'])} source files, {len(result['modules'])} test modules.")


if __name__ == '__main__':
    import sys
    main(sys.argv)
