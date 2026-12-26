#!/usr/bin/env python3
"""docs/editions.md: fail when the open frontend bundle or a shipped template holds commercial text.

    python3 scripts/check_open_strings.py [ROOT] [--record-ratchet | --strict] [--shipped-strict]

The vocabulary file of ``scripts/check_open_vocabulary.py`` (it does not ship) lists reviewed commercial strings in
``strings``, and its collected identifiers add more. The ``strings`` list of the allow file beside it holds their
reviewed entries. The registry change of 2026-11-26 moved the list of the former ``scripts/open_strings.json``, which shipped, into
these files.
The check reads the text that the open edition shows to a person:
- the chat and Security bundles of the open edition (``frontend/vite.config.ts``, ``vite.security.config.ts``);
- each shipped template under ``tenancy/templates/`` and each shipped script and page under ``tenancy/static/``,
  without its comments.
A tree without the frontend folder of the extension package (the dezk tree) built its bundles as the open edition, so the check
reads the bundles that ``tenancy/templates/tenancy/chat_assets.html`` and ``security_assets.html`` name.
A tree with that folder (this repository) built the commercial bundles, so the check builds the open bundles again
in a scratch copy of the shipped ``frontend/`` and ``tenancy/static/`` files: the copy has no commercial folder, so each ``@extensions/NAME``
entry resolves to ``frontend/src/no-extensions.ts``. Run ``npm --prefix frontend run build`` first;
the scratch build uses its ``node_modules`` and its worker entries.
A string matches with case, and the character before it is not a letter or a digit.
``allow`` lists reviewed hits, each with its file (a glob; ``bundle:chat`` and ``bundle:security`` name the
bundles), its string, the count of its hits and its reason. The check fails on a hit that no allow entry names, on
more hits than an entry's count, and on fewer, so the list stays reviewed. It prints ``{"hits": N, "allowed": N}``.
An entry with ``ratchet`` is a baseline: more hits fail, and (GT1) fewer hits fail too, so a stale count
cannot hide a new hit. An entry whose count is below 1 matches nothing and fails. In strict mode (``"strict": true``
in the allow data, or ``--strict``) and with a base commit (in CI the base that ``.gitlab/ci_scope.py`` uses), a
ratchet entry that is higher than its entry in the base allow data, or that the base does not have, fails; a base
that is not strict skips this part. The cutover gate (``"shipped_strict": true`` in the allow data, or
``--shipped-strict``) fails each ratchet entry of a file that is not test code, the bundles too.
The allow data is the folder or the single file that ``scripts/check_open_vocabulary.py`` reads.
The export ships this check, and dezk CI runs it on the dezk tree. That tree has no vocabulary file and no export
manifest, so the check says that it is skipped and passes; a tree with the manifest and without the vocabulary file
fails. It reads text, not behavior: it is a review aid, not a security boundary.
"""
import ast
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_open_content import EXPORT, ci_base, parse, shipped, test_code  # noqa: E402
from check_open_vocabulary import allow_data, data_file, load, load_at_base, phrases, save, where  # noqa: E402

BUNDLES = {'chat': ('vite.config.ts', 'chat_assets.html'), 'security': ('vite.security.config.ts', 'security_assets.html')}
INCLUDES = 'tenancy/templates/tenancy'
CHUNKS = 'tenancy/static/tenancy/chat-assets'
HASH = re.compile(r'-[A-Za-z0-9_-]{8}\.js$')
VITE = re.compile(r'vite build(?: --config (\S+))?(?: --mode (\S+))?')
VISIBLE_CALLS = re.compile(r'^(ProviderDenied|NotOffered|SetupDenied|Http\w*)$')
CONTEXT_CALLS = {'render', 'render_to_string', 'TemplateResponse'}
SOURCES = (('tenancy/templates/', ('.html', '.txt')), ('tenancy/static/', ('.js', '.html')))
GENERATED = {f'{INCLUDES}/{include}' for _, include in BUNDLES.values()}
TEMPLATE_COMMENTS = re.compile(r'\{#.*?#\}|\{% *comment *%\}.*?\{% *endcomment *%\}|<!--.*?-->', re.S)
SCRIPT_TOKENS = re.compile(r"""//[^\n]*|/\*.*?\*/|'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"|`(?:\\.|[^`\\])*`""", re.S)


