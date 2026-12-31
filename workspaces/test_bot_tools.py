"""ADR 0052 amendment 2026-10-08: bot.propose_instructions, bot.propose_create, and migrate_grok checks."""
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4
import zipfile

from .bot_tools import BotToolExecutor, bot_host_tools
from .firecracker import ProviderDenied


class BotToolTests(TestCase):
    def setUp(self):
        self.calls = []
        self.answer = {'id': str(uuid4()), 'state': 'pending'}

        def content(grant, action, **values):
            self.calls.append((grant, action, values))
            return self.answer
        tools = bot_host_tools(BotToolExecutor(content))
        self.tool = tools['bot.propose_instructions']
        self.create_tool = tools['bot.propose_create']

    def run_tool(self, arguments, tool=None, name='bot.propose_instructions'):
        target = self.tool if tool is None else tool
        return json.loads(target['execute']({'run': 'r'}, {}, {'name': name, 'arguments': arguments}))

    def test_the_tool_is_reviewed_automation_that_only_proposes(self):
        self.assertEqual((self.tool['action_class'], self.tool['execution']), ('automation', 'guest-called'))
        self.assertIn('changes nothing', self.tool['declaration']['function']['description'])
        self.assertEqual(self.run_tool({'mode': 'append', 'text': 'Be brief.', 'reason': 'Asked.'}), self.answer)
        self.assertEqual(self.calls, [({'run': 'r'}, 'bot.propose_instructions',
                                       {'mode': 'append', 'text': 'Be brief.', 'reason': 'Asked.'})])
        self.assertEqual((self.create_tool['action_class'], self.create_tool['execution']),
                         ('automation', 'guest-called'))
        self.assertIn('creates nothing', self.create_tool['declaration']['function']['description'])
        self.assertEqual(
            self.run_tool({'name': 'News Desk', 'instructions': 'Brief me.', 'icon': 'chart', 'reason': 'Migrated.'},
                          tool=self.create_tool, name='bot.propose_create'),
            self.answer)
        self.assertEqual(self.calls[-1], ({'run': 'r'}, 'bot.propose_create',
                                          {'name': 'News Desk', 'instructions': 'Brief me.',
                                           'icon': 'chart', 'reason': 'Migrated.'}))
        self.answer = {'refused': 'too-many-pending'}
        self.assertEqual(
            self.run_tool({'name': 'News Desk', 'instructions': 'Brief me.', 'reason': 'Migrated.'},
                          tool=self.create_tool, name='bot.propose_create'),
            {'refused': 'too-many-pending'})

    def test_bad_arguments_are_refused_before_the_host(self):
        for arguments in ({'mode': 'append', 'text': 'x'}, {'mode': 'append', 'text': 'x', 'reason': 'y', 'tools': []},
                          {'mode': 'append', 'text': 'x' * 9000, 'reason': 'y'}, {'mode': 'merge', 'text': 'x', 'reason': 'y'},
                          {'mode': 'replace', 'text': 1, 'reason': 'y'}):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.run_tool(arguments), {'refused': 'invalid-arguments'})
        for arguments in ({'name': 'News', 'instructions': 'x'},
                          {'name': '   ', 'instructions': 'x', 'reason': 'r'},
                          {'name': 'a' * 81, 'instructions': 'x', 'reason': 'r'},
                          {'name': 'Bad\nName', 'instructions': 'x', 'reason': 'r'},
                          {'name': 'News', 'instructions': 'x' * 9000, 'reason': 'r'},
                          {'name': 'News', 'instructions': 'x', 'icon': 'not-an-icon', 'reason': 'r'},
                          {'name': 'News', 'instructions': 'x', 'reason': 'r', 'tools': []}):
            with self.subTest(create_arguments=arguments):
                self.assertEqual(self.run_tool(arguments, tool=self.create_tool, name='bot.propose_create'),
                                 {'refused': 'invalid-arguments'})
        self.assertEqual(self.calls, [])

    def test_a_malformed_host_answer_fails_closed(self):
        for answer in ({'id': 'x', 'state': 'pending'}, {'refused': 'whatever'}, {'state': 'approved'}, []):
            self.answer = answer
            with self.subTest(answer=answer), self.assertRaises(ProviderDenied):
                self.run_tool({'mode': 'append', 'text': 'Be brief.', 'reason': 'Asked.'})
            with self.subTest(create_answer=answer), self.assertRaises(ProviderDenied):
                self.run_tool({'name': 'News', 'instructions': 'Brief.', 'reason': 'Migrated.'},
                              tool=self.create_tool, name='bot.propose_create')
        # Synthetic smoke test for scripts/platform_skill_seeds/migrate-from-grok/migrate_grok.py.
        script = Path(__file__).resolve().parents[1] / 'scripts/platform_skill_seeds/migrate-from-grok/migrate_grok.py'
        spec = importlib.util.spec_from_file_location('migrate_grok_test', script)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / 'grok-workspace-backup.zip'
            big_mem = '# Big memory\n\n## Contacts\n' + ('Synthetic note line.\n' * 1200)
            with zipfile.ZipFile(archive, 'w') as zf:
                zf.writestr('grok-workspace-backup/.env', 'OPENAI_API_KEY=sk-fake000000000000000000000000')
                zf.writestr('grok-workspace-backup/shared/memory.md', '# Shared\n- [ ] Check DNS\n')
                zf.writestr('grok-workspace-backup/shared/connectors.md',
                            '| Service | Account | URL |\n|---|---|---|\n'
                            '| Mail | personal | https://mail.example.net |\n'
                            '| Office Suite | work | https://office.example.net |\n'
                            '| X | public | https://x.com |\n')
                zf.writestr('grok-workspace-backup/bots/news/agent.md',
                            '# Morning Newspaper\n- **Name:** Morning Newspaper\nKeep it concise.\n')
                zf.writestr('grok-workspace-backup/bots/news/memory.md', big_mem)
                zf.writestr('grok-workspace-backup/bots/news/README.md', 'Partial backup; confirm in direct export.\n')
                zf.writestr('grok-workspace-backup/bots/news/skills/daily-digest.md',
                            '# Daily Digest\n\n1. Fetch https://status.example.net/feed with `curl`\n')
                zf.writestr('grok-workspace-backup/bots/other/skills/daily-digest.md',
                            '# Other Digest\n\n1. Check https://other.example.net/feed\n')
                long_stem = 'a' * 48
                zf.writestr(f'grok-workspace-backup/bots/news/skills/{long_stem}-first.md',
                            '# Long First\n\n1. Run first.\n')
                zf.writestr(f'grok-workspace-backup/bots/news/skills/{long_stem}-second.md',
                            '# Long Second\n\n1. Run second.\n')
                zf.writestr(f'grok-workspace-backup/bots/news/skills/{long_stem}-third.md',
                            '# Long Third\n\n1. Run third.\n')
                zf.writestr('grok-workspace-backup/bots/news/routines.md',
                            '# Routines\n\n'
                            '## Old reminder\n- **Status:** retired (stale `enabled: true`)\n'
                            '- **Trigger type:** schedule (cron)\n- **Cron:** `0 9 * * 1-5`\n\n'
                            '## PR watcher\n- **Status:** unverified\n'
                            '- **Trigger type:** GitHub webhook\n'
                            'Passcode: demo9999\n'
                            'api_key=synthetic_demo_value_12345\n'
                            '"api_key": "json_synthetic_secret_12345"\n'
                            'password="first_line\nsecond_line_long"\n'
                            'password="short"\nnext="value"\n'
                            f'access_token={"J" * 160}!end\n'
                            'ya29.synthetic_oauth_token_1234567890-\n'
                            'https://api.service.example.org/hooks\n')
                zf.writestr('grok-workspace-backup/bots/news/apps.md',
                            'Uses postgres://user:pass@db/app and localStorage and fetch("/api/items")')
                zf.writestr('grok-workspace-backup/files/scan.pdf', b'%PDF-1.4 fake')
            staged = root / 'staged'
            report = mod.inspect_archive(archive, staged)
            self.assertEqual(report['format'], 'workspace-backup')
            self.assertIn('.env', report['quarantined_files'])
            self.assertEqual(report['skipped_binary_or_scratch'], 1)
            self.assertTrue(any(r['kind'] == 'meeting_passcode' for r in report['redactions']))
            self.assertTrue(any(r['kind'] == 'kv_secret' for r in report['redactions']))
            self.assertTrue(any(r['kind'] == 'oauth_access_token' for r in report['redactions']))
            redacted_routines = (staged / 'raw/bots/news/routines.md').read_text()
            self.assertNotIn('synthetic_demo_value_12345', redacted_routines)
            self.assertNotIn('json_synthetic_secret_12345', redacted_routines)
            self.assertIn('"api_key": "[REDACTED: kv_secret]"', redacted_routines)
            self.assertIn('password="first_line\nsecond_line_long"', redacted_routines)
            self.assertIn('password="short"\nnext="value"', redacted_routines)
            self.assertNotIn('J' * 20, redacted_routines)
            self.assertNotIn('!end', redacted_routines)
            self.assertNotIn('synthetic_oauth_token_1234567890-', redacted_routines)
            self.assertNotIn('ya29.', redacted_routines)
            bot = report['bots'][0]
            self.assertEqual((bot['name'], bot['completeness'], bot['memory_over_16kib'], bot['memory_indexed_to_context']),
                             ('Morning Newspaper', 'partial', True, True))
            self.assertIn('web-research', bot['suggested_platform_skills'])
            self.assertLessEqual(len((staged / 'memory/bots/news/MEMORY.md').read_text()), mod.MEMORY_AUTO_READ_CHARS)
            self.assertIn('~/context/news/memory.md', (staged / 'memory/bots/news/MEMORY.md').read_text())
            routines = {r['name']: r for r in bot['routines']}
            self.assertTrue(routines['Old reminder']['skip_import'])
            self.assertEqual(routines['Old reminder']['status'], 'stale-enabled')
            self.assertEqual(routines['PR watcher']['trigger'], 'event-driven')
            self.assertTrue(routines['PR watcher']['requires_confirmation'])
            self.assertIn('status.example.net', report['egress_domains'])
            self.assertIn('api.service.example.org', report['egress_domains'])
            self.assertIn('mail_calendar_drive', report['connectors'])
            self.assertIn('office_suite', report['connectors'])
            self.assertIn('unsupported_native', report['connectors'])
            self.assertEqual({i['kind'] for i in report['app_issues']},
                             {'local_storage', 'absolute_api_path', 'postgres_url'})
            self.assertEqual(report['todos'], [{'bot': 'shared', 'text': 'Check DNS'}])
            summary = mod.format_compact_summary(report, staged)
            self.assertEqual(summary['redaction_files'], len({r['file'] for r in report['redactions']}))
            self.assertEqual(summary['redaction_total_matches'], sum(r['count'] for r in report['redactions']))
            self.assertIn('OVER 16 KiB', summary['bots'][0]['memory_status'])
            self.assertIn('Old reminder', summary['bots'][0]['routines_summary']['skipped_stale'])
            self.assertIn('PR watcher', summary['bots'][0]['routines_summary']['unverified'])
            self.assertEqual(summary['bots'][0]['skills_count'], 4)
            self.assertEqual(summary['report_path'], str(staged / 'report.json'))
            ctx_dir = root / 'home-context'
            installed = mod.install_context(staged, ctx_dir)
            self.assertEqual({d['slug'] for d in installed['installed_dossiers']}, {'shared', 'news'})
            self.assertTrue((ctx_dir / 'news/memory.md').is_file())
            self.assertTrue((ctx_dir / 'shared/memory.md').is_file())
            self.assertIsNotNone(installed['shared_memory_index'])
            self.assertEqual([b['slug'] for b in installed['bot_memory_indexes']], ['news'])
            self.assertLessEqual(installed['bot_memory_indexes'][0]['chars'], mod.MEMORY_AUTO_READ_CHARS)
            # Traversal/symlink escape guard in install_context.
            outside = root / 'outside.md'
            outside.write_text('outside')
            (staged / 'context/evil').mkdir(parents=True, exist_ok=True)
            (staged / 'context/evil/memory.md').symlink_to(outside)
            installed2 = mod.install_context(staged, ctx_dir)
            self.assertNotIn('evil', {d['slug'] for d in installed2['installed_dossiers']})
            self.assertIn('evil/memory.md', installed2['skipped_unsafe'])
            self.assertEqual(set(installed2['skipped_existing']), {'shared', 'news'})
            self.assertEqual(installed2['installed_dossiers'], [])
            # Existing dossiers stay untouched unless overwrite=True.
            (ctx_dir / 'news/memory.md').write_text('keep me')
            mod.install_context(staged, ctx_dir)
            self.assertEqual((ctx_dir / 'news/memory.md').read_text(), 'keep me')
            mod.install_context(staged, ctx_dir, overwrite=True)
            self.assertIn('Big memory', (ctx_dir / 'news/memory.md').read_text())
            skills = mod.convert_skills(staged, root / 'skills-out')
            self.assertEqual(len(skills), 5)
            self.assertEqual(len({s['name'] for s in skills}), 5)
            self.assertEqual(len({s['path'] for s in skills}), 5)
            self.assertTrue(all(len(s['name']) <= 48 for s in skills))
            by_name = {s['name']: s for s in skills}
            self.assertIn('daily-digest', by_name)
            self.assertTrue(by_name['daily-digest']['uses_curl'])
            self.assertIn('do not include `curl`', Path(by_name['daily-digest']['path']).read_text())
            self.assertIn('name: daily-digest', Path(by_name['daily-digest']['path']).read_text())
            # Consecutive inspections into the same staged dir must not retain stale skills from an earlier archive.
            archive2 = root / 'second.zip'
            with zipfile.ZipFile(archive2, 'w') as zf:
                zf.writestr('grok-workspace-backup/bots/ops/agent.md', '# Ops\nCheck alerts.\n')
                zf.writestr('grok-workspace-backup/bots/ops/skills/triage.md',
                            '\r\n---\r\nname: triage\r\ndescription: "Triage."\r\n---\r\n# Triage\r\ncurl https://example.net\r\n')
            mod.inspect_archive(archive2, staged)
            skills2 = mod.convert_skills(staged, root / 'skills-out-2')
            self.assertEqual([s['name'] for s in skills2], ['triage'])
            self.assertTrue(skills2[0]['uses_curl'])
            self.assertTrue(Path(skills2[0]['path']).read_text().startswith('---\nname: triage'))
            self.assertIn('do not include `curl`', Path(skills2[0]['path']).read_text())
            bomb = root / 'bomb.zip'
            with zipfile.ZipFile(bomb, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr('big.md', 'a' * (mod.MAX_ENTRY_BYTES + 10))
            with self.assertRaisesRegex(ValueError, 'exceeds'):
                mod.inspect_archive(bomb, root / 'bomb-out')
            acct = root / 'prod-grok-backend.json'
            acct.write_text(json.dumps({
                'conversations': [{'id': '1', 'api_key': 'json_synthetic_secret_12345'}, {'id': '2'}],
            }))
            acct_report = mod.inspect_archive(acct, root / 'acct-staged')
            self.assertEqual((acct_report['format'], acct_report['conversations']), ('account-json', 2))
            self.assertTrue(any(r['kind'] == 'kv_secret' for r in acct_report['redactions']))
            self.assertTrue((root / 'acct-staged/report.json').is_file())
