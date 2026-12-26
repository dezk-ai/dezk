"""SKILL.md frontmatter under the Agent Skills specification."""
from pathlib import Path
import ast
import json
import re
from unittest import TestCase


from .skill_store import MAX_RESULT_BYTES, bounded_view, bundle_digest, seed_files
from .edition import OPEN, open_tree
from .skill_frontmatter import (SkillFormatError, checked_skill_md, description_of, edition_of, frontmatter,
                                keywords_of, room_helpers_of, room_views_of)

SEEDS = Path(__file__).resolve().parent.parent / 'scripts' / 'platform_skill_seeds'
BLOCK = """---
name: fly-deploy
description: >-
  Deploy a Python web app to Fly.io. Use when the user asks to ship,
  deploy, or host an app on Fly.
version: 1.0.0
metadata:
  hermes:
    tags: [devops]
---
# Fly deploy
"""


def names_open(seed):
    """Whether the platform seed folder ``seed`` names the open edition (``metadata.dezk.edition``)."""
    return edition_of((seed / 'SKILL.md').read_text(encoding='utf-8')) == OPEN


def run_read_cell(seed, names=None):
    """Run a seed's helper copy cell as a model that set only the file settings would.

    The cell gets `names` (by default each helper of the seed), `target` (`project` in data-analysis-2d) and
    `save_as`, but no `read_tool`, `ref` or `tool`, and reads through a catalog that serves the seed's real files in
    bounded parts, by host_read or by the guest's copy_skill_files. The cell takes each file's sha256 from
    the host's read, not from a value that the model typed. Returns each read's tool and skill name, the copied
    files whose bytes differ from the seed's (or that nothing was copied), and what the cell printed.
    """
    import contextlib
    import io
    import sys
    import tempfile
    from types import SimpleNamespace
    from unittest.mock import patch
    from guest.hermes.bootstrap import copy_skill_files
    files = seed_files(seed)
    # The copy cell checks each file's hash; another cell may read through host_read too (daily-newspaper's calendar).
    cell = next(block for block in re.findall(r'```python\n(.*?)```', files['SKILL.md'], re.S)
                if 'copy_skill_files' in block or 'host_read' in block and 'sha256' in block)
    reads = []

    def host_read(tool, arguments):
        reads.append((tool, arguments.get('name')))
        return bounded_view(files, name=arguments['name'], description='', file_path=arguments['file_path'],
                            offset=arguments.get('offset', 0), digest=bundle_digest(files), scope='platform')
    with tempfile.TemporaryDirectory() as home, contextlib.chdir(home), \
            patch.dict(sys.modules, hermes_tools=SimpleNamespace(host_read=host_read, copy_skill_files=lambda name, target, files, save_as=None, tool=None: copy_skill_files(
                lambda *read: json.dumps(host_read(*read)), {'name': name, 'target': target, 'files': files, 'save_as': save_as, 'tool': tool}, home))), \
            contextlib.redirect_stdout(io.StringIO()) as printed:
        if names is None:
            names = [name for name in files if name.endswith(('.py', '.tsx', '.html', '.lock'))]
        exec(compile(cell.replace('/run/workspace/home', home), f'{seed.name}/SKILL.md', 'exec'),  # noqa: S102
             {'names': names, 'target': home, 'project': home, 'save_as': {}})
        copied = {path.name: path.read_text(encoding='utf-8') for path in Path(home).rglob('*') if path.is_file()}
    differ = sorted(name for name, text in copied.items() if files.get(name, text) != text)
    return sorted(set(reads)), differ if copied else ['nothing copied'], printed.getvalue()


