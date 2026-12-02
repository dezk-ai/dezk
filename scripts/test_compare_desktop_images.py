"""The image comparison reports content differences and classifies each one.

The tests build two small trees as an ordinary user and never touch a real image.
"""
import io
import json
import marshal
import os
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import SimpleTestCase

from scripts.compare_desktop_images import classify, compare, inventory, main


class CompareDesktopImagesTests(SimpleTestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.reference = Path(self.directory.name) / 'reference'
        self.candidate = Path(self.directory.name) / 'candidate'
        for root in (self.reference, self.candidate):
            (root / 'opt/app').mkdir(parents=True)
            (root / 'opt/app/run.sh').write_text('#!/bin/sh\n')
            (root / 'opt/app/run.sh').chmod(0o755)
            (root / 'opt/app/current').symlink_to('run.sh')
            (root / 'var/log').mkdir(parents=True)
            (root / 'proc').mkdir()

    def report(self):
        return compare(inventory(self.reference), inventory(self.candidate))


    def test_missing_and_extra_paths_name_their_side(self):
        (self.reference / 'opt/app/old.py').write_text('old')
        (self.candidate / 'opt/app/new.py').write_text('new')
        different = self.report()['different']
        self.assertEqual(different['opt/app/old.py']['only_in'], 'reference')
        self.assertEqual(different['opt/app/new.py']['only_in'], 'candidate')

    def test_logs_are_expected_with_a_reason(self):
        (self.candidate / 'var/log/dpkg.log').write_text('2026-10-02 install')
        report = self.report()
        self.assertIn('var/log/dpkg.log', report['expected'])
        self.assertTrue(report['expected']['var/log/dpkg.log']['reason'])
        self.assertEqual(report['different'], {})

    def write_bytecode(self, root, header_time, code):
        cache = root / 'opt/app/__pycache__'
        cache.mkdir(exist_ok=True)
        path = cache / 'run.cpython-312.pyc'
        path.write_bytes(b'\xcb\r\r\n\0\0\0\0' + header_time + b'\0\0\0\0' + marshal.dumps(code))
        return 'opt/app/__pycache__/run.cpython-312.pyc'

    def bytecode_report(self):
        return compare(inventory(self.reference), inventory(self.candidate),
                       roots=(self.reference, self.candidate))

    def test_bytecode_with_only_a_new_source_timestamp_is_expected(self):
        code = compile('x = 1', 'run.py', 'exec')
        self.write_bytecode(self.reference, b'\0\0\0\0', code)
        path = self.write_bytecode(self.candidate, b'\1\2\3\4', code)
        report = self.bytecode_report()
        self.assertEqual(report['different'], {})
        self.assertIn('timestamp', report['expected'][path]['reason'])

    def test_bytecode_with_different_code_stays_different(self):
        self.write_bytecode(self.reference, b'\0\0\0\0', compile('x = 1', 'run.py', 'exec'))
        path = self.write_bytecode(self.candidate, b'\0\0\0\0', compile('x = 2', 'run.py', 'exec'))
        self.assertIn(path, self.bytecode_report()['different'])
        # Without the roots the tool reads no bytecode and explains nothing.
        self.assertIn(path, self.report()['different'])


    def test_bytecode_with_only_marshal_reference_flags_is_expected(self):
        code = compile('x = "same"', 'run.py', 'exec')
        self.write_bytecode(self.reference, b'\0\0\0\0', code)
        path = self.write_bytecode(self.candidate, b'\0\0\0\0', code)
        body = (self.candidate / path).read_bytes()
        # Version 1 marshal writes no reference flags but loads to the same code.
        (self.candidate / path).write_bytes(body[:16] + marshal.dumps(code, 1))
        self.assertNotEqual(body, (self.candidate / path).read_bytes())
        report = self.bytecode_report()
        self.assertEqual(report['different'], {})
        self.assertIn('reference flags', report['expected'][path]['reason'])


    def test_command_writes_json_and_fails_on_unexplained_differences(self):
        (self.candidate / 'opt/app/run.sh').write_text('changed')
        output = Path(self.directory.name) / 'report.json'
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = main([str(self.reference), str(self.candidate), '--json', str(output)])
        self.assertEqual(code, 1)
        self.assertIn('different opt/app/run.sh: sha256,size', stdout.getvalue())
        self.assertIn('opt/app/run.sh', json.loads(output.read_text())['different'])
        (self.candidate / 'opt/app/run.sh').write_text('#!/bin/sh\n')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main([str(self.reference), str(self.candidate)]), 0)
