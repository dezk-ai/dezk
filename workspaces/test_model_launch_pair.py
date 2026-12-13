"""Closed reader behavior and private-file checks, without service construction."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from . import model_launch_pair as pair
from .operator_records import digest


class ModelLaunchPairTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.state = Path(self.directory.name)
        (self.state / 'pins').mkdir(mode=0o700)

    def value(self, service, schema=1):
        result = dict(schema=schema, service=service, runtime_profile='/private/unused',
                      binding={'synthetic': 'not database admission'}, operator='operator:fixture')
        if service == 'model-ledger':
            result.update(operator_profile='/private/operator', allocation_root='/private/allocation')
        else:
            result['profile_sha256'] = 'a' * 64
        if service == 'reviewer-execution':
            result['operator_profile'] = '/private/operator'
        return result

    def install(self, service, schema=1):
        value = self.value(service, schema)
        pin = self.state / 'pins' / (service + '-database.json')
        marker = self.state / (service + '.postgresql-required.json')
        for path, data in ((pin, value), (marker, dict(schema=schema, service=service, launch_sha256=digest(value)))):
            path.write_text(json.dumps(data))
            path.chmod(0o600)
        return pin, marker, value

    def read(self, service, reader, **kwargs):
        with patch.object(pair.os, 'geteuid', return_value=kwargs.pop('uid', 0)):
            return pair.read_model_launch_pair(self.state, service, read_record=reader, **kwargs)

    def test_each_closed_service_and_an_extension_service_return_same_checked_record(self):
        # An extension's launcher names its own service with its pin fields; it cannot change an open service's.
        own = {1: pair._BASE | {'profile_sha256'}}
        for service, options in [('model-ledger', {}), ('host-model-gate', {}), ('reviewer-execution', {}),
                                 ('extension-service', {'fields': own})]:
            with self.subTest(service=service):
                pin, marker, value = self.install(service)
                wanted = dict(schema=1, service=service, launch_sha256=digest(value))
                calls = []
                def reader(path, *, _calls=calls, _value=value, _pin=pin, _wanted=wanted):
                    _calls.append(path)
                    return _value if path == _pin else _wanted
                self.assertIs(self.read(service, reader, **options), value)
                self.assertEqual(calls, [pin, marker])
        for service, fields in [('extension-service', None), ('host-model-gate', own), ('extension-service', {}),
                                ('extension-service', {1: {'schema'}})]:
            with self.subTest(service=service, fields=fields), self.assertRaises(ValueError):
                self.read(service, lambda path: self.fail('No record read is permitted.'), fields=fields)

    def test_absent_pair_has_no_reads_but_nonroot_and_unknown_service_refuse(self):
        def unread(path):
            self.fail('No record read is permitted.')
        self.assertIsNone(self.read('host-model-gate', unread))
        for service, uid in [('host-model-gate', 1000), ('other-service', 0), (None, 0), (True, 0)]:
            with self.subTest(service=service, uid=uid), self.assertRaises(ValueError):
                self.read(service, unread, uid=uid)
        with patch.object(pair.os, 'geteuid', return_value=0), self.assertRaises(ValueError):
            pair.read_model_launch_pair('relative-state', 'host-model-gate', read_record=unread)

    def test_every_partial_pair_including_dangling_link_refuses_before_read(self):
        for name in ('pins/host-model-gate-database.json', 'host-model-gate.postgresql-required.json'):
            path = self.state / name
            for dangling in (False, True):
                with self.subTest(name=name, dangling=dangling):
                    if dangling:
                        path.symlink_to(self.state / 'missing-target')
                    else:
                        path.touch()
                    try:
                        with self.assertRaises(ValueError):
                            self.read('host-model-gate', lambda p: self.fail('Partial pair must not be read.'))
                    finally:
                        path.unlink()

    def test_invalid_pin_shapes_and_identity_refuse_before_marker_read(self):
        for service in ('model-ledger', 'host-model-gate', 'reviewer-execution'):
            pin, marker, value = self.install(service)
            variants = [[], {**value, 'schema': True}, {**value, 'schema': 2}, {**value, 'service': 'other'},
                        {**value, 'operator': ''}, {**value, 'extra': 1}, {k: v for k, v in value.items() if k != 'binding'}]
            for wrong in variants:
                with self.subTest(service=service, wrong=wrong):
                    calls = []
                    def reader(path, *, _calls=calls, _pin=pin, _wrong=wrong):
                        _calls.append(path)
                        self.assertEqual(path, _pin)
                        return _wrong
                    with self.assertRaises(ValueError):
                        self.read(service, reader)
                    self.assertEqual(calls, [pin])

    def test_changed_pin_field_and_extra_marker_field_refuse(self):
        pin, marker, value = self.install('host-model-gate')
        for wrong in ({'schema': 1, 'service': 'host-model-gate', 'launch_sha256': 'f' * 64},
                      {'schema': True, 'service': 'host-model-gate', 'launch_sha256': digest(value)},
                      {'schema': 1, 'service': 'host-model-gate', 'launch_sha256': digest(value), 'extra': 1}):
            with self.subTest(marker=wrong), self.assertRaises(ValueError):
                self.read('host-model-gate', lambda path, *, _wrong=wrong: value if path == pin else _wrong)
        changed = {**value, 'binding': {'changed': True}}
        with self.assertRaises(ValueError):
            self.read('host-model-gate', lambda path: changed if path == pin else json.loads(marker.read_text()))

    def test_exact_reader_failure_is_preserved_at_each_record(self):
        pin, marker, value = self.install('host-model-gate')
        for fail_path in (pin, marker):
            failure = OSError('original protected reader refusal')
            calls = []
            def reader(path, *, _calls=calls, _fail_path=fail_path, _failure=failure):
                _calls.append(path)
                if path == _fail_path:
                    raise _failure
                return value
            with self.subTest(fail_path=fail_path), self.assertRaises(OSError) as caught:
                self.read('host-model-gate', reader)
            self.assertIs(caught.exception, failure)
            self.assertEqual(calls, [pin] if fail_path == pin else [pin, marker])

    @skipUnless(os.geteuid() == 0, 'Real protected-root record policies require private root files.')
    def test_original_protected_readers_keep_file_and_directory_refusals(self):
        from .alert_selection import read_private
        from .model_ledger_launch import root_directory
        from .runtime_postgresql_profile import read_root_record
        pin, marker, value = self.install('host-model-gate')
        def legacy(path):
            root_directory(pin.parent)
            return read_private(path, 12345, root_only=True)
        for reader in (legacy, read_root_record):
            with self.subTest(reader=reader.__name__):
                self.assertEqual(self.read('host-model-gate', reader), value)
                for victim in (pin, marker):
                    original = victim.read_text()
                    mutations = [lambda *, _victim=victim, _original=original: _victim.write_text(_original[:-1] + ',"schema":1}'),
                                 lambda *, _victim=victim: _victim.write_text(' ' * 16385), lambda *, _victim=victim: _victim.chmod(0o640),
                                 lambda *, _victim=victim: os.chown(_victim, 12345, -1)]
                    for mutate in mutations:
                        try:
                            mutate()
                            with self.assertRaises(ValueError):
                                self.read('host-model-gate', reader)
                        finally:
                            os.chown(victim, 0, -1)
                            victim.write_text(original)
                            victim.chmod(0o600)
                    alias = self.state / 'alias'
                    victim.rename(alias)
                    try:
                        victim.symlink_to(alias)
                        with self.assertRaises(ValueError):
                            self.read('host-model-gate', reader)
                    finally:
                        victim.unlink()
                        alias.rename(victim)
                    hardlink = self.state / 'hardlink'
                    os.link(victim, hardlink)
                    try:
                        with self.assertRaises(ValueError):
                            self.read('host-model-gate', reader)
                    finally:
                        hardlink.unlink()
                    # Replace after the original reader's lstat and before its open.
                    # The original reader's descriptor identity check must still refuse.
                    real_open = os.open
                    replaced = []
                    retained = self.state / 'before-read'
                    def replace_on_open(path, *args, _victim=victim, _replaced=replaced, _retained=retained,
                                        _original=original, _real_open=real_open, **kwargs):
                        if Path(path) == _victim and not _replaced:
                            _victim.rename(_retained)
                            _victim.write_text(_original)
                            _victim.chmod(0o600)
                            _replaced.append(True)
                        return _real_open(path, *args, **kwargs)
                    try:
                        with patch.object(os, 'open', side_effect=replace_on_open), self.assertRaises(ValueError):
                            self.read('host-model-gate', reader)
                        self.assertEqual(replaced, [True])
                    finally:
                        if retained.exists():
                            victim.unlink()
                            retained.rename(victim)
        # Retain the stricter legacy pins-directory rule; do not replace that reader.
        pin.parent.chmod(0o750)
        try:
            with self.assertRaises(ValueError):
                self.read('host-model-gate', legacy)
            self.assertEqual(self.read('host-model-gate', read_root_record), value)
        finally:
            pin.parent.chmod(0o700)