class SkillFrontmatterTests(TestCase):
    def test_a_block_scalar_description_is_one_line(self):
        self.assertEqual(description_of(BLOCK), 'Deploy a Python web app to Fly.io. Use when the user asks to ship, '
                                                'deploy, or host an app on Fly.')
        self.assertEqual(description_of(BLOCK.replace('>-', '|')), description_of(BLOCK))
        checked_skill_md(BLOCK, name='fly-deploy')

    def test_without_frontmatter_the_first_body_line_describes_the_skill(self):
        self.assertEqual(description_of('# Title\n\nCheck the queue each morning.\n'), 'Check the queue each morning.')
        self.assertEqual(description_of(''), '')
        checked_skill_md('# Title\nBody', name='any_old.name')

    def test_a_stored_skill_with_invalid_yaml_is_still_read_line_by_line(self):
        # Keywords have their own field, and a reader never fails on a stored skill.
        head = '---\nname: x\ndescription: y\nmetadata:\n  dezk:\n    keywords: [To-Do, "a", todo, todo, 7]\n'
        self.assertEqual(keywords_of(head + '---\nBody'), ['to-do', 'todo'])
        self.assertEqual(keywords_of('---\nname: x\nmetadata:\n  hermes:\n    tags: [dom]\n---\n'), [])
        self.assertEqual(keywords_of('---\nname: [\n---\n'), [])
        self.assertEqual(keywords_of('No frontmatter'), [])
        # One hub (owner, 2026-11-28): the edition that a skill needs is its own field; '' names no edition.
        self.assertEqual([edition_of(text) for text in (
            head + '    edition: commercial\n---\n', head + '    edition: [x]\n---\n', head + '---\nBody',
            '---\nname: x\nmetadata:\n  edition: commercial\n---\n', '---\nname: [\n---\n', 'No frontmatter')],
            ['commercial', '', None, None, '', None])
        # ADR 0292: room helpers are exact pins with one file prefix, or there are none.
        pin = 'a' * 64
        room = lambda helpers, prefix='crm-': (f'---\nname: x\nmetadata:\n  dezk:\n    room_helpers: {helpers}\n'
                                              f'    room_files: {prefix}\n---\n')
        self.assertEqual(room_helpers_of(room('{crm.py: %s}' % pin)), ({'crm.py': pin}, 'crm-'))
        for text in (room('{crm.py: %s}' % pin[:63]), room('{../crm.py: %s}' % pin), room('{crm.sh: %s}' % pin),
                     room('{crm.py: %s}' % pin, 'CRM-'), room('{crm.py: %s}' % pin, 'crm'), room('{}'),
                     '---\nname: [\n---\n', 'No frontmatter'):
            self.assertIsNone(room_helpers_of(text), text)
        # ADR 0292 amendment 2026-11-17: views are HTML files under the prefix, in the declared order.
        viewed = lambda views: room('{crm.py: %s}' % pin)[:-4] + f'    room_views: {views}\n---\n'
        self.assertEqual(room_views_of(viewed('{crm-board.html: Pipeline, crm-view-due.html: " Due and late "}')),
                         [{'file': 'crm-board.html', 'title': 'Pipeline'}, {'file': 'crm-view-due.html', 'title': 'Due and late'}])
        for views in ('{board.html: Pipeline}', '{crm-board.md: Pipeline}', '{crm-../x.html: X}', '{crm-board.html: ""}',
                      '{crm-board.html: %s}' % ('x' * 41), '[crm-board.html]', '{}'):
            self.assertEqual(room_views_of(viewed(views)), [], views)
        self.assertEqual(room_views_of(room('{crm.py: %s}' % pin[:63])[:-4] + '    room_views: {crm-a.html: A}\n---\n'), [])
        text = '---\nname: notes\ndescription: Notes: kept short\n---\nBody'
        self.assertEqual(description_of(text), 'Notes: kept short')
        with self.assertRaisesRegex(SkillFormatError, 'not valid YAML'):
            checked_skill_md(text, name='notes')

    def test_authoring_refuses_what_the_specification_forbids(self):
        for text, message in (
                ('---\nname: Fly_Deploy\ndescription: x\n---\n', 'lowercase letters'),
                ('---\nname: fly--deploy\ndescription: x\n---\n', 'lowercase letters'),
                ('---\nname: -fly\ndescription: x\n---\n', 'lowercase letters'),
                ('---\nname: other\ndescription: x\n---\n', 'Use one name'),
                ('---\nname: fly-deploy\ndescription: ""\n---\n', 'empty'),
                ('---\nname: fly-deploy\ndescription: [a, b]\n---\n', 'empty'),
                ('---\nname: fly-deploy\ndescription: ' + 'x' * 1025 + '\n---\n', '1024'),
                ('---\n- a list\n---\n', 'keys and values'),
                ('---\na: &x [1]\nb: *x\n---\n', 'alias'),
                ('---\ndescription: ' + 'x' * 9000 + '\n---\n', '8 KiB')):
            with self.subTest(text=text[:40]), self.assertRaisesRegex(SkillFormatError, message):
                checked_skill_md(text, name='fly-deploy')
        self.assertEqual(frontmatter('---\n---\nBody'), {})

    def test_help_guide_maintenance_map_covers_real_sections_sources_and_workflow_scenarios(self):
        # ci::full runs the mapped Python and responsive browser scenarios; this
        # check prevents a renamed workflow or section from silently orphaning the guide.
        root = SEEDS.parent.parent
        required_help = {path.name.removesuffix('.maintenance.json')
                         for path in SEEDS.glob('dezk-*.maintenance.json')}
        self.assertLessEqual({'dezk-help-admin', 'dezk-help'}, required_help)
        # docs/editions.md: an open guide ships unchanged to the Community Edition, which has no seed that names
        # another edition (the Community Edition takes only open seeds); it names one only "when listed".
        # It names a commercial feature only on a line with "If", or in a section that starts "If ..., skip this section."
        # Its description names none, because a description has no condition.
        other = {path.name for path in SEEDS.iterdir() if (path / 'SKILL.md').is_file() and not names_open(path)}
        feature = re.compile(r"Vault|company price|SCIM")
        # Owner decision of 2026-11-25 (zero commercial code): these commercial features are not named at all,
        # even on a line with "If" or in a skipped section; their text is in a commercial guide, such as
        # dezk-help-enterprise or dezk-admin-mcp-sign-in. The last group is MCP member sign-in.
        never = re.compile(r"\bGoogle\b|\bMicrosoft\b|Dezk app|\bSSH\b|Claude Code|\bCodex\b|regulated profile|"
                           r"Audit assistant|\bauditors?\b|\bpays?\b|Sovereign|Billing|spend.cap|member VPN|member's VPN|"
                           r"propose_sign_in_find|[Mm]ember sign-in|Find sign-in|Confirm sign-in|sign-in host|Continue to sign in")
        for skill in sorted({path.name for path in SEEDS.glob('dezk-*') if path.is_dir()} - other):
            head, body = (SEEDS / skill / 'SKILL.md').read_text().split('\n---\n', 1)
            with self.subTest(skill=skill, line='description'):
                description = frontmatter(head + '\n---\n')['description']
                self.assertIsNone(feature.search(description) or never.search(description))
                self.assertFalse(set(re.findall(r'\bdezk-[a-z-]*[a-z]', description)) & other)
            with self.subTest(skill=skill, line='body'):
                self.assertIsNone(never.search(body))
            for section in re.split(r'^## ', body, flags=re.M):
                lines = [line for line in section.splitlines()[1:] if line]
                skipped = bool(lines) and re.fullmatch(r'If .*skip this section\.', lines[0]) is not None
                for line in lines:
                    named = {name for name in re.findall(r'`(dezk-[a-z-]+)`', line)
                             if name in other or not (SEEDS / name).is_dir()}
                    with self.subTest(skill=skill, line=line):
                        self.assertTrue(not named or 'when listed' in line, named)
                        self.assertTrue(skipped or not feature.search(line) or re.search(r'\bif\b', line, re.I), line)
        # A mapped browser scenario is in the frontend tests of this repository or of a package at its top.
        browser_scenario = re.compile(r'(?:[a-z_]+/)?frontend/tests/[^/].*\.spec\.ts')
        for skill in sorted(required_help):
            with self.subTest(skill=skill):
                written = (SEEDS / f'{skill}.maintenance.json').read_text()
                mapping = json.loads(written)
                # The exact form that a tool which prunes this map writes, so a copy of it stays equal.
                self.assertEqual(written, json.dumps(mapping, indent=2) + '\n')
                self.assertEqual(set(mapping), {'schema', 'skill', 'bundle', 'owners', 'qualification_limit', 'sections'})
                self.assertEqual((mapping['schema'], mapping['skill']), (1, skill))
                self.assertEqual(mapping['bundle'], f'scripts/platform_skill_seeds/{skill}/SKILL.md')
                self.assertTrue(mapping['owners'])
                guide = (root / mapping['bundle']).read_text()
                self.assertLessEqual(len(guide), 8000)
                headings = re.findall(r'^## (.+)$', guide, re.M)
                self.assertEqual([section['heading'] for section in mapping['sections']], headings)
                sources = {}
                def content(path, *, _sources=sources):
                    relative = Path(path)
                    self.assertFalse(relative.is_absolute())
                    self.assertNotIn('..', relative.parts)
                    if path not in _sources:
                        _sources[path] = (root / relative).read_text()
                    return _sources[path]
                for section in mapping['sections']:
                    with self.subTest(section=section['heading']):
                        self.assertEqual(set(section), {'heading', 'sources', 'scenarios'})
                        self.assertTrue(section['sources'])
                        self.assertTrue(section['scenarios'])
                        for path in section['sources']:
                            self.assertTrue(content(path))
                        for scenario in section['scenarios']:
                            self.assertEqual(set(scenario), {'path', 'name'})
                            path, name = scenario['path'], scenario['name']
                            code = content(path)
                            if path.endswith('.py'):
                                self.assertIn('/test_', path)
                                names = {node.name for node in ast.walk(ast.parse(code))
                                         if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
                                self.assertTrue(name.startswith('test_'))
                            else:
                                self.assertTrue(browser_scenario.fullmatch(path), path)
                                # Match executable test declarations, not comments or describe headings.
                                pattern = r"^\s*test\(\s*(?P<quote>['\"])(?P<name>(?:\\.|(?!(?P=quote)).)*)(?P=quote)"
                                names = {match['name'].replace("\\'", "'").replace('\\"', '"')
                                         for match in re.finditer(pattern, code, re.S | re.M)}
                            self.assertIn(name, names, f'Missing mapped workflow: {path}: {name}')

    def test_every_platform_seed_meets_the_specification(self):
        seeds = sorted(path for path in SEEDS.iterdir() if (path / 'SKILL.md').is_file())
        self.assertGreater(len(seeds), 5)
        for seed in seeds:
            with self.subTest(seed=seed.name):
                text = (seed / 'SKILL.md').read_text(encoding='utf-8')
                values = frontmatter(text)
                self.assertIsNotNone(values)
                self.assertEqual(values.get('name'), seed.name)
                checked_skill_md(text, name=seed.name)
                self.assertTrue(description_of(text))
                # A longer skill needs a second read, and models refuse or skip that read.
                self.assertLessEqual(len(text.encode('utf-8')), MAX_RESULT_BYTES)
        # Every skill that a ready-made agent selects or always loads is a platform seed.
        presets = (SEEDS.parent.parent / 'frontend' / 'src' / 'bot-presets.ts').read_text(encoding='utf-8')
        named = {name for group in re.findall(r"skills: \[([^\]]*)\]", presets)
                 for name in re.findall(r"'([a-z0-9-]+)'", group)}
        self.assertLessEqual({'security-briefing', 'security-audit-review'}, named)
        # docs/editions.md: an open template names only open seeds. The suite of an extension checks the template
        # skills of its `bot.template` entry.
        self.assertLessEqual(named, {seed.name for seed in seeds})
        # One hub (owner, 2026-11-28): each seed names one edition, and the open edition takes only the open tag from
        # the hub. Every seed of the open tree is open. The suite of an extension checks the seeds that its export
        # leaves out.
        shipped = [seed for seed in seeds if names_open(seed)]
        if open_tree():
            self.assertEqual(shipped, seeds)
        # The open edition offers no Auditor or Billing administrator role (tenancy.edition_features.ROLES), so an
        # open seed names one only on a line with "If".
        for seed in shipped:
            for line in (seed / 'SKILL.md').read_text(encoding='utf-8').splitlines():
                if re.search(r'\bAuditor\b|Billing administrator', line):
                    with self.subTest(seed=seed.name, line=line):
                        self.assertRegex(line, r'\b[Ii]f\b')
        # Owner decision of 2026-11-25: an open seed names no commercial tool or assistant and preloads no
        # device tool.
        for seed in shipped:
            preload = seed / 'tool-preload.json'
            text = (seed / 'SKILL.md').read_text(encoding='utf-8') + (preload.read_text() if preload.exists() else '')
            with self.subTest(seed=seed.name, check='commercial tool'):
                self.assertIsNone(re.search(r'google_workspace|gmail_|\bdevice\.[a-z]|Audit assistant|\bauditors\b|Dezk audit', text))

        # A complete hashed closure works without a resolver, and its installer
        # never reports a refused/partial install as a completed project environment.
        import runpy
        import subprocess
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import patch
        science = SEEDS / 'data-analysis-2d'
        # A skill copies each helper file whole, from an attached or a catalog read, and checks it
        # against the sha256 that the read gives. No copy cell holds a digest: GPT-6 Luna typed a 64-character
        # value wrong and looped. A cell that checks a saved copy before any read keeps its one `expected` digest.
        for seed in sorted(path for path in SEEDS.iterdir() if path.is_dir()):
            for block in re.findall(r'```python\n(.*?)```', (seed / 'SKILL.md').read_text(encoding='utf-8'), re.S):
                if re.search(r'host_read|copy_skill_files', block) and 'expected = "' not in block:
                    with self.subTest(seed=seed.name, cell='digest'):
                        self.assertNotRegex(block, r'[0-9a-f]{64}')
            # A copy cell run without its read settings reads this skill by name through
            # the catalog and copies every helper whole, with no NameError.
            copies = re.search(r'host_read|copy_skill_files', (seed / 'SKILL.md').read_text(encoding='utf-8'))
            if copies:
                with self.subTest(seed=seed.name, cell='read'):
                    self.assertEqual(run_read_cell(seed)[:2], ([('catalog_skills.view', seed.name)], []))
            if copies and (seed / 'tool-preload.json').exists():
                self.assertIn('execute_code', json.loads((seed / 'tool-preload.json').read_text())['tools'], seed.name)
        # A name that is not a file of the skill, or a path out of it, copies nothing, and the cell prints one
        # line that tells the model to stop.
        for names in (['missing.py'], ['../project-plan/plan.py']):
            with self.subTest(names=names):
                reads, differ, printed = run_read_cell(SEEDS / 'diagrams', names)
                self.assertEqual((differ, printed.startswith('Stop: ProviderDenied:')), (['nothing copied'], True))
        locks = {}
        for group in ('core', 'mesh', 'training'):
            pins = {}
            for line in (science / (group + '.lock')).read_text().splitlines():
                if not line or line.startswith('#'):
                    continue
                pin, digest = line.rsplit(' --hash=sha256:', 1)
                self.assertRegex(digest, r'^[a-f0-9]{64}$')
                name = re.split(r'==| @ ', pin)[0].lower()
                self.assertNotIn(name, pins)
                if name == 'torch':
                    self.assertRegex(pin, r'^torch @ https://download-r2\.pytorch\.org/whl/cpu/torch-[^/]+%2Bcpu-cp314-cp314-[^/]+x86_64.whl$')
                else:
                    self.assertRegex(pin, r'^[A-Za-z0-9_.-]+==[0-9]+(?:\.[0-9]+)*$')
                pins[name] = (pin, digest)
            locks[group] = pins
        for group in ('mesh', 'training'):
            self.assertEqual({name: locks[group][name] for name in locks['core']}, locks['core'])
        self.assertNotIn('torch', locks['core'])
        self.assertNotIn('vtk', locks['core'])
        self.assertIn('pyvista', locks['mesh'])
        self.assertIn('vtk', locks['mesh'])
        self.assertIn('torch', locks['training'])
        prepare = runpy.run_path(str(science / 'environment.py'))['prepare']
        system = SimpleNamespace(version_info=(3, 14))
        machine = SimpleNamespace(python_implementation=lambda: 'CPython', system=lambda: 'Linux', machine=lambda: 'x86_64')
        with tempfile.TemporaryDirectory() as directory, patch.dict(prepare.__globals__, sys=system, platform=machine):
            project = Path(directory)
            def create(target):
                target.mkdir()
                (target / 'pyvenv.cfg').write_text('synthetic venv')
            with patch.object(prepare.__globals__['venv'].EnvBuilder, 'create', side_effect=create), patch.object(subprocess, 'run') as run:
                result = prepare(project, 'core')
                self.assertTrue((project / 'science-core.json').is_file())
                self.assertEqual(result['python'], str(project / '.science-env/bin/python'))
                self.assertIn('--require-hashes', run.call_args_list[0].args[0])
                self.assertIn('--no-deps', run.call_args_list[0].args[0])
                self.assertEqual(run.call_args_list[1].args[0][-1], 'check')
                run.side_effect = subprocess.CalledProcessError(1, 'pip')
                with self.assertRaises(subprocess.CalledProcessError):
                    prepare(project, 'mesh')
                self.assertFalse((project / 'science-mesh.json').exists())
                with self.assertRaises(ValueError):
                    prepare(project, '../other')
        read_csv = runpy.run_path(str(science / 'analysis.py'))['read_csv']
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'input.csv'
            source.write_text('x,y\n1,2\n3,4\n')
            self.assertEqual(read_csv(source), (['x', 'y'], [['1', '2'], ['3', '4']]))
            for data in ('x,x\n1,2\n', 'x,y\n1,2,3\n', 'x,y\n'):
                source.write_text(data)
                with self.assertRaises(ValueError):
                    read_csv(source)