def uncommented(path, text):
    """The text of a shipped source without its comments; a comment is not shown to a person."""
    if path.endswith('.js'):
        return SCRIPT_TOKENS.sub(lambda found: '' if found.group(0)[:2] in ('//', '/*') else found.group(0), text)
    return TEMPLATE_COMMENTS.sub('', text)


def bundle_name(path):
    """``bundle:NAME`` of a built chunk: its path under ``chat-assets/`` without the hash, so that a reviewed entry
    stays valid across builds (``chat-C_4hjMq-.js`` is ``bundle:chat``)."""
    return 'bundle:' + HASH.sub('', path)


def active_entries(root):
    """Return the active top-level entry bundle filenames referenced by chat/security templates."""
    entries = set()
    for _, include in BUNDLES.values():
        listed = root / INCLUDES / include
        if not listed.is_file():
            raise SystemExit(f'check_open_strings: {listed} is missing; run npm --prefix frontend run build first.')
        text = listed.read_text(errors='replace')
        entries.update(re.findall(r'chat-assets/((?:chat|security)-[A-Za-z0-9_-]{8}\.js)', text))
    return entries


ENTRY_BUNDLE_FILE = re.compile(r'^(?:chat|security)-[A-Za-z0-9_-]{8}\.js$')


def built(root):
    """{``bundle:NAME``: text} of every built chunk under ``chat-assets/``: the entry bundles and each lazy chunk,
    worker and page bundle. The generated includes must exist, so that a tree that was not built fails."""
    active = active_entries(root)
    texts = {}
    folder = root / CHUNKS
    for chunk in sorted(folder.rglob('*.js')):
        rel = chunk.relative_to(folder).as_posix()
        # Skip stale top-level chat/security entry bundles retained for rollback when an active include exists.
        if active and '/' not in rel and ENTRY_BUNDLE_FILE.match(rel) and rel not in active:
            continue
        name = bundle_name(rel)
        texts[name] = (texts[name] + '\n' if name in texts else '') + chunk.read_text(errors='replace')
    return texts


def builds(root):
    """The (config, mode) pairs of ``npm run build``, in order (None is the default)."""
    script = json.loads((root / 'frontend/package.json').read_text())['scripts']['build']
    return [(found.group(1), found.group(2)) for found in VITE.finditer(script)]


def _uses_extensions(frontend_dir, config):
    cfg = frontend_dir / (config or 'vite.config.ts')
    if not cfg.is_file():
        return True
    return 'extensionModules' in cfg.read_text(errors='replace')


def _non_extension_subdir(config, mode):
    if mode in ('mermaid', 'office', 'code', 'vad'):
        return mode
    if config == 'vite.page.config.ts':
        return 'page'
    return None


