"""ADR 0096: the tenant's plugin library, its archive and declaration rules, and the registry."""
import io
import json
import os
import stat
import zipfile
from pathlib import Path
from unittest import mock, skipUnless

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from workspaces.connector_endpoint_registry import ConnectorEndpointRegistry, django_company_plugins
from workspaces.firecracker import ProviderDenied
from workspaces.skill_hub import SkillHub
from workspaces.skill_store import bundle_digest
from .company_plugins import (current_company_plugins, plugins_for_subject, register_company_plugin,
                              set_company_plugin_enabled, unpack_archive, update_company_plugin)
from .models import CompanyPlugin
from testing.skill_test_fixtures import SkillCatalogFixture

FILES = {'plugin.yaml': 'name: lint-report\nversion: "1.0"\ndescription: Summarise lint results.\n',
         '__init__.py': 'def register(ctx):\n    pass\n'}
TOOL = {'name': 'lint_report', 'description': 'Summarise lint results for a path.', 'action_class': 'guest-local',
        'parameters': {'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path'],
                       'additionalProperties': False}}


def manifest(**changes):
    return {'declared_name': 'lint-report', 'version': '1.0', 'description': 'Summarise lint results.',
            'kind': 'standalone', 'requires_env': [], 'optional_env': [], 'capabilities': [],
            'python_dependencies': [], **changes}


def scanner(verdict='safe', findings=(), **manifest_changes):
    return lambda files: {'scan_verdict': verdict, 'scanner_version': 'plugin-guard-v1', 'findings': list(findings),
                          'manifest': manifest(**manifest_changes)}


