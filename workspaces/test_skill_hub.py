import json
import os
import subprocess
import sys
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import SimpleTestCase

from .firecracker import ProviderDenied
from .skill_hub import (WORKER, SkillHub, SkillHubRefused, SkillHubUnavailable, bundled_web_hub_environment,
                        hub_config, hub_from_config)


def hub_index(signer, key, payload):
    """A signed hub index file, as the hub's publisher writes it (ADR 0247); the publisher is not in this edition."""
    import base64
    text = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
    return json.dumps({'key': key, 'payload': base64.b64encode(text).decode(),
                       'signature': base64.b64encode(signer.sign(text)).decode()}, sort_keys=True).encode()


def meta(name='pdf', identifier='anthropics/skills/skills/pdf'):
    return {'name': name, 'description': 'PDFs.', 'source': 'github', 'identifier': identifier, 'trust_level': 'trusted',
            'publisher': 'anthropics', 'installable': True, 'install_reason': ''}


def fetched(identifier='anthropics/skills/skills/pdf', **files):
    return {'name': 'pdf', 'description': 'PDFs.', 'identifier': identifier, 'source': 'github', 'trust_level': 'trusted',
            'scan_verdict': 'safe', 'files': {'SKILL.md': '---\nname: pdf\n---\nRead PDFs.', **files}, 'omitted': []}