def open_build(root, files):
    """Build every open bundle of ``npm run build`` from a scratch copy of the shipped ``frontend/`` files."""
    modules = root / 'frontend/node_modules'
    if not (modules / '.bin/vite').exists():
        raise SystemExit('check_open_strings: frontend/node_modules is missing; run npm --prefix frontend ci first.')
    with tempfile.TemporaryDirectory(prefix='open-strings-') as folder:
        scratch = Path(folder)
        for path in files:
            # The bundles also import shipped scripts of tenancy/static/.
            parts = path.split('/')
            if (parts[0] == 'frontend' or path.startswith('tenancy/static/')) and 'node_modules' not in parts \
                    and 'chat-assets' not in parts and (root / path).is_file():
                (scratch / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(root / path, scratch / path)
        (scratch / 'frontend/node_modules').symlink_to(modules)
        (scratch / INCLUDES).mkdir(parents=True)
        (scratch / CHUNKS).mkdir(parents=True, exist_ok=True)
        for config, mode in builds(scratch):
            subdir = _non_extension_subdir(config, mode)
            if subdir and not _uses_extensions(scratch / 'frontend', config):
                existing = root / CHUNKS / subdir
                if existing.is_dir() and any(existing.glob('*.js')):
                    shutil.copytree(existing, scratch / CHUNKS / subdir, dirs_exist_ok=True)
                    continue
            command = [str(modules / '.bin/vite'), 'build', '--logLevel', 'error']
            if config:
                command += ['--config', config]
            if mode:
                command += ['--mode', mode]
            result = subprocess.run(command, cwd=scratch / 'frontend', capture_output=True, text=True)
            if result.returncode:
                label = f'{config or "vite.config.ts"}{f" --mode {mode}" if mode else ""}'
                raise SystemExit(f'check_open_strings: the open build of {label} failed:\n'
                                 f'{result.stdout}{result.stderr}')
        return built(scratch)


def _constants(node):
    """The string constants in ``node``, with the literal parts of f-strings."""
    return [child.value for child in ast.walk(node) if isinstance(child, ast.Constant) and type(child.value) is str]


def visible_python(path, text):
    """The strings of a shipped Python module that a person or a model reads: in a guest file each string that is
    not a docstring; elsewhere the arguments of the refusals, of the ``Http*`` responses and of ``messages``, and
    the context dictionaries that a view gives a template."""
    tree = parse(path, text, 'check_open_strings')
    found = []
    if path.startswith('guest/'):
        documents = {id(node.body[0].value) for node in ast.walk(tree)
                     if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                     and node.body and isinstance(node.body[0], ast.Expr)
                     and isinstance(node.body[0].value, ast.Constant)}
        found = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and type(node.value) is str
                 and id(node) not in documents]
        return '\n'.join(found)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ''
        owner = func.value.id if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) else ''
        if VISIBLE_CALLS.match(name) or owner == 'messages':
            for argument in [*node.args, *(item.value for item in node.keywords)]:
                found += _constants(argument)
        elif name in CONTEXT_CALLS:
            for argument in [*node.args[2:], *(item.value for item in node.keywords if item.arg == 'context')]:
                if isinstance(argument, ast.Dict):
                    found += [value for item in argument.values for value in _constants(item)]
    return '\n'.join(found)


def texts(root):
    """{file: text} of everything that the check reads."""
    files = shipped(root)
    found = built(root) if not (root / 'dezk_enterprise/frontend').is_dir() else open_build(root, files)
    for path in files:
        if path in GENERATED or '/chat-assets/' in path:
            continue
        if any(path.startswith(prefix) and path.endswith(suffixes) for prefix, suffixes in SOURCES):
            found[path] = uncommented(path, (root / path).read_text(errors='replace'))
        elif path.endswith('.py') and not test_code(path):
            if visible := visible_python(path, (root / path).read_text(errors='replace')):
                found[path] = visible
        elif path.startswith('guest/') and path.endswith(('.js', '.html')):
            found[path] = uncommented(path, (root / path).read_text(errors='replace'))
    return found


def hits(found, strings):
    """[(file, string, context)] for each string in each text."""
    result = []
    for path, text in sorted(found.items()):
        for string in strings:
            for match in re.finditer(r'(?<![A-Za-z0-9])' + re.escape(string), text):
                context = text[max(0, match.start() - 40):match.end() + 40].replace('\n', ' ')
                result.append((path, string, context))
    return result


def ratchet_growth(root, base, name, entries):
    """The lines for the strict ratchet entries that are higher than in the base allow file."""
    if base is None:
        return []
    try:
        old = load_at_base(root, base, root / name)
    except ValueError:
        old = None
    if not old or not old.get('strict'):
        return []
    before = {}
    for item in old.get('strings', ()):
        if item.get('ratchet'):
            before[(item['file'], item['string'])] = before.get((item['file'], item['string']), 0) + item['count']
    folder = (root / name).is_dir()
    return [f'{where(root / name, item["file"]) if folder else name}: the ratchet entry for "{item["string"]}" in '
            f'{item["file"]} is {item["count"]}, but the base {base[:12]} allows '
            f'{before.get((item["file"], item["string"]), 0)}; the ratchet never grows'
            for item in entries
            if item.get('ratchet') and item['count'] > before.get((item['file'], item['string']), 0)]