def archive(files, *, wrap=None, link=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as target:
        for path, text in files.items():
            target.writestr(f'{wrap}/{path}' if wrap else path, text)
        if link:
            info = zipfile.ZipInfo(link)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            target.writestr(info, '/etc/passwd')
    return buffer.getvalue()


class CompanyPluginLibraryTests(SkillCatalogFixture):
    cutover_admin = True

    def add(self, member=None, files=FILES, tools=(TOOL,), hooks=('transform_tool_result',), scan=None, **options):
        return register_company_plugin(member or self.admin, files=dict(files), tools=[dict(t) for t in tools],
                                       hooks=list(hooks), scan=scan or scanner(), **options)


    def test_revisions_are_immutable_and_changes_keep_the_scanned_files(self):
        record = self.add(audience=[str(self.engineering.pk)])
        self.assertEqual((record.name, record.revision, record.version, record.digest, record.hooks),
                         ('lint-report', 1, '1.0', bundle_digest(FILES), ['transform_tool_result']))
        record.description = 'changed'
        with self.assertRaises(ValidationError):
            record.save()
        second = update_company_plugin(self.admin, record, tools=[], hooks=['post_tool_call'], audience='everyone',
                                       enabled=True)
        self.assertEqual((second.revision, second.digest, second.tools, second.audience), (2, record.digest, [], 'everyone'))
        with self.assertRaises(ValidationError):
            set_company_plugin_enabled(self.admin, record, False)  # not the current revision
        third = set_company_plugin_enabled(self.admin, second, False)
        self.assertEqual((third.revision, third.enabled, third.scan_verdict), (3, False, 'safe'))
        self.assertEqual([r.revision for r in current_company_plugins(self.company)], [3])
        with self.assertRaises(ValidationError):
            self.add(self.inside)  # a member is not an administrator

    def test_the_scan_and_manifest_decide_what_can_be_saved(self):
        with self.assertRaisesRegex(ValidationError, 'safety scanner is offline'):
            register_company_plugin(self.admin, files=FILES, tools=[TOOL], hooks=[], scan=None)
        finding = {'id': 'env_exfil', 'severity': 'high', 'file': '__init__.py', 'description': 'Reads the environment.'}
        with self.assertRaisesRegex(ValidationError, 'acknowledged'):
            self.add(scan=scanner('caution', [finding]))
        cautioned = self.add(scan=scanner('caution', [finding]), acknowledged=True)
        self.assertEqual((cautioned.scan_verdict, cautioned.acknowledged, cautioned.scan_findings),
                         ('caution', True, [finding]))
        refusals = {
            'must name': dict(declared_name=None),
            'standalone': dict(kind='exclusive'),
            'no secrets': dict(requires_env=['API_KEY']),
            'no secrets ': dict(optional_env=['TOKEN']),
            'capabilities': dict(capabilities=['tools.override']),
            'available on agent computers': dict(python_dependencies=['left-pad>=1']),
            # The guest runs Hermes 0.22.5, whose closure has no PyYAML (0.21.5 had it).
            "isn't available on agent computers": dict(python_dependencies=['PyYAML>=6']),
        }
        for message, changes in refusals.items():
            with self.subTest(message=message), self.assertRaisesRegex(ValidationError, message.strip()):
                self.add(scan=scanner(**changes))
        with self.assertRaises(ValidationError):  # the manifest names another plugin than the digest's owner may claim
            self.add(scan=scanner(declared_name='Bad Name'))
        pinned = self.add(scan=scanner(python_dependencies=['ruamel.yaml>=0.18']))  # in the pinned guest runtime
        self.assertEqual(pinned.revision, 2)

    def test_the_declared_surface_is_closed(self):
        cases = {
            'platform tool name': [{**TOOL, 'name': 'write_file'}],
            'platform tool name ': [{**TOOL, 'name': 'tool_call'}],
            'lowercase letters': [{**TOOL, 'name': 'connector.gitlab'}],
            'declared twice': [TOOL, TOOL],
            'action class': [{**TOOL, 'action_class': 'connector'}],
            'invalid parameter schema': [{**TOOL, 'parameters': {'type': 'blob'}}],
            'JSON object schema': [{**TOOL, 'parameters': {'type': 'string'}}],
            'needs a name': [{'name': 'x'}],
        }
        for message, tools in cases.items():
            with self.subTest(message=message), self.assertRaisesRegex(ValidationError, message.strip()):
                self.add(tools=tools)
        with self.assertRaisesRegex(ValidationError, 'Hooks are chosen'):
            self.add(hooks=['pre_llm_call'])
        with self.assertRaisesRegex(ValidationError, 'at least one tool or hook'):
            self.add(tools=[], hooks=[])
        self.add()
        other = {**FILES, 'plugin.yaml': FILES['plugin.yaml'].replace('lint-report', 'other')}
        with self.assertRaisesRegex(ValidationError, 'already declared by plugin lint-report'):
            self.add(files=other, scan=scanner(declared_name='other'))

    def test_a_subject_receives_everyones_plugins_and_their_teams_and_the_registry_answers_so(self):
        self.add()
        team = {**FILES, 'plugin.yaml': 'name: team-hooks\n'}
        self.add(files=team, tools=[], hooks=['post_tool_call'], audience=[str(self.engineering.pk)],
                 scan=scanner(declared_name='team-hooks'))
        off = {**FILES, 'plugin.yaml': 'name: off\n'}
        self.add(files=off, tools=[], hooks=['post_tool_call'], enabled=False, scan=scanner(declared_name='off'))
        self.assertEqual([r.name for r in plugins_for_subject(self.company, self.inside)], ['lint-report', 'team-hooks'])
        self.assertEqual([r.name for r in plugins_for_subject(self.company, self.outside)], ['lint-report'])
        plugins, plugin = django_company_plugins()
        registry = ConnectorEndpointRegistry(lambda tenant, provider: None, allowed_uids=[7],
                                             company_plugins=plugins, company_plugin=plugin)
        tenant = str(self.company.pk)
        answer = registry.handle({'action': 'company_plugins', 'tenant': tenant, 'subject': str(self.inside.pk)}, 7)
        self.assertEqual([(a['name'], a['revision']) for a in answer], [('lint-report', 1), ('team-hooks', 1)])
        self.assertEqual(answer[0]['tools'], [TOOL])
        self.assertNotIn('files', answer[0])
        self.assertEqual(registry.handle({'action': 'company_plugins', 'tenant': str(self.other.pk),
                                          'subject': str(self.inside.pk)}, 7), [])
        one = registry.handle({'action': 'company_plugin', 'tenant': tenant, 'name': 'lint-report', 'revision': 1}, 7)
        self.assertEqual((one['files'], one['digest']), (FILES, bundle_digest(FILES)))
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            registry.handle({'action': 'company_plugin', 'tenant': tenant, 'name': 'absent', 'revision': 1}, 7)
        with self.assertRaises(ProviderDenied):
            registry.handle({'action': 'company_plugins', 'tenant': tenant, 'subject': str(self.inside.pk)}, 8)

    def test_the_regulated_profile_serves_and_saves_only_safe_plugins(self):
        """ADR 0157 item 4: a caution plugin is neither saved enabled nor served, with no acknowledgement override."""
        from .company_plugins import set_company_plugin_enabled
        from .models import RegulatedProfileRevision
        caution = {**FILES, 'plugin.yaml': 'name: risky\n'}
        risky = self.add(files=caution, tools=[], hooks=['post_tool_call'], acknowledged=True,
                         scan=scanner('caution', findings=[{'id': 'x', 'severity': 'medium', 'file': 'a.py',
                                                             'description': 'd'}], declared_name='risky'))
        self.add()
        self.assertEqual([r.name for r in plugins_for_subject(self.company, self.inside)], ['lint-report', 'risky'])
        RegulatedProfileRevision.objects.create(organization=self.company, revision=100, state='on',
                                                reason='Examiner', created_by=self.admin)
        self.assertEqual([r.name for r in plugins_for_subject(self.company, self.inside)], ['lint-report'])
        plugins, plugin = django_company_plugins()
        registry = ConnectorEndpointRegistry(lambda tenant, provider: None, allowed_uids=[7],
                                             company_plugins=plugins, company_plugin=plugin)
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            registry.handle({'action': 'company_plugin', 'tenant': str(self.company.pk), 'name': 'risky',
                             'revision': risky.revision}, 7)
        with self.assertRaisesRegex(ValidationError, 'only a plugin the scanner found safe'):
            self.add(files={**caution, 'plugin.yaml': 'name: risky2\n'}, tools=[], hooks=['post_tool_call'],
                     acknowledged=True, scan=scanner('caution', findings=[{'id': 'x', 'severity': 'medium',
                                                                            'file': 'a.py', 'description': 'd'}],
                                                     declared_name='risky2'))
        # Turning the caution plugin off stays possible; turning it back on is refused.
        off = set_company_plugin_enabled(self.admin, risky, False)
        with self.assertRaisesRegex(ValidationError, 'only a plugin the scanner found safe'):
            set_company_plugin_enabled(self.admin, off, True)


    def boot(self):
        # ADR 0084 step 4b: the standalone page's bootstrap carries the snapshot and the notice.
        return self.client.get(reverse('api-bootstrap')).json()

    @override_settings(SKILL_HUB={'python': '/usr/bin/python3', 'source': '/nonexistent', 'home': '/nonexistent'})
    def test_the_skills_tab_uploads_a_plugin_and_toggles_it(self):
        self.client.force_login(self.admin_user)
        self.assertEqual(self.boot()['snapshots']['company_plugins']['rows'], [])
        with mock.patch.object(SkillHub, 'scan_plugin', side_effect=scanner()) as scan:
            upload = io.BytesIO(archive(FILES, wrap='lint-report-main'))
            upload.name = 'lint-report.zip'
            after = self.client.post(reverse('company-plugin-add'), {
                'archive': upload, 'tools': json.dumps([TOOL]), 'hooks': ['transform_tool_result'],
                'audience': 'teams', 'teams': [str(self.engineering.pk)], 'enabled': 'on'}, follow=True)
        self.assertEqual(scan.call_args.args[0], FILES)
        after = self.boot()
        self.assertIn('Plugin lint-report saved for teams Engineering', after['notices']['settings'])
        row = after['snapshots']['company_plugins']['rows'][0]
        self.assertEqual((row['tools'], row['hooks'], row['audience']),
                         ([{'name': 'lint_report', 'action_class': 'guest-local'}], ['transform_tool_result'], 'Engineering'))
        self.client.post(reverse('company-plugin-add'), {'archive': io.BytesIO(b'not a zip'), 'tools': '[]'}, follow=True)
        self.assertIn('not a zip archive', self.boot()['notices']['settings'])
        self.client.post(reverse('company-plugin-enable', args=['lint-report']), {}, follow=True)
        self.assertIn('lint-report saved: disabled', self.boot()['notices']['settings'])
        self.client.post(reverse('company-plugin-update', args=['lint-report']), {
            'tools': 'not json', 'audience': 'everyone'}, follow=True)
        self.assertIn('Tools must be a JSON list', self.boot()['notices']['settings'])
        self.assertEqual(self.client.post(reverse('company-plugin-enable', args=['absent']), {}).status_code, 404)
        self.client.force_login(self.inside_user)
        self.assertEqual(self.client.post(reverse('company-plugin-add'), {'tools': '[]'}).status_code, 404)
        self.assertEqual(CompanyPlugin.objects.count(), 2)


class PluginArchiveTests(SimpleTestCase):
    def test_a_wrapping_folder_is_removed_and_build_debris_skipped(self):
        files = unpack_archive(archive({**FILES, '__pycache__/x.pyc': 'x', 'lib/util.py': 'X = 1\n'}, wrap='repo-main'))
        self.assertEqual(files, {**FILES, 'lib/util.py': 'X = 1\n'})

    def test_links_escapes_binaries_and_oversize_files_are_refused(self):
        cases = {
            'link or special file': archive(FILES, link='evil'),
            'stay inside': archive({**FILES, '../escape.py': 'x'}),
            'larger than': archive({**FILES, 'big.txt': 'x' * (64 * 1024 + 1)}),
            'plugin.yaml and __init__.py': archive({'README.md': 'x'}),
            'not a zip': b'plain text',
        }
        for message, data in cases.items():
            with self.subTest(message=message), self.assertRaisesRegex(ValidationError, message):
                unpack_archive(data)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as target:
            for path, text in FILES.items():
                target.writestr(path, text)
            target.writestr('blob.bin', b'\xff\xfe\x00')
        with self.assertRaisesRegex(ValidationError, 'UTF-8 text'):
            unpack_archive(buffer.getvalue())


@skipUnless(os.environ.get('SKILL_HUB_SOURCE') and os.environ.get('SKILL_HUB_PYTHON'),
            'SKILL_HUB_SOURCE and SKILL_HUB_PYTHON name the pinned hub runtime')
class PinnedPluginScannerTests(SimpleTestCase):
    """The real worker: Hermes's plugin scanner and manifest parser, nothing imported from the plugin."""

    def hub(self):
        home = Path(self.tmp.name)
        return SkillHub({'python': os.environ['SKILL_HUB_PYTHON'], 'source': os.environ['SKILL_HUB_SOURCE'],
                         'home': str(home), **({'packages': os.environ['SKILL_HUB_PACKAGES']}
                                               if os.environ.get('SKILL_HUB_PACKAGES') else {})})

    def setUp(self):
        from tempfile import TemporaryDirectory
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_a_clean_plugin_scans_safe_and_its_manifest_is_read(self):
        result = self.hub().scan_plugin(FILES)
        self.assertEqual((result['scan_verdict'], result['manifest']['declared_name'], result['manifest']['kind']),
                         ('safe', 'lint-report', 'standalone'))

    def test_the_bundled_security_guidance_plugin_reads_as_hermes_reads_it(self):
        root = Path(os.environ['SKILL_HUB_SOURCE']) / 'plugins' / 'security-guidance'
        files = {path.name: path.read_text() for path in root.iterdir() if path.is_file()}
        result = self.hub().scan_plugin(files)
        self.assertEqual(result['manifest']['declared_name'], 'security-guidance')
        self.assertIn(result['scan_verdict'], ('safe', 'caution'))