class SkillHubAdapterTests(SimpleTestCase):
    def hub(self, reply):
        self.requests = []
        def worker(request):
            self.requests.append(request)
            return reply(request) if callable(reply) else reply
        return SkillHub(None, worker=worker)

    def test_search_returns_bounded_metadata_and_refuses_bad_queries(self):
        hub = self.hub({'ok': True, 'result': [meta(), meta('', 'x'), meta('other', 'skills-sh/o/r/other')]})
        self.assertEqual([item['name'] for item in hub.search('  pdf ')], ['pdf', 'other'])
        self.assertEqual(self.requests, [{'operation': 'search', 'query': 'pdf'}])
        for query in ('', ' ', 'x' * 257, None, 3):
            with self.subTest(query=query), self.assertRaises(ProviderDenied):
                hub.search(query)
        for reply in ({'ok': True, 'result': [meta()] * 11}, {'ok': True, 'result': [{'name': 'x'}]},
                      {'ok': True, 'result': [dict(meta(), extra=1)]},
                      {'ok': True, 'result': [dict(meta(), installable='yes')]},
                      {'ok': True, 'result': [dict(meta(), installable=False)]},
                      {'ok': True, 'result': [dict(meta(), publisher='x' * 65)]}, {'ok': True}, [], {'ok': False, 'error': ''}):
            with self.subTest(reply=str(reply)[:40]), self.assertRaises(SkillHubUnavailable):
                self.hub(reply).search('pdf')
        with self.assertRaises(SkillHubRefused):
            self.hub({'ok': False, 'error': 'Rate limited.'}).search('pdf')

    def test_fetch_returns_the_stores_bundle_shape_or_refuses(self):
        hub = self.hub({'ok': True, 'result': fetched(**{'scripts/a.py': 'print()'})})
        bundle = hub.fetch('anthropics/skills/skills/pdf')
        self.assertEqual(set(bundle), {'name', 'description', 'identifier', 'source', 'trust_level', 'scan_verdict', 'files', 'omitted'})
        self.assertEqual(sorted(bundle['files']), ['SKILL.md', 'scripts/a.py'])
        self.assertEqual(self.requests, [{'operation': 'fetch', 'identifier': 'anthropics/skills/skills/pdf'}])
        for identifier in ('', ' a/b', 'a b', 'x' * 257, None):
            with self.subTest(identifier=identifier), self.assertRaises(ProviderDenied):
                hub.fetch(identifier)
        with self.assertRaises(SkillHubRefused):
            self.hub({'ok': False, 'error': 'The skill scanner refused this skill: dangerous.'}).fetch('a/b/c')
        for reply in ({'ok': True, 'result': fetched('other/identifier')},          # the identifier must match
                      {'ok': True, 'result': {k: v for k, v in fetched().items() if k != 'omitted'}},
                      {'ok': True, 'result': dict(fetched(), files={'README.md': 'no skill file'})},
                      {'ok': True, 'result': dict(fetched(), files={'SKILL.md': 'x' * 70000})}):
            with self.subTest(reply=str(reply)[:40]), self.assertRaises(ProviderDenied):
                self.hub(reply).fetch('anthropics/skills/skills/pdf')

    def test_scan_takes_pasted_text_through_the_stores_bounds(self):
        hub = self.hub({'ok': True, 'result': {'scan_verdict': 'safe', 'trust_level': 'community'}})
        self.assertEqual(hub.scan('notes', {'SKILL.md': 'Keep notes.'}), {'scan_verdict': 'safe', 'trust_level': 'community'})
        self.assertEqual(self.requests, [{'operation': 'scan', 'name': 'notes', 'files': {'SKILL.md': 'Keep notes.'}}])
        for name, files in (('Bad Name', {'SKILL.md': 'x'}), ('notes', {'README.md': 'x'}), ('notes', {'SKILL.md': 'x' * 70000})):
            with self.subTest(name=name), self.assertRaises(ProviderDenied):
                hub.scan(name, files)
        with self.assertRaises(SkillHubRefused):
            self.hub({'ok': False, 'error': 'The skill scanner refused this skill: dangerous.'}).scan('notes', {'SKILL.md': 'x'})

    def test_configuration_is_closed_and_absent_means_no_hub(self):
        self.assertIsNone(hub_from_config(None))
        with TemporaryDirectory() as directory:
            release = Path(directory)
            source = release / 'source'
            hub = release / 'web-skill-hub/opt'
            self.assertEqual(bundled_web_hub_environment(source), {})
            (hub / 'hermes-agent').mkdir(parents=True)
            self.assertEqual(bundled_web_hub_environment(source), {})
            (hub / 'hermes-runtime/site-packages').mkdir(parents=True)
            self.assertEqual(bundled_web_hub_environment(source), {
                'SKILL_HUB_PYTHON': str(source / '.venv/bin/python'),
                'SKILL_HUB_SOURCE': str(hub / 'hermes-agent'),
                'SKILL_HUB_PACKAGES': str(hub / 'hermes-runtime/site-packages')})
            from scripts import release_bundle
            (release / 'artifacts').mkdir()
            image = release / 'artifacts/desktop.squashfs'
            image.write_bytes(b'fixture image')
            (source / 'workspaces').mkdir(parents=True)
            (source / 'workspaces/desktop_provider.py').write_text(
                f'COMMUNITY_ROOT_SHA = "{release_bundle.digest(image)}"\n')
            tools = hub / 'hermes-agent/tools'
            tools.mkdir()
            (tools / 'skills_hub_search.py').touch()
            module = tools / 'skills_hub_official.py'
            module.write_text('# Dependency from the pinned image\n')
            httpx = hub / 'hermes-runtime/site-packages/httpx'
            httpx.mkdir()
            (httpx / '__init__.py').touch()
            with patch.object(release_bundle.subprocess, 'run'):
                release_bundle.stage_web_skill_hub(release, source, release_bundle.OPEN)
            release_bundle.check_staged_web_skill_hub(release)
            module.unlink()
            with self.assertRaisesRegex(SystemExit, 'differs from the pinned extraction'):
                release_bundle.check_staged_web_skill_hub(release)
        good = {'python': '/usr/bin/python3', 'source': '/opt/hermes-agent', 'home': '/var/lib/x'}
        self.assertEqual(hub_config(good)['timeout'], 90.)
        self.assertEqual(hub_config({**good, 'packages': '/opt/p', 'timeout': 30})['timeout'], 30.)
        for value in ({**good, 'extra': 1}, {**good, 'python': 'python3'}, {k: v for k, v in good.items() if k != 'home'},
                      {**good, 'timeout': 0}, 'string'):
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                hub_config(value)
        with self.assertRaises(ProviderDenied):
            SkillHub(None)

    def test_the_worker_drops_to_the_configured_user_only_when_the_edge_is_root(self):
        with TemporaryDirectory() as directory:
            home = str(Path(directory) / 'hub')
            base = {'python': '/usr/bin/python3', 'source': '/opt/hermes-agent', 'home': home}
            # No user configured: the caller's own identity, whoever it is.
            command, options = SkillHub(base)._launch({'operation': 'search', 'query': 'x'})
            self.assertEqual(command[0], '/usr/bin/python3')
            self.assertNotIn('user', options)
            self.assertTrue(Path(home).is_dir())
            self.assertEqual(options['env']['HERMES_HOME'], home)
            self.assertNotIn('DJANGO_SECRET_KEY', options['env'])
            # A user configured but the caller is not root: the caller's own identity, no drop attempted.
            with patch('workspaces.skill_hub.os.geteuid', return_value=1000):
                _command, options = SkillHub({**base, 'user': 'nobody'})._launch({'operation': 'search', 'query': 'x'})
            self.assertNotIn('user', options)
            # Root with a user: the drop, the home owned by that user, and no supplementary groups.
            chowned = []
            with patch('workspaces.skill_hub.os.geteuid', return_value=0), \
                    patch('workspaces.skill_hub.os.chown', lambda path, uid, gid: chowned.append((str(path), uid, gid))), \
                    patch('workspaces.skill_hub.pwd.getpwnam', lambda name: type('P', (), {'pw_uid': 65534, 'pw_gid': 65534})()):
                _command, options = SkillHub({**base, 'user': 'nobody'})._launch({'operation': 'search', 'query': 'x'})
            self.assertEqual((options['user'], options['group'], options['extra_groups']), (65534, 65534, []))
            self.assertEqual(chowned, [(home, 65534, 65534)])
            # Root with a user that does not exist fails closed rather than running as root.
            with patch('workspaces.skill_hub.os.geteuid', return_value=0), self.assertRaises(SkillHubUnavailable):
                SkillHub({**base, 'user': 'no-such-user'})._launch({'operation': 'search', 'query': 'x'})
            for user in ('', 'bad user', 'x' * 33, 7):
                with self.subTest(user=user), self.assertRaises(ProviderDenied):
                    hub_config({**base, 'user': user})


