"""The build facts file, its writer, and its closed reader."""
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from control_plane import build_info

REPOSITORY = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location('write_build_info', REPOSITORY / 'scripts' / 'write_build_info.py')
writer = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(writer)


class BuildInfoTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_writer_records_the_pyproject_version_commit_and_build(self):
        output = self.root / 'build-info.json'
        values = writer.facts(REPOSITORY, environment={'BUILD_NUMBER': '4321'}, at='2026-10-20T13:03:46Z')
        writer.write(output, values)
        self.assertEqual(output.stat().st_mode & 0o777, 0o644)
        read = build_info.read(output)
        self.assertEqual(read['version'], writer.version(REPOSITORY))
        self.assertEqual(read['build'], '4321')
        commit = subprocess.run(['git', '-C', str(REPOSITORY), 'rev-parse', '--short=9', 'HEAD'],
                                capture_output=True, text=True).stdout.strip()
        if commit:
            self.assertEqual(read['commit'], commit)
        self.assertEqual(read['built_at'], '2026-10-20T13:03:46Z')
        self.assertEqual(set(read), {'version', 'build', 'commit', 'built_at'})
        # Note: an install's About box reads the release builder's file. Each version that the builder
        # assigns reads back, also a labelled build of the same day (2026.11.27.4-dev on the Community VM, or -rc).
        spec = importlib.util.spec_from_file_location('release_bundle', REPOSITORY / 'scripts' / 'release_bundle.py')
        bundle = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bundle)
        from datetime import datetime, timezone
        day = datetime(2026, 11, 27, 0, 43, 12, tzinfo=timezone.utc)
        for suffix in ('', '-dev', '-rc'):
            registry = self.root / f'versions{suffix}.json'
            for commit in 'ab':
                version, built_at = bundle.assign_version(registry, commit * 40, day, suffix)
                facts = self.root / f'release-info-{commit}{suffix}.json'
                facts.write_text(json.dumps({'schema': 1, 'version': version, 'build': '1', 'commit': commit * 9,
                                             'built_at': built_at}))
                self.assertEqual(build_info.shown(build_info.read(facts))['version'], version)
        self.assertEqual(version, '2026.11.27.2-rc')
        # The writer leaves out what it cannot read.
        source = self.root / 'not-a-repository'
        source.mkdir()
        values = writer.facts(source, environment={}, at='2026-10-20T13:03:46Z')
        self.assertEqual(values, {'built_at': '2026-10-20T13:03:46Z'})
        self.assertNotIn('deployment', values)

    def test_reader_gives_none_for_a_missing_large_or_broken_file(self):
        empty = {name: None for name in build_info.PATTERNS}
        self.assertEqual(build_info.read(self.root / 'missing.json'), empty)
        # An install has only the release file; a dev copy's own file wins where it exists.
        with mock.patch.object(build_info, 'DEFAULT_PATH', self.root / 'build-info.json'), \
                mock.patch.object(build_info, 'RELEASE_PATH', self.root / 'release-info.json'), \
                mock.patch.dict(os.environ, {build_info.ENVIRONMENT: ''}):
            self.assertEqual(build_info.path(), self.root / 'release-info.json')
            (self.root / 'build-info.json').write_text('{}')
            self.assertEqual(build_info.path(), self.root / 'build-info.json')
        broken = self.root / 'broken.json'
        broken.write_text('{not json')
        self.assertEqual(build_info.read(broken), empty)
        large = self.root / 'large.json'
        large.write_text(json.dumps({'version': '0.1.0', 'padding': 'x' * build_info.MAXIMUM_BYTES}))
        self.assertEqual(build_info.read(large), empty)
        self.assertEqual(build_info.shown({}), {name: build_info.NOT_RECORDED for name in build_info.PATTERNS})