def check(root, record=False, strict=False, base=None, shipped_strict=False):
    """``(lines, failed)`` for ``root``. With ``record``, each hit that no entry allows gets a ratchet entry."""
    vocabulary = data_file(root)
    if vocabulary is None:
        if (root / EXPORT).is_file():
            return [f'check_open_strings: this tree has the export manifest {EXPORT} but no vocabulary file; '
                    f'restore it'], True
        return ['open-strings: skipped; this tree has no vocabulary file (the dezk tree). The private repository '
                'runs the check on each export.'], False
    allow = allow_data(vocabulary.parent)
    listed, misplaced = load(allow)
    listed.setdefault('strings', [])
    name, entries = allow.relative_to(root).as_posix(), listed['strings']

    def label(file):
        return where(allow, file) if allow.is_dir() else name
    shipped_strict = shipped_strict or bool(listed.get('shipped_strict'))
    strict = strict or shipped_strict or bool(listed.get('strict'))
    if strict and record:
        return [f'{name}: the strict check has no ratchet entries to record'], True
    strings = phrases(json.loads(vocabulary.read_text()), vocabulary.resolve().parents[2])
    found = hits(texts(root), strings)
    lines, failed, used, added = list(misplaced), bool(misplaced), [0] * len(entries), {}
    for path, string, context in found:
        entry = next((number for number, item in enumerate(entries) if item['string'] == string
                      and fnmatch.fnmatchcase(path, item['file']) and used[number] < item['count']), None)
        if entry is not None:
            used[entry] += 1
        elif record:
            added[(path, string)] = added.get((path, string), 0) + 1
        else:
            failed = True
            lines.append(f'{label(path)}: {path} holds the commercial string "{string}": …{context}…; move it into a '
                         f'slot entry of the extension package, make it neutral, or add a reviewed allow entry')
    for number, item in enumerate(entries):
        if type(item.get('reason')) is not str or not item['reason'].strip():
            # As the vocabulary and content checks, each reviewed entry gives its reason.
            failed = True
            lines.append(f'{label(item["file"])}: the entry for "{item["string"]}" in {item["file"]} has no '
                         f'reason; give each allow entry its reason')
        if item.get('ratchet') and shipped_strict and not test_code(item['file']):
            failed = True
            lines.append(f'{label(item["file"])}: the cutover gate (shipped_strict) allows no ratchet entry; '
                         f'the entry for "{item["string"]}" in {item["file"]} holds {used[number]} hits')
        if type(item['count']) is not int or item['count'] < 1:
            failed = True
            lines.append(f'{label(item["file"])}: the entry for "{item["string"]}" in {item["file"]} allows '
                         f'{item["count"]} hits; an entry that allows no hit matches nothing, remove it')
        elif used[number] < item['count']:
            failed = True
            if item.get('ratchet'):
                # GT1: a ratchet entry needs exactly its count, so a stale count cannot hide a new hit.
                lines.append(f'{label(item["file"])}: the ratchet entry for "{item["string"]}" in {item["file"]} '
                             f'allows {item["count"]} hits, but the check found {used[number]}; the count must be '
                             f'exact, lower it')
                continue
            lines.append(f'{label(item["file"])}: the allow entry for "{item["string"]}" in {item["file"]} allows '
                         f'{item["count"]} hits, but the check found {used[number]}; lower its count or remove it')
    for (path, string), count in sorted(added.items()):
        entries.append({'file': path, 'string': string, 'count': count, 'ratchet': True,
                        'reason': 'Registry plan S0.4 ratchet: a hit of the wider scope or of a new phrase; a registry '
                                  'wave removes it.'})
    if added:
        save(allow, listed)
    if strict and (grown := ratchet_growth(root, base, name, entries)):
        failed = True
        lines += grown
    lines.append(json.dumps({'hits': len(found), 'allowed': sum(used)}))
    return lines, failed


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    record, strict, gate = '--record-ratchet' in argv, '--strict' in argv, '--shipped-strict' in argv
    argv = [argument for argument in argv if argument not in ('--record-ratchet', '--strict', '--shipped-strict')]
    root = Path(argv[0] if argv else Path(__file__).resolve().parents[1]).resolve()
    lines, failed = check(root, record, strict, ci_base(os.environ), gate)
    print('\n'.join(lines))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