class SkillHubWorkerMetadataTests(SimpleTestCase):
    def test_clawhub_search_preserves_owner_and_refuses_an_unknown_owner(self):
        import importlib.util
        from types import SimpleNamespace
        spec = importlib.util.spec_from_file_location('skill_hub_worker_under_test', WORKER)
        worker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(worker)
        parser = SimpleNamespace(_parse_identifier=lambda value: ('newspaper', None))
        with patch.dict('sys.modules', {'tools.skills_hub_clawhub': SimpleNamespace(ClawHubSource=parser)}):
            row = {'name': 'NewsPaper', 'description': 'Render news.', 'source': 'clawhub',
                   'identifier': 'newspaper', 'trust_level': 'community'}
            result = worker._meta({**row, 'extra': {'owner': 'publisher'}})
            self.assertEqual(result['identifier'], 'clawhub/publisher/skills/newspaper')
            self.assertEqual(result['publisher'], 'publisher')
            self.assertTrue(result['installable'])
            missing = worker._meta(row)
            self.assertFalse(missing['installable'])
            self.assertIn('publisher identity', missing['install_reason'])
        exact = worker._meta({'name': 'pdf', 'source': 'github', 'identifier': 'anthropics/skills/skills/pdf'})
        self.assertEqual(exact['identifier'], 'anthropics/skills/skills/pdf')
        self.assertEqual(exact['publisher'], 'anthropics')


class WorkerDescriptionTests(SimpleTestCase):
    """The worker reads a fetched skill's description as YAML, with the old reading as fallback."""

    def test_block_scalar_and_invalid_yaml_descriptions(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('skill_hub_worker_under_test', WORKER)
        worker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(worker)
        block = '---\nname: fly\ndescription: >-\n  Deploy to Fly.io.\n  Use when shipping.\n---\n# Fly\n'
        self.assertEqual(worker._description({'SKILL.md': block}), 'Deploy to Fly.io. Use when shipping.')
        self.assertEqual(worker._description({'SKILL.md': '---\ndescription: Notes: short\n---\n'}), 'Notes: short')
        self.assertEqual(worker._description({'SKILL.md': '# Title\nFirst line.\n'}), 'First line.')

        # ADR 0247: a scan needs only the guard, so the operations host runs it with no hub dependencies.
        import types
        guard = types.ModuleType('tools.skills_guard')
        guard.scan_skill = lambda path, source: types.SimpleNamespace(verdict='safe', trust_level='community', path=path)
        guard.should_allow_install = lambda result, force: (True, '')
        with patch.dict(sys.modules, {'tools': types.ModuleType('tools'), 'tools.skills_guard': guard}):
            self.assertEqual(worker.scan('fly', {'SKILL.md': block, 'notes/a.md': 'x'})['result']['scan_verdict'], 'safe')
        # ADR 0247: an install trusts a hub file only with a pinned key, a matching digest and a safe verdict.
        import base64
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        from . import skill_hub_contract as hub
        from .skill_store import bundle_digest
        signer = Ed25519PrivateKey.generate()
        keys = {'k1': base64.b64encode(signer.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()}
        files = {'SKILL.md': '---\nname: fly\ndescription: Fly.\n---\n'}
        entry = {'name': 'fly', 'description': 'Fly.', 'revision': 2, 'digest': bundle_digest(files), 'compatibility': 1}
        newer = {**entry, 'name': 'later', 'compatibility': hub.HUB_COMPATIBILITY + 1}
        index = hub_index(signer, 'k1', {'schema': hub.SCHEMA, 'skills': [entry, newer]})
        self.assertEqual(hub.index_entries(hub.opened(index, keys, hub.MAX_INDEX_BYTES)), [entry])
        bundle = {**entry, 'scan_verdict': 'safe', 'files': files}
        self.assertEqual(hub.hub_bundle(bundle, entry)['files'], files)
        wrapped = json.loads(index)
        wrapped['payload'] = base64.b64encode(b'{"schema":1,"skills":[]}').decode()
        for refused in (json.dumps(wrapped).encode(), hub_index(Ed25519PrivateKey.generate(), 'k1', {}),
                        hub_index(signer, 'other', {}), b'{', index + b' ' * hub.MAX_INDEX_BYTES):
            with self.assertRaises(hub.HubRefused):
                hub.opened(refused, keys, hub.MAX_INDEX_BYTES)
        for changed in ({'scan_verdict': 'caution'}, {'revision': 3}, {'files': {'SKILL.md': 'other'}},
                        {'files': {'../SKILL.md': 'x'}}):
            with self.assertRaises(hub.HubRefused):
                hub.hub_bundle({**bundle, **changed}, entry)
