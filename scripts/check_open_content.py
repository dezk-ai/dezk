#!/usr/bin/env python3
"""docs/editions.md: fail when the dezk export ships a new file of a commercial family.

    python3 scripts/check_open_content.py [ROOT] [--update-baseline] [--strict] [--base COMMIT]

The files of ROOT (default: the repository) that ``scripts/dezk_export.json`` selects are the files of the
public ``dezk`` tree. The families file (``scripts/commercial_families.json`` in one top-level folder of ROOT; it does
not ship) names the commercial families of docs/editions.md decision 1 as
path patterns (fnmatch globs over the whole path, where ``*`` also matches ``/``). A shipped file is commercial
when a family names it and no ``keep_open`` entry names it; the first family that names it is its family.
``baseline`` lists the commercial files that the export shipped when a line was added, and it may not grow.
The check fails on a commercial file that is not in the baseline and on a ``keep_open`` entry that names no such
file. A stale baseline line, for a file that the export no longer ships or that is no longer commercial, does not
fail: the check prints it as a note, so that a change that frees a file need not edit the baseline, and parallel
split changes do not conflict on it. ``--update-baseline`` removes stale lines and never adds one; a cleanup change
or the final re-cut runs it.
It prints ``{"commercial": N, "families": {...}}``, the count of the shipped commercial files (not of the baseline
lines), so that each CI log shows what is left. Exit 0 with no failure, 1 otherwise.
The ratchet compares the baseline with the baseline of the base commit: ``--base``, or in CI the base that
``.gitlab/ci_scope.py`` uses (``CI_MERGE_REQUEST_DIFF_BASE_SHA`` in a merge request pipeline, else
``CI_COMMIT_BEFORE_SHA``). A line that the base baseline does not have is allowed only when the base commit shipped
the file and the classification of the base (its families and ``keep_open``) found the file open; the change then
reclassifies a shipped file. Every other added line fails: it is a new commercial file, or a file that the export
did not ship before. A stale line of the base is not a permit: a commercial file that its line covers but that the
export of the base did not ship fails as a new commercial file. With no base, or a base that this clone cannot
read, the ratchet prints that it is skipped. A base from before the registry change of 2026-11-26 holds its families in
``scripts/open_content.json``, and the ratchet reads them there.
The check also fails on an unreferenced module (:func:`unreferenced`): a shipped non-test Python module that no
shipped module imports or names, and that ``entry_points`` does not list as a reviewed entry point. A commercial module
that only commercial code used shipped under a neutral name this way (re-audit of 2026-11-25).
The export ships this check and ``scripts/open_content.json``, which holds only the neutral
structure rules (``NEUTRAL``), and dezk CI runs it on the dezk tree. That tree has no ``scripts/dezk_export.json`` and
no families file: each of its files ships, and the check says that the family part is skipped. A tree with the export
manifest and without the families file fails, so a lost file cannot turn the check off.
The entries of ``entry_points``, ``structure`` and ``allow`` are in the folder ``scripts/open_content/``, one
file for each source path or glob (``source_file``), so that two changes conflict only when they change the entries
of the same source. The content file keeps each of these keys with an empty value. An entry in the content file or in
the file of another source fails. The check reads the file and the folder as one content, and it writes each entry
back to the file of its source.
The structural checks take the reviewed ``allow`` entries of the content file first, each with its exact count.
S-f: the shipped content file may hold only the neutral keys, and the retired commercial list
``scripts/open_strings.json`` may not ship. With ``strict`` in the content file, or ``--strict``, the check has no
baseline: each structural finding and each family baseline line fails. A file name check: it does not read the content
of a file, and it is a review aid, not a security boundary.
A shipped Python file that the interpreter cannot parse fails each open check (``parse``): no findings from it would
pass its code unseen. Run the checks with the target Python (3.14), as CI does.
Gate lane of the eleventh audit: ``edition_branches`` counts each call of an edition reader in any context and
the edition tests of shipped shell scripts (GT2a, GT2b); a named fixture needs a reference as each other module does
(GT2c); each ``allow`` and ``entry_points`` entry needs a reason, and the strict content file has no reasonless
structure baseline (GT3); ``environment_editions`` counts a part lookup or an audit sink that takes its edition from
the environment, the settings or a configuration value instead of the tree (GT4).
Gate lane of the twelfth audit: a structure baseline entry needs exactly its count, as an allow entry does,
and an allow entry whose count is below 1 matches nothing and fails (GT1); ``unreferenced_symbols`` resolves each name
per module, counts the public names of top-level assignments too, and its allow entries name their ``symbols`` (GT2).
"""
import ast
import fnmatch
import json
import os
import re
import subprocess
import sys
from pathlib import Path

CONTENT = 'scripts/open_content.json'
# The entries of each source path are in one file of this folder (``source_file``), so that two changes
# conflict only when they change the entries of the same source.
CONTENT_FOLDER = 'scripts/open_content'
PER_SOURCE = ('entry_points', 'structure', 'allow')
EXPORT = 'scripts/dezk_export.json'
# The registry change of 2026-11-26 (S-f): the families file does not ship; the shipped content file holds only these neutral keys.
FAMILIES = 'scripts/commercial_families.json'
NEUTRAL = {'comment', 'entry_points', 'composition', 'lookup_modules', 'structure', 'allow', 'strict'}
RETIRED = ('scripts/open_strings.json',)
SKIP = {'.git', '.venv', 'node_modules', '__pycache__'}


def unreadable(path, error, check='check_open_content'):
    """A shipped Python file that the check cannot read or parse fails it, so that newer syntax under an
    older interpreter, or a file that is not UTF-8, cannot hide the file's code from the checks."""
    raise SystemExit(f'{check}: cannot parse {path} with Python {sys.version.split()[0]}: {error}; a file that '
                     'the check cannot read fails it (run the check with Python 3.14)')


def parse(path, text, check='check_open_content'):
    """The tree of one shipped Python file, or ``unreadable``."""
    try:
        return ast.parse(text, path)
    except (SyntaxError, ValueError) as error:
        unreadable(path, error, check)


def repository_files(root):
    """The paths of the files of ``root``: tracked and untracked files that git does not ignore, or every file
    when ``root`` is not a git work tree."""
    listed = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--cached', '--others', '--exclude-standard'],
                            capture_output=True, check=False)
    if listed.returncode == 0:
        paths = {name for name in listed.stdout.decode().split('\0') if name}
        return sorted(path for path in paths if (root / path).is_file() or (root / path).is_symlink())
    return sorted(path.relative_to(root).as_posix() for path in root.rglob('*')
                  if (path.is_file() or path.is_symlink()) and not SKIP & set(path.relative_to(root).parts))


def shipped(root):
    """The repository paths that the dezk export selects. The dezk tree has no export manifest: each of its files
    ships."""
    if not (root / EXPORT).is_file():
        return repository_files(root)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from dezk_export import selected
    manifest = json.loads((root / EXPORT).read_text())
    return [path for path in repository_files(root) if selected(path, manifest) is not None]


def exported_text(root):
    """``(pairs, derive)``: {repository path: export path} of the shipped files, and a function that gives the text
    of one file as the export writes it. The export rewrites some files (``dezk_export.derive``: the rewrite rules
    of the manifest, the links to left-out documents, the help-guide maps), so a check of the text
    (``scripts/check_open_vocabulary.py``) reads the text that ships, not the source text. A tree without the
    manifest (the dezk tree) is already exported."""
    if not (root / EXPORT).is_file():
        return {path: path for path in shipped(root)}, lambda out, text: text
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from dezk_export import GENERATED, derive, transformed
    manifest = json.loads((root / EXPORT).read_text())
    renamed = manifest.get('rename', {})
    pairs = {path: renamed.get(path, path) for path in shipped(root)}
    tree = set(pairs.values()) | set(GENERATED)
    folders = {out.rsplit('/', depth)[0] for out in tree for depth in range(1, out.count('/') + 1)}

    def present(relative):
        return relative.rstrip('/') in tree or relative.rstrip('/') in folders
    def read(path):
        return (root / path).read_text()
    return pairs, lambda out, text: derive(out, text, manifest, present, read) if transformed(out, manifest) else text


def data_file(root, name):
    """The data file ``name`` (such as ``scripts/commercial_families.json``) in one top-level folder of ``root``, or
    None. The commercial package holds these files, and the export leaves them out."""
    found = sorted(root.glob(f'*/{name}'))
    if len(found) > 1:
        raise SystemExit(f'{Path(name).stem}: more than one data file: {found}')
    return found[0] if found else None


def family(path, content):
    """The commercial family of ``path``, or None when it is open."""
    if any(fnmatch.fnmatchcase(path, entry) for entry in content['keep_open']):
        return None
    for name, entry in content['families'].items():
        if any(fnmatch.fnmatchcase(path, pattern) for pattern in entry['patterns']):
            return name
    return None


def classify(root, content):
    """``(commercial, unused)``: {path: family} of the shipped commercial files by the families data ``content``, and
    the ``keep_open`` entries that name no shipped file of a family. A per-source file of ``CONTENT_FOLDER`` takes its
    name from its source, and it holds only the content entries of that source (``merge_content`` fails each other
    key and each entry of another source), so the check classifies the source and not its data file."""
    files = [path for path in shipped(root) if not path.startswith(CONTENT_FOLDER + '/')]
    commercial = {path: name for path in files if (name := family(path, content))}
    named = [path for path in files if family(path, {**content, 'keep_open': {}})]
    unused = sorted(entry for entry in content['keep_open']
                    if not any(fnmatch.fnmatchcase(path, entry) for path in named))
    return commercial, unused


# The modules that a framework or the interpreter loads by convention, never by an import of their name.
CONVENTION = re.compile(r'(^|/)(__init__|__main__|manage|models|apps|admin|urls|settings|wsgi|asgi|conftest)\.py$'
                        r'|/migrations/|/management/commands/|/templatetags/|_schema_generated\.py$')
DOTTED = re.compile(r'[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+')
TEXT = re.compile(r'\.(py|sh|service|timer|yml|yaml|toml|json|cfg|ini|conf|md|txt|html|desktop)$|(^|/)Dockerfile')


def test_code(path):
    """True for a test module or the test support of ``testing/``: it neither counts as a reference nor needs one."""
    name = path.rsplit('/', 1)[-1]
    return name.startswith('test_') or name == 'tests.py' or path.startswith('testing/') or '/tests/' in f'/{path}'


def fixture_code(path):
    """True for a named fixture or test double outside the test modules: it counts as a reference, as a live
    fixture start does, but it needs none."""
    return re.search(r'fixture|_test_|test_cases|_memory\.py$', path.rsplit('/', 1)[-1]) is not None


def module_names(files):
    """{dotted name: path} of the shipped Python modules and packages."""
    table = {}
    for path in files:
        if path.endswith('.py'):
            parts = path[:-3].split('/')
            if parts[-1] == '__init__':
                parts = parts[:-1]
            if parts and all(part.isidentifier() for part in parts):
                table['.'.join(parts)] = path
    return table


def _resolved(name, folder, table):
    """The path of the module that ``name`` names from a file in ``folder``: the longest dotted prefix that is a
    module, as an absolute name, then from the file's own folder and ``scripts`` (both are on ``sys.path`` of a
    script), or None."""
    parts = name.split('.')
    for size in range(len(parts), 0, -1):
        head = '.'.join(parts[:size])
        for prefix in ('', folder.replace('/', '.') + '.' if folder else '', 'scripts.'):
            if prefix + head in table:
                return table[prefix + head]
    return None


def _walk_nodes(tree):
    """Iterative DFS yielding AST nodes with lower overhead than ast.walk."""
    stack = [tree]
    append = stack.append
    pop = stack.pop
    AST = ast.AST
    while stack:
        node = pop()
        yield node
        for field in node._fields:
            value = getattr(node, field, None)
            if isinstance(value, AST):
                append(value)
            elif type(value) is list:
                for item in value:
                    if isinstance(item, AST):
                        append(item)


def _references(path, text, table, *, _tree=None):
    """The shipped module paths that one Python file names: its imports (at module level, in a function, or
    relative) and each string constant that is a dotted module name (``importlib`` arguments, ``preload`` lists,
    ``commercial()`` names, ``-m`` arguments, ``module:attribute`` entry points)."""
    folder = path.rsplit('/', 1)[0] if '/' in path else ''
    package = folder.split('/')
    tree = parse(path, text) if _tree is None else _tree
    found = set()
    Import = ast.Import
    ImportFrom = ast.ImportFrom
    Constant = ast.Constant
    findall_dotted = DOTTED.findall
    for node in _walk_nodes(tree):
        node_type = type(node)
        names = []
        if node_type is Import:
            names = [alias.name for alias in node.names]
        elif node_type is ImportFrom:
            base = node.module or ''
            if node.level:
                base = '.'.join(package[:len(package) - node.level + 1] + ([base] if base else []))
            names = [base] + [f'{base}.{alias.name}' if base else alias.name for alias in node.names]
        elif node_type is Constant and type(node.value) is str and len(node.value) < 200:
            val = node.value
            names = [match.replace('/', '.') for match in findall_dotted(val.replace(':', ' '))]
            if val.startswith('.') and val[1:].isidentifier():
                names.append(val[1:])
            if '.py' in val:
                names += [name[:-3].replace('/', '.') for name in re.findall(r'[\w/]+\.py\b', val)]
        for name in names:
            target = _resolved(name, folder, table) if name else None
            if target is not None and target != path:
                found.add(target)
    return found


def _analyze_python_file(path, text, table, composition, lookups):
    """Parse one Python file once and extract facts, refs, and public names."""
    tree = parse(path, text)
    tested = not test_code(path)
    folder = path.rsplit('/', 1)[0] if '/' in path else ''
    package = folder.split('/')
    in_composition = path in composition
    in_lookups = path in lookups

    found, defined, used = {}, set(), []
    refs = set()
    words = {}
    pub_names = []
    if tested:
        if not path.startswith(CONTENT_FOLDER + '/') and path != CONTENT:
            for word in SYMBOL_WORD.findall(text):
                words[word] = words.get(word, 0) + 1
        if not fixture_code(path) and not CONVENTION.search(path):
            pub_names = list(_public_names(tree))
        # Role literals check (top-level body only)
        for statement in tree.body:
            targets = statement.targets if isinstance(statement, ast.Assign) else [
                statement.target] if isinstance(statement, ast.AnnAssign) and statement.value is not None else []
            if any(isinstance(target, ast.Name) and ROLE_SET.search(target.id) for target in targets):
                for item in _walk_nodes(statement.value):
                    if isinstance(item, ast.Constant) and item.value in KEPT_ROLE_NAMES:
                        found['role_literals'] = found.get('role_literals', 0) + 1
        editions = {alias.asname or alias.name for node in tree.body if isinstance(node, ast.ImportFrom)
                    and (node.module or '').endswith('edition') for alias in node.names if alias.name in EDITION_NAMES}
    else:
        editions = set()
        # Fast path for test files: after parse() succeeds, only path/re_path name= kwargs matter.
        if 'path' not in text:
            return path, found, defined, used, refs, words, pub_names

    # Single iterative AST walk collecting imports and rule-relevant nodes
    names = {'plugins', 'require'} if (tested and path.endswith('/plugins.py')) else set()
    modules = set()
    part_names = {}
    part_modules = set()
    groups = set()
    calls = []
    compares = []
    class_defs = []
    func_defs = []

    Import = ast.Import
    ImportFrom = ast.ImportFrom
    Call = ast.Call
    Compare = ast.Compare
    ClassDef = ast.ClassDef
    FunctionDef = ast.FunctionDef
    AsyncFunctionDef = ast.AsyncFunctionDef
    Constant = ast.Constant
    findall_dotted = DOTTED.findall

    for node in _walk_nodes(tree):
        nt = type(node)
        if nt is Call:
            calls.append(node)
        elif not tested:
            continue
        elif nt is Import:
            for alias in node.names:
                aname = alias.name
                asname = alias.asname or aname
                if aname.endswith('.plugins'):
                    modules.add(asname)
                if aname.endswith('.extensions'):
                    part_modules.add(asname)
                target = _resolved(aname, folder, table)
                if target is not None and target != path:
                    refs.add(target)
        elif nt is ImportFrom:
            mod = node.module or ''
            source = mod.rsplit('.', 1)[-1]
            is_plugins = source == 'plugins'
            is_extensions = source == 'extensions'
            is_ed_features = mod.endswith('edition_features')
            base = '.'.join(package[:len(package) - node.level + 1] + ([mod] if mod else [])) if node.level else mod
            if base:
                target = _resolved(base, folder, table)
                if target is not None and target != path:
                    refs.add(target)
            for alias in node.names:
                aname = alias.name
                asname = alias.asname or aname
                if aname == 'provider_hooks' or (is_plugins and aname in LOOKUPS):
                    names.add(asname)
                elif aname == 'plugins' and not is_plugins:
                    modules.add(asname)
                if is_extensions and aname in PART_LOOKUPS:
                    part_names[asname] = aname
                elif aname == 'extensions':
                    part_modules.add(asname)
                if is_ed_features and aname == 'enabled':
                    groups.add(asname)
                full_name = f'{base}.{aname}' if base else aname
                if full_name:
                    target = _resolved(full_name, folder, table)
                    if target is not None and target != path:
                        refs.add(target)
        elif nt is Constant and type(node.value) is str and len(node.value) < 200:
            val = node.value
            if '.' in val or '/' in val:
                for match in findall_dotted(val.replace(':', ' ')):
                    target = _resolved(match.replace('/', '.'), folder, table)
                    if target is not None and target != path:
                        refs.add(target)
            if val.startswith('.') and val[1:].isidentifier():
                target = _resolved(val[1:], folder, table)
                if target is not None and target != path:
                    refs.add(target)
            if '.py' in val:
                for py_name in re.findall(r'[\w/]+\.py\b', val):
                    target = _resolved(py_name[:-3].replace('/', '.'), folder, table)
                    if target is not None and target != path:
                        refs.add(target)
        elif nt is Compare:
            if not in_composition:
                compares.append(node)
        elif nt is ClassDef:
            class_defs.append(node)
        elif nt is FunctionDef or nt is AsyncFunctionDef:
            func_defs.append(node)

    def add(check):
        found[check] = found.get(check, 0) + 1

    for node in calls:
        func, called = node.func, _name(node.func)
        if called in ('path', 're_path'):
            defined |= {item.value.value for item in node.keywords if item.arg == 'name'
                        and isinstance(item.value, ast.Constant) and type(item.value.value) is str}
        if not tested:
            continue
        if not in_composition and node.args and isinstance(node.args[0], ast.Constant) and type(
                node.args[0].value) is str and ((isinstance(func, ast.Name) and func.id in groups) or (
                isinstance(func, ast.Attribute) and func.attr == 'enabled' and _name(func.value) == 'edition_features')):
            add('group_branches')
        if called in EDITION_READERS and not in_composition:
            add('edition_branches')
        if not in_composition and _environment_edition(node):
            add('environment_editions')
        if not in_composition and environment_lookup(node, part_names, part_modules):
            add('environment_lookups')
        if not in_lookups and ((isinstance(func, ast.Name) and func.id in names) or (
                isinstance(func, ast.Attribute) and (func.attr == 'provider_hooks' or (
                    func.attr in LOOKUPS and _name(func.value) in modules)))):
            add('plugin_lookups')
        if called in URL_CALLS | {'NotOffered'} and node.args and isinstance(node.args[0], ast.Constant) \
                and type(node.args[0].value) is str and re.fullmatch(r'[\w:-]+', node.args[0].value) \
                and (called != 'redirect' or ':' in node.args[0].value or '-' in node.args[0].value):
            used.append(node.args[0].value)

    for node in compares:
        operands = [node.left, *node.comparators]
        strings = {item.value for item in operands if isinstance(item, ast.Constant)}
        if not any(isinstance(item, ast.Call) and _name(item.func) in EDITION_READERS for item in operands) and (
                any((isinstance(item, ast.Name) and item.id in editions) or (
                    isinstance(item, ast.Attribute) and item.attr in EDITION_NAMES
                    and _name(item.value) == 'edition') for item in operands) or (
                strings & {'open', 'commercial'} and any(_edition_read(item) for item in operands))):
            add('edition_branches')

    for node in class_defs:
        if re.match(r'No[A-Z]', node.name):
            add('stand_ins')

    for node in func_defs:
        body = node.body[1:] if node.body and isinstance(node.body[0], ast.Expr) and isinstance(
            node.body[0].value, ast.Constant) else node.body
        if len(body) == 1 and isinstance(body[0], ast.Raise) and body[0].exc is not None and _name(
                body[0].exc.func if isinstance(body[0].exc, ast.Call) else body[0].exc) in REFUSALS:
            add('stand_ins')

    return path, found, defined, used, refs, words, pub_names


def _analyze_python_batch(args):
    items, table, composition, lookups = args
    return [_analyze_python_file(path, text, table, composition, lookups) for path, text in items]


def _build_py_cache(root, files, content, *, include_tests=True):
    """Single-pass parse + analysis of every shipped Python file, shared by unreferenced() and structure()."""
    table = module_names(files)
    composition = set(content.get('composition', ()))
    lookups = set(content.get('lookup_modules', ()))
    texts = {}
    py_items = []
    for path in files:
        if not include_tests and test_code(path):
            continue
        if path.endswith(('.py', '.html', *FRONTEND)) or TEXT.search(path):
            try:
                text = (root / path).read_text()
            except (OSError, UnicodeDecodeError) as error:
                if path.endswith('.py'):
                    unreadable(path, error)
                continue
            texts[path] = text
            if path.endswith('.py'):
                py_items.append((path, text))
    results = []
    if len(py_items) >= 100 and hasattr(os, 'fork'):
        import multiprocessing
        from concurrent.futures import ProcessPoolExecutor
        from concurrent.futures.process import BrokenProcessPool
        workers = min(os.cpu_count() or 1, 8)
        if workers > 1:
            size = (len(py_items) + workers - 1) // workers
            batches = [(py_items[i:i + size], table, composition, lookups)
                       for i in range(0, len(py_items), size)]
            try:
                ctx = multiprocessing.get_context('fork')
                with ProcessPoolExecutor(max_workers=len(batches), mp_context=ctx) as pool:
                    for batch_res in pool.map(_analyze_python_batch, batches):
                        results.extend(batch_res)
            except (OSError, PermissionError, BrokenProcessPool):
                results = []
    if not results:
        for path, text in py_items:
            results.append(_analyze_python_file(path, text, table, composition, lookups))
    by_path = {res[0]: res for res in results}
    return {'table': table, 'texts': texts, 'py': by_path}


def unreferenced(root, files, entry_points, *, _cache=None):
    """``(findings, unused)``: the shipped non-test Python modules that no shipped module names and that are not
    reviewed entry points, and the ``entry_points`` entries that name no such module. A named fixture
    (``fixture_code``) names the modules that it imports, and it needs a reference as each other module does.

    A non-Python file (a shell script, a unit, CI, a TOML or JSON file, a document) that names the path of a
    script under ``scripts/`` or ``guest/``, or its dotted name, makes it an entry point too. A test module names
    nothing: a module that only tests import is unreferenced. A static check: it does not see a name built at run
    time, and it is a review aid, not a security boundary."""
    if _cache is not None:
        table = _cache['table']
        texts = {path: text for path, text in _cache['texts'].items()
                 if not test_code(path) and TEXT.search(path)
                 and path != CONTENT and not path.startswith(CONTENT_FOLDER + '/')}
        py_cache = _cache['py']
    else:
        table = module_names(files)
        texts = {}
        for path in files:
            if test_code(path) or not TEXT.search(path) or path == CONTENT or path.startswith(CONTENT_FOLDER + '/'):
                continue
            try:
                texts[path] = (root / path).read_text()
            except (OSError, UnicodeDecodeError) as error:
                if path.endswith('.py'):
                    unreadable(path, error)
                continue
        py_cache = None
    # GT2c: a fixture is a candidate too, so a fixture that only commercial code or a test names fails.
    candidates = {path for path in table.values() if path.endswith('.py') and not test_code(path)
                  and not CONVENTION.search(path)}
    named = set()
    for path, text in texts.items():
        if path.endswith('.py'):
            named |= py_cache[path][4] if (py_cache is not None and path in py_cache) else _references(path, text, table)
    rest = '\n'.join(text for path, text in texts.items() if not path.endswith('.py'))
    # A unit, CI or a shell script names any module by its dotted name (``python -m``) or its path; a document
    # names only a script of ``scripts/`` or ``guest/`` that an operator runs.
    run = '\n'.join(text for path, text in texts.items() if not path.endswith(('.py', '.md')))
    for path in candidates - named:
        if path in run or re.search(r'(?<![\w.])' + re.escape(path[:-3].replace('/', '.')) + r'\b', run):
            named.add(path)
    # A guest image file, a unit or a shell script of the same tree names a script by its file name.
    local = '\n'.join(text for path, text in texts.items()
                      if not path.endswith(('.py', '.md')) and path.startswith(('guest/', 'docker/', 'scripts/')))
    for path in candidates - named:
        if path.startswith(('scripts/', 'guest/')) and (
                path in rest or path[:-3].replace('/', '.') in rest
                or re.search(r'(?<![\w.-])' + re.escape(path.rsplit('/', 1)[-1]) + r'\b', local)):
            named.add(path)
    allowed = {path for path in entry_points if path in candidates}
    findings = sorted(candidates - named - allowed)
    unused = sorted(path for path in entry_points if path not in candidates or path in named)
    return findings, unused


# The registry change of 2026-11-26 (section 4B): structural checks in ratchet mode. Each check counts findings per shipped file;
# ``structure`` in the content file is the baseline {check: {path: count}}. A count above or below the baseline fails
# (GT1: a lower count fails until --update-baseline lowers it), and the total of a check may not grow against the
# base commit. The checks name no feature.
IMPORT_ALIAS = re.compile(r"""(?:from\s*|import\s*\(\s*|import\s+)['"]@enterprise/""")
EMPTY_FORM = re.compile(r"""\bimport\b|'[^']+'|"[^"]+"|`[^`]+`|<[A-Za-z]""")
LOOKUPS = {'plugins', 'require', 'provider_hooks'}
EDITION_NAMES = {'OPEN', 'COMMERCIAL'}
REFUSALS = {'ProviderDenied', 'NotOffered'}
URL_CALLS = {'reverse', 'reverse_lazy', 'redirect', 'resolve_url'}
TEMPLATE_URL = re.compile(r"""\{%\s*url\s+['"]([^'"]+)['"]""")
SYMBOL_WORD = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
FRONTEND = ('.ts', '.tsx', '.js', '.mjs')
# GT2a: a call of an edition reader is a branch on the edition in any context (an if test, a return, an
# assignment or a boolean operand), and it counts once. ``launch_edition_of(args)`` reads ``args.edition`` or the tree.
EDITION_READERS = {'open_tree', 'own_edition', 'selected_edition', 'launch_edition_of'}
# Note: a placeholder role name that is kept as a stored and wire name of a commercial service
# ('custody'), in a module-level closed role set (a name that ends in ROLES), is ``role_literals``: each needs a reviewed
# entry, so the kept name does not spread unseen.
KEPT_ROLE_NAMES = {'custody'}
ROLE_SET = re.compile(r'(^|_)ROLES$')
# GT2b: a line of a shipped shell script that tests an edition value: a test or comparison of an edition
# variable, or a case pattern on an edition. An assignment (``edition=commercial``) is not a branch.
SHELL_EDITION = re.compile(
    r'(?i)(?:\[\[?|\btest\s|\bcase\s|==|!=|\s=\s|^\s*[^\s()#]*\))[^\n]*?(?:\$\{?\w*edition\w*\}?|\b\w*[._]edition\b)'
    r'|\$\{?\w*edition\w*\}?"?\s*!?==?\s'
    r'|^\s*[^\s()#]*\bedition\b[^\s()]*\)')
# GT4: a commercial tree decides by the tree, not by the environment. A part lookup or an audit sink
# whose edition comes from the environment, the settings or a configuration value (``{'DEZK_EDITION':
# settings.DEZK_EDITION}``, ``audit_sink(..., edition=config_value)``) takes the open answer when DEZK_EDITION=open
# is set by hand. An edition name (``COMMERCIAL``, ``OPEN``) or an expression of ``open_tree()`` is the tree's own.
EDITION_KEYS = {'DEZK_EDITION', 'EDITION_ENVIRONMENT'}
# The part lookups of ``workspaces.extensions`` and the position of their ``environment`` argument. Without
# one, a lookup reads the registries of the tree's edition. A lookup that passes another environment (``os.environ``,
# a variable, ``**options``, or a choice whose branch is one of these or a mapping of another edition) takes the open
# answer when DEZK_EDITION=open is set by hand, so it counts (``environment_lookups``). GT4 counts a mapping argument.
PART_LOOKUPS = {'registry': 1, 'part': 2, 'manifest': 0, 'launch_services': 0, 'launch_phase': 1, 'launch_part': 1,
                'require_launch_part': 1, 'provider': 1, 'provided': 1}


def _strip_script_comments(text):
    return re.sub(r'//[^\n]*|/\*.*?\*/', '', text, flags=re.S)


def _name(node):
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None


def _edition_read(node):
    """Whether ``node`` reads an edition name: ``edition`` or ``x.edition``, ``getattr(x, 'edition', ...)`` or
    ``x.get('edition', ...)``."""
    if _name(node) == 'edition':
        return True
    return isinstance(node, ast.Call) and _name(node.func) in ('getattr', 'get') and any(
        isinstance(item, ast.Constant) and item.value == 'edition' for item in node.args[:2])


def _tree_edition(node):
    """Whether ``node`` names the tree's own edition: an edition name (``COMMERCIAL``, ``'open'``) or an expression
    that calls ``open_tree()``."""
    if isinstance(node, ast.Constant):
        return node.value in ('open', 'commercial')
    if _name(node) in EDITION_NAMES:
        return True
    return any(isinstance(item, ast.Call) and _name(item.func) == 'open_tree' for item in ast.walk(node))


def _environment_edition(node):
    """GT4: whether the call ``node`` gives a part lookup an edition that is not the tree's own: an argument dict
    whose ``DEZK_EDITION`` key holds another value, or the ``edition`` keyword of ``audit_sink``."""
    for item in [*node.args, *(keyword.value for keyword in node.keywords)]:
        if isinstance(item, ast.Dict) and any(
                key is not None and ((isinstance(key, ast.Constant) and key.value in EDITION_KEYS) or _name(key) in
                                     EDITION_KEYS) and not _tree_edition(value)
                for key, value in zip(item.keys, item.values, strict=True)):
            return True
    return _name(node.func) == 'audit_sink' and any(
        keyword.arg == 'edition' and not _tree_edition(keyword.value) for keyword in node.keywords)


def _tree_environment(node, top=True):
    """Whether the ``environment`` argument ``node`` of a part lookup keeps the tree's edition: None, a mapping
    (GT4 checks a mapping argument), or a choice between None and mappings whose edition keys hold the tree's own
    edition."""
    if isinstance(node, ast.Constant) and node.value is None:
        return True
    if isinstance(node, ast.IfExp):
        return _tree_environment(node.body, False) and _tree_environment(node.orelse, False)
    return isinstance(node, ast.Dict) and None not in node.keys and (top or all(
        ((isinstance(key, ast.Constant) and key.value in EDITION_KEYS) or _name(key) in EDITION_KEYS)
        and _tree_edition(value) for key, value in zip(node.keys, node.values, strict=True)))


def _part_lookup_names(tree):
    """``(names, modules)``: the local names of the part lookups that one module imports from an ``extensions``
    module, and the local names of such a module."""
    names, modules = {}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            source = (node.module or '').rsplit('.', 1)[-1]
            for alias in node.names:
                if source == 'extensions' and alias.name in PART_LOOKUPS:
                    names[alias.asname or alias.name] = alias.name
                elif alias.name == 'extensions':
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            modules |= {alias.asname or alias.name for alias in node.names if alias.name.endswith('.extensions')}
    return names, modules


def environment_lookup(node, names, modules):
    """Whether the call ``node`` is a part lookup that passes an environment other than the tree's."""
    func = node.func
    if isinstance(func, ast.Name) and func.id in names:
        lookup = names[func.id]
    elif isinstance(func, ast.Attribute) and func.attr in PART_LOOKUPS and (
            _name(func.value) in modules or (isinstance(func.value, ast.Attribute) and func.value.attr == 'extensions')):
        lookup = func.attr
    else:
        return False
    position = PART_LOOKUPS[lookup]
    given = [item.value for item in node.keywords if item.arg == 'environment']
    given += node.args[position:position + 1]
    return any(isinstance(item, ast.Starred) or not _tree_environment(item) for item in given) or any(
        item.arg is None for item in node.keywords)


def _lookup_names(tree, path):
    """The local names that call the plugin lookups in one module, and the names of the plugin module itself."""
    names, modules = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            source = (node.module or '').rsplit('.', 1)[-1]
            for alias in node.names:
                if alias.name == 'provider_hooks' or (source == 'plugins' and alias.name in LOOKUPS):
                    names.add(alias.asname or alias.name)
                elif alias.name == 'plugins' and source != 'plugins':
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.endswith('.plugins'):
                    modules.add(alias.asname or alias.name)
    if path.endswith('/plugins.py'):
        names |= {'plugins', 'require'}
    return names, modules


def python_facts(path, text, composition, lookups):
    """``(counts, defined, used)`` for one shipped Python module, in one walk of its tree: {check: count}, the URL
    names that it defines (``name=`` of ``path`` and ``re_path``) and the URL names that it uses."""
    tree = parse(path, text)
    found, defined, used = {}, set(), []

    def add(check):
        found[check] = found.get(check, 0) + 1
    names, modules = _lookup_names(tree, path)
    part_names, part_modules = _part_lookup_names(tree)
    editions = {alias.asname or alias.name for node in tree.body if isinstance(node, ast.ImportFrom)
                and (node.module or '').endswith('edition') for alias in node.names if alias.name in EDITION_NAMES}
    # WRONG REASON 8 of the sixth audit: a call of the feature group switch with a group name (``enabled('<group>')``
    # of tenancy.edition_features, imported at any level) is a branch on the edition too.
    groups = {alias.asname or alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
              and (node.module or '').endswith('edition_features') for alias in node.names if alias.name == 'enabled'}
    tested = not test_code(path)
    for statement in tree.body if tested else ():
        targets = statement.targets if isinstance(statement, ast.Assign) else [
            statement.target] if isinstance(statement, ast.AnnAssign) and statement.value is not None else []
        if any(isinstance(target, ast.Name) and ROLE_SET.search(target.id) for target in targets):
            for item in ast.walk(statement.value):
                if isinstance(item, ast.Constant) and item.value in KEPT_ROLE_NAMES:
                    add('role_literals')
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func, called = node.func, _name(node.func)
            if called in ('path', 're_path'):
                defined |= {item.value.value for item in node.keywords if item.arg == 'name'
                            and isinstance(item.value, ast.Constant) and type(item.value.value) is str}
            if not tested:
                continue
            if path not in composition and node.args and isinstance(node.args[0], ast.Constant) and type(
                    node.args[0].value) is str and ((isinstance(func, ast.Name) and func.id in groups) or (
                    isinstance(func, ast.Attribute) and func.attr == 'enabled' and _name(func.value) == 'edition_features')):
                add('group_branches')
            if called in EDITION_READERS and path not in composition:
                add('edition_branches')
            if path not in composition and _environment_edition(node):
                add('environment_editions')
            if path not in composition and environment_lookup(node, part_names, part_modules):
                add('environment_lookups')
            if path not in lookups and ((isinstance(func, ast.Name) and func.id in names) or (
                    isinstance(func, ast.Attribute) and (func.attr == 'provider_hooks' or (
                        func.attr in LOOKUPS and _name(func.value) in modules)))):
                add('plugin_lookups')
            if called in URL_CALLS | {'NotOffered'} and node.args and isinstance(node.args[0], ast.Constant) \
                    and type(node.args[0].value) is str and re.fullmatch(r'[\w:-]+', node.args[0].value) \
                    and (called != 'redirect' or ':' in node.args[0].value or '-' in node.args[0].value):
                used.append(node.args[0].value)
        elif not tested:
            continue
        elif isinstance(node, ast.Compare) and path not in composition:
            operands = [node.left, *node.comparators]
            strings = {item.value for item in operands if isinstance(item, ast.Constant)}
            # WRONG REASON 8 of the tenth audit: ``getattr(args, 'edition', ...)`` and ``config.get('edition')``
            # read the edition name as ``args.edition`` does.
            # A comparison with an edition reader's call is counted at the call (GT2a). ``edition.OPEN`` is an edition
            # name; another class's ``OPEN`` member (``NamespaceState.OPEN``) is not.
            if not any(isinstance(item, ast.Call) and _name(item.func) in EDITION_READERS for item in operands) and (
                    any((isinstance(item, ast.Name) and item.id in editions) or (
                        isinstance(item, ast.Attribute) and item.attr in EDITION_NAMES
                        and _name(item.value) == 'edition') for item in operands) or (
                    strings & {'open', 'commercial'} and any(_edition_read(item) for item in operands))):
                add('edition_branches')
        elif isinstance(node, ast.ClassDef) and re.match(r'No[A-Z]', node.name):
            add('stand_ins')
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body[1:] if node.body and isinstance(node.body[0], ast.Expr) and isinstance(
                node.body[0].value, ast.Constant) else node.body
            if len(body) == 1 and isinstance(body[0], ast.Raise) and body[0].exc is not None and _name(
                    body[0].exc.func if isinstance(body[0].exc, ast.Call) else body[0].exc) in REFUSALS:
                add('stand_ins')
    return found, defined, used


# Django's admin names its model pages itself; they are in no URL table.
ADMIN_PAGE = re.compile(r'admin:\w+_(changelist|change|add|delete|history)$')


# Names that a framework reads by convention: Django reads ``urlpatterns`` of a URL module that a setting names.
FRAMEWORK_NAMES = {'main', 'Command', 'Migration', 'urlpatterns'}


def _public_names(tree):
    """The public top-level names of one module: its functions and classes, and the names that a top-level
    assignment binds (GT2: a dead table, such as a ``FINGERPRINTS`` mapping, is a symbol too). A Django model
    class (a ``Model`` base) is not one: the app registry loads each model of an imported module."""
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and any(_name(base) == 'Model' for base in node.bases):
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.name
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Name):
                    yield target.id


def unreferenced_symbols(files, texts, *, _cache=None):
    """{path: [name]} of the public top-level functions, classes and assigned names of shipped non-test modules that
    no shipped non-test file names other than at their definition (H4 of the fourth audit). GT2: the check
    resolves each name per module. A name counts as named only in its own module (more than once) or in a file that
    names that module (an import, a dotted module name or a script path, as ``_references`` reads them), so a symbol of
    the same name in another module does not hide a dead one. A word check: a name built at run time is not seen, and
    a name that is also an ordinary word in a referring file counts as named."""
    table = _cache['table'] if _cache is not None else module_names(files)
    py_cache = _cache['py'] if _cache is not None else None
    referrers, words = {}, {}
    for path, text in texts.items():
        # GT3: the reason of an entry in the content data does not name its own symbol. A document names no
        # symbol for the interpreter.
        if test_code(path) or path == CONTENT or path.startswith(CONTENT_FOLDER + '/') or path.endswith('.md'):
            continue
        if py_cache is not None and path in py_cache:
            words[path] = py_cache[path][5]
            named = py_cache[path][4]
        else:
            found = {}
            for word in SYMBOL_WORD.findall(text):
                found[word] = found.get(word, 0) + 1
            words[path] = found
            if path.endswith('.py'):
                named = _references(path, text, table)
            else:
                folder = path.rsplit('/', 1)[0] if '/' in path else ''
                dotted = [match for match in DOTTED.findall(text.replace(':', ' '))]
                dotted += [name[:-3].replace('/', '.') for name in re.findall(r'[\w/]+\.py\b', text)]
                named = {target for name in dotted if (target := _resolved(name, folder, table)) is not None}
        for target in named:
            referrers.setdefault(target, set()).add(path)
    found = {}
    for path in files:
        text = texts.get(path)
        if text is None or not path.endswith('.py') or test_code(path) or fixture_code(path) or CONVENTION.search(path):
            continue
        own = words.get(path, {})
        pub_names = py_cache[path][6] if (py_cache is not None and path in py_cache) else _public_names(parse(path, text))
        for name in pub_names:
            if name.startswith('_') or name in FRAMEWORK_NAMES or own.get(name, 0) > 1 or any(
                    name in words.get(other, {}) for other in referrers.get(path, ())):
                continue
            found.setdefault(path, []).append(name)
    return found


def structure(root, files, content, symbols=None, *, _cache=None):
    """{check: {path: count}} of the structural checks over the shipped ``files``. GT2: ``symbols``, a dict,
    receives {path: [name]} of the ``unreferenced_symbols`` findings."""
    composition = set(content.get('composition', ()))
    lookups = set(content.get('lookup_modules', ()))
    if _cache is not None:
        texts = _cache['texts']
        py_cache = _cache['py']
    else:
        texts = {}
        for path in files:
            if path.endswith(('.py', '.html', *FRONTEND)) or TEXT.search(path):
                try:
                    texts[path] = (root / path).read_text()
                except (OSError, UnicodeDecodeError) as error:
                    if path.endswith('.py'):
                        unreadable(path, error)
                    continue
        py_cache = None
    result = {check: {} for check in ('extension_imports', 'plugin_lookups', 'edition_branches', 'group_branches',
                                      'stand_ins', 'url_names', 'unreferenced_symbols', 'environment_editions',
                                      'environment_lookups', 'role_literals')}

    def add(check, path, hits=1):
        if hits:
            result[check][path] = result[check].get(path, 0) + hits
    defined, used = set(), {}
    for path, text in texts.items():
        if path.endswith(FRONTEND):
            plain = _strip_script_comments(text)
            add('extension_imports', path, len(IMPORT_ALIAS.findall(plain)))
            if path.endswith('/no-extensions.ts') and EMPTY_FORM.search(plain):
                add('extension_imports', path)
        elif path.endswith('.py'):
            if py_cache is not None and path in py_cache:
                _, counts, names, uses = py_cache[path][:4]
            else:
                counts, names, uses = python_facts(path, text, composition, lookups)
            for check, hits in counts.items():
                add(check, path, hits)
            defined |= names
            used[path] = uses
        elif path.endswith('.html') and not test_code(path):
            used[path] = TEMPLATE_URL.findall(text)
        elif path.endswith('.sh') and not test_code(path):
            add('edition_branches', path, sum(1 for line in text.splitlines()
                                              if not line.lstrip().startswith('#') and SHELL_EDITION.search(line)))
    for path, uses in used.items():
        add('url_names', path, sum(1 for name in uses if name.rsplit(':', 1)[-1] not in defined
                                   and not ADMIN_PAGE.match(name)))
    names = unreferenced_symbols(files, texts, _cache=_cache)
    result['unreferenced_symbols'] = {path: len(found) for path, found in names.items()}
    if symbols is not None:
        symbols.update(names)
    return result


def structure_lines(root, structure_found, baseline, base, update, strict=False, allow=(), symbols=None):
    """``(lines, failed, baseline)``: the ratchet of the structural checks. The reviewed ``allow`` entries
    ``{check, file, count, reason}`` (``file`` is a glob) take findings first, and each needs exactly its count, which
    is at least 1: an entry that allows no finding matches nothing. GT2: an ``unreferenced_symbols`` entry also
    names its ``symbols`` (``symbols`` gives {path: [name]} of the findings), one for each finding that it takes, and a
    named symbol that the check does not find in a file of the entry fails. In strict mode the baseline must be
    empty, and each other finding fails. GT1: a baseline entry needs exactly its count too; a lower count fails
    until ``--update-baseline`` lowers it, so a stale count cannot hide a new finding."""
    lines, failed, lower = [], False, []
    symbols = {} if symbols is None else symbols
    used, rest, named = [0] * len(allow), {}, [set() for _ in allow]
    for check, found in structure_found.items():
        for path, hits in sorted(found.items()):
            left = list(symbols.get(path, ())) if check == 'unreferenced_symbols' else None
            for index, entry in enumerate(allow):
                if entry['check'] != check or not fnmatch.fnmatchcase(path, entry['file']):
                    continue
                if left is not None:
                    taken = [name for name in left if name in entry.get('symbols', ()) and name not in named[index]]
                    named[index] |= set(taken)
                    left = [name for name in left if name not in taken]
                    used[index] += len(taken)
                    hits -= len(taken)
                    continue
                taken = min(hits, max(entry['count'], 0) - used[index])
                used[index] += taken
                hits -= taken
            if hits:
                rest.setdefault(check, {})[path] = hits
                if left:
                    symbols[path] = left
    for index, entry in enumerate(allow):
        where = f'{CONTENT_FOLDER}/{source_file(entry["file"])}: the allow entry for {entry["check"]} in {entry["file"]}'
        if not _reason(entry.get('reason')):
            failed = True
            lines.append(f'{where} gives no reason; state why the open file keeps the finding, or fix the code')
        if type(entry['count']) is not int or entry['count'] < 1:
            failed = True
            lines.append(f'{where} allows {entry["count"]} findings; an entry that allows no finding matches '
                         f'nothing, remove it')
            continue
        if entry['check'] == 'unreferenced_symbols':
            listed = entry.get('symbols')
            if not isinstance(listed, list) or len(listed) != entry['count'] or len(set(listed)) != len(listed):
                failed = True
                lines.append(f'{where} names no list of {entry["count"]} distinct symbols; name each symbol that it '
                             f'allows in symbols')
                continue
            elif missing := sorted(set(listed) - named[index]):
                failed = True
                lines.append(f'{where} names {", ".join(missing)}, which the check does not find unreferenced in '
                             f'{entry["file"]}; remove the name and lower its count')
                continue
        if used[index] != entry['count']:
            failed = True
            lines.append(f'{where} allows {entry["count"]} findings, but the check found {used[index]}; lower its '
                         f'count or remove it')
    structure_found = {check: rest.get(check, {}) for check in structure_found}
    if strict and any(any(entries.values()) for entries in baseline.values()):
        failed = True
        lines.append(f'{CONTENT}: the strict check has no structure baseline; remove the structure entries')
        # GT3: a baseline entry has no reason. Each one is named, so that its lane gives the reason in an allow
        # entry or moves the code.
        lines += [f'{CONTENT_FOLDER}/{source_file(path)}: the structure entry for {check} in {path} ({hits}) gives no '
                  f'reason; replace it with a reviewed allow entry {{check, file, count, reason}}, or fix the code'
                  for check, entries in sorted(baseline.items()) for path, hits in sorted(entries.items()) if hits]
    limit = 'the strict check allows' if strict else 'the baseline allows'
    for check, found in structure_found.items():
        allowed = {} if strict else baseline.get(check, {})
        for path, hits in sorted(found.items()):
            if hits > allowed.get(path, 0):
                failed = True
                names = f' ({", ".join(symbols[path])})' if check == 'unreferenced_symbols' and symbols.get(path) else ''
                lines.append(f'{path}: {hits} findings of the structural check {check}{names}, {limit} '
                             f'{allowed.get(path, 0)}; use the extension registry and leave the commercial code in '
                             f'the commercial package')
        lower += [(check, path, hits, found.get(path, 0)) for path, hits in sorted(allowed.items())
                  if found.get(path, 0) < hits]
    if strict:
        return lines, failed, baseline
    if update:
        baseline = {check: {path: min(hits, structure_found.get(check, {}).get(path, 0))
                            for path, hits in sorted(entries.items()) if structure_found.get(check, {}).get(path)}
                    for check, entries in baseline.items()}
        lower = []
    if lower:
        failed = True
        lines += [f'{CONTENT_FOLDER}/{source_file(path)}: the structure baseline of {check} in {path} is {hits}, but '
                  f'the check found {now}; the count must be exact, lower it (--update-baseline)'
                  for check, path, hits, now in lower]
    if base is not None:
        try:
            old = content_at_base(root, base).get('structure')
        except (subprocess.CalledProcessError, ValueError):
            old = None
        for check, entries in (baseline.items() if old is not None else ()):
            if check in old and sum(entries.values()) > sum(old[check].values()):
                failed = True
                lines.append(f'{CONTENT}: the structure baseline of {check} grows from {sum(old[check].values())} to '
                             f'{sum(entries.values())} against the base {base[:12]}, refused')
    return lines, failed, baseline


def _reason(value):
    """GT3: whether ``value`` is a stated reason: a string that is not blank."""
    return isinstance(value, str) and bool(value.strip())


def shipped_data(content, files):
    """S-f: a line for each key of the shipped content file that is not a neutral structure rule, and for each
    retired commercial list that the tree ships."""
    lines = [f'{CONTENT}: the key {key} is not a neutral structure rule (S-f); the commercial family data is in '
             f'{FAMILIES} of the commercial package, which does not ship' for key in sorted(set(content) - NEUTRAL)]
    lines += [f'{path}: a retired commercial list ships (S-f); the commercial strings are in the vocabulary data of '
              f'the commercial package' for path in RETIRED if path in files]
    lines += [f'{CONTENT_FOLDER}/{source_file(path)}: entry_points {path} gives no reason; state how the module runs'
              for path, reason in sorted(content.get('entry_points', {}).items()) if not _reason(reason)]
    return lines


def ci_base(env):
    """The base commit that CI gives, as ``.gitlab/ci_scope.py`` reads it, or None."""
    name = ('CI_MERGE_REQUEST_DIFF_BASE_SHA' if env.get('CI_PIPELINE_SOURCE') == 'merge_request_event'
            else 'CI_COMMIT_BEFORE_SHA')
    base = env.get(name, '')
    return base if re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', base) and set(base) != {'0'} else None


def at_base(root, base, *argv):
    """The output of a git command on ``root``; the CI container trusts this one checkout only (ci_scope.py)."""
    command = ['git', '-c', f'safe.directory={root.resolve()}', '-C', str(root), *argv]
    return subprocess.run(command, capture_output=True, check=True).stdout.decode()


# Per-source data folders. The allow data of the vocabulary check and the entries of the content file hold
# one JSON file for each source path or glob, so that parallel changes conflict only on the same source.
ESCAPED = '%*?[]:\\'


def source_file(path):
    """The name of the data file of the source path or glob ``path`` in a per-source folder: the path, with each
    glob character, colon, backslash and percent sign as ``%XX``, and ``.json``."""
    return ''.join(f'%{ord(character):02X}' if character in ESCAPED else character for character in path) + '.json'


def source_text(data):
    """The text of one per-source file: one line for each list item and for each key of a table, keys sorted, so
    that a change is a short diff."""
    def value(item):
        if isinstance(item, list):
            rows = ',\n'.join('  ' + json.dumps(entry, ensure_ascii=False) for entry in item)
            return f'[\n{rows}\n ]' if rows else '[]'
        rows = ',\n'.join(f'  {json.dumps(key, ensure_ascii=False)}: {json.dumps(entry, ensure_ascii=False)}'
                           for key, entry in sorted(item.items()))
        return f'{{\n{rows}\n }}' if rows else '{}'
    return '{\n' + ',\n'.join(f' {json.dumps(key)}: {value(item)}' for key, item in data.items()) + '\n}\n'


def folder_parts(folder):
    """{name relative to ``folder``: data} of each JSON file under ``folder``; {} when it is not a folder."""
    if not folder.is_dir():
        return {}
    return {item.relative_to(folder).as_posix(): json.loads(item.read_text())
            for item in sorted(folder.rglob('*.json'))}


def base_parts(root, base, folder):
    """{name relative to ``folder``: data} of each JSON file under the repository folder ``folder`` of ``base``, or
    None when the base has no such folder. One ``git cat-file --batch`` reads all the files."""
    try:
        listing = at_base(root, base, 'ls-tree', '-r', '-z', '--name-only', f'{base}:{folder}')
    except subprocess.CalledProcessError:
        return None
    names = [name for name in listing.split('\0') if name.endswith('.json')]
    if not names:
        return None
    command = ['git', '-c', f'safe.directory={root.resolve()}', '-C', str(root), 'cat-file', '--batch']
    output = subprocess.run(command, input=''.join(f'{base}:{folder}/{name}\n' for name in names).encode(),
                            capture_output=True, check=True).stdout
    parts, offset = {}, 0
    for name in names:
        end = output.index(b'\n', offset)
        header = output[offset:end].split()
        if len(header) != 3 or header[1] != b'blob':
            raise ValueError(f'{folder}/{name} of {base} is not a file')
        size = int(header[2])
        parts[name] = json.loads(output[end + 1:end + 1 + size].decode())
        offset = end + 2 + size
    return parts


def write_parts(folder, parts):
    """Write {name relative to ``folder``: data} as per-source files, and remove each other JSON file and each empty
    folder under ``folder``."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in parts.items():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        text = source_text(data)
        if not target.is_file() or target.read_text() != text:
            target.write_text(text)
    for item in sorted(folder.rglob('*.json'), reverse=True):
        if item.relative_to(folder).as_posix() not in parts:
            item.unlink()
    for item in sorted((path for path in folder.rglob('*') if path.is_dir()), reverse=True):
        if not any(item.iterdir()):
            item.rmdir()


def merge_content(content, parts):
    """``(content, misplaced)``: the content file with the entries of its per-source files (``CONTENT_FOLDER``), and a
    line for each part entry that is in the file of another source or that is not a per-source key, and for each
    entry that the content file holds itself."""
    merged = {key: (dict(value) if key == 'entry_points' else
                    {check: dict(entries) for check, entries in value.items()} if key == 'structure' else
                    list(value) if key == 'allow' else value) for key, value in content.items()}
    held = [*content.get('entry_points', {}),
            *(path for entries in content.get('structure', {}).values() for path in entries),
            *(entry['file'] for entry in content.get('allow', ()))]
    misplaced = [f'{CONTENT}: the entry for {path} belongs in {CONTENT_FOLDER}/{source_file(path)}' for path in held]
    for name, data in sorted(parts.items()):
        for key, value in data.items():
            if key == 'entry_points':
                merged.setdefault(key, {}).update(value)
                paths = list(value)
            elif key == 'structure':
                for check, entries in value.items():
                    merged.setdefault(key, {}).setdefault(check, {}).update(entries)
                paths = [path for entries in value.values() for path in entries]
            elif key == 'allow':
                merged.setdefault(key, []).extend(value)
                paths = [entry['file'] for entry in value]
            else:
                misplaced.append(f'{CONTENT_FOLDER}/{name}: the key {key} belongs in {CONTENT}')
                continue
            misplaced += [f'{CONTENT_FOLDER}/{name}: the {key} entry for {path} belongs in '
                          f'{CONTENT_FOLDER}/{source_file(path)}' for path in paths if source_file(path) != name]
    return merged, misplaced


def load_content(root):
    """``(content, misplaced)``: the content file of ``root`` with the entries of its per-source folder."""
    return merge_content(json.loads((root / CONTENT).read_text()), folder_parts(root / CONTENT_FOLDER))


def content_at_base(root, base):
    """The content of ``base``: its content file with the per-source folder, or the single file of an older base.
    It raises CalledProcessError or ValueError when the base has no content file."""
    content = json.loads(at_base(root, base, 'show', f'{base}:{CONTENT}'))
    return merge_content(content, base_parts(root, base, CONTENT_FOLDER) or {})[0]


def save_content(root, content):
    """Write ``content``: the per-source entries to one file for each source under ``CONTENT_FOLDER``, and the
    other keys, with an empty value for each per-source key that it has, to the content file."""
    parts = {}
    for path, reason in content.get('entry_points', {}).items():
        parts.setdefault(source_file(path), {}).setdefault('entry_points', {})[path] = reason
    for check, entries in content.get('structure', {}).items():
        for path, hits in entries.items():
            parts.setdefault(source_file(path), {}).setdefault('structure', {}).setdefault(check, {})[path] = hits
    for entry in content.get('allow', ()):
        parts.setdefault(source_file(entry['file']), {}).setdefault('allow', []).append(entry)
    for data in parts.values():
        if 'allow' in data:
            data['allow'].sort(key=lambda entry: (entry['check'], json.dumps(entry, sort_keys=True)))
        data.update({key: data.pop(key) for key in PER_SOURCE if key in data})
    head = {key: ({check: {} for check in value} if key == 'structure' else type(value)())
            if key in PER_SOURCE else value for key, value in content.items()}
    text = json.dumps(head, indent=2) + '\n'
    if not (root / CONTENT).is_file() or (root / CONTENT).read_text() != text:
        (root / CONTENT).write_text(text)
    write_parts(root / CONTENT_FOLDER, parts)


def base_families(root, base, listed):
    """The families data of ``base``: its families file ``listed``, or the content file of a base from before
    the registry change of 2026-11-26"""
    try:
        return json.loads(at_base(root, base, 'show', f'{base}:{listed}'))
    except (subprocess.CalledProcessError, ValueError) as exc:
        old = json.loads(at_base(root, base, 'show', f'{base}:{CONTENT}'))
        if 'families' not in old:
            raise ValueError(f'{CONTENT} of {base} holds no families') from exc
        return old


def ratchet(root, baseline, base, commercial, listed=FAMILIES):
    """``(lines, refused)``: a line for each baseline entry that the baseline of ``base`` does not have and for each
    shipped commercial file that a stale line of the base covers, and whether one of them is refused. The lines
    say why the ratchet is skipped when it cannot read the base."""
    if base is None:
        return ['open-content ratchet: skipped; no base commit (give --base COMMIT, or run in CI)'], False
    exported = (root / EXPORT).is_file()
    try:
        old = base_families(root, base, listed)
        manifest = json.loads(at_base(root, base, 'show', f'{base}:{EXPORT}')) if exported else None
        files = at_base(root, base, 'ls-tree', '-r', '-z', '--name-only', base).split('\0')
    except (subprocess.CalledProcessError, ValueError):
        needed = f'{listed} and {EXPORT}' if exported else listed
        return [f'open-content ratchet: skipped; this clone cannot read {needed} of the base commit {base}'], False
    if exported:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from dezk_export import selected
        before = {path for path in files if path and selected(path, manifest) is not None}
    else:
        before = {path for path in files if path}
    added = sorted(set(baseline) - set(old['baseline']))
    lines, refused = [f'open-content ratchet: the baseline adds {len(added)} lines to the base {base[:12]}'], False
    for path in added:
        if path not in before:
            refused = True
            lines.append(f'{listed}: baseline adds {path}, refused: the export of the base {base[:12]} did not ship '
                         f'it, so it is a new commercial file; leave it out of the export or move it to '
                         f'the extension package')
        elif (was := family(path, old)) is not None:
            refused = True
            lines.append(f'{listed}: baseline adds {path}, refused: the base {base[:12]} already classified it in '
                         f'the family {was}, so the baseline cannot grow for it; leave it out of the export or move '
                         f'it to the extension package')
        else:
            lines.append(f'{listed}: baseline adds {path}, allowed: the base {base[:12]} shipped it as an open '
                         f'file, and this change reclassifies it')
    for path in sorted(set(baseline) & set(old['baseline']) & set(commercial) - before):
        refused = True
        lines.append(f'{listed}: {path} is back in the export, refused: the export of the base {base[:12]} did not '
                     f'ship it, so its stale baseline line is no permit and it is a new commercial file; leave it '
                     f'out of the export or move it to the extension package')
    return lines, refused


def main(argv=None, env=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    update = '--update-baseline' in arguments
    base = ci_base(os.environ if env is None else env)
    if '--base' in arguments:
        index = arguments.index('--base')
        base = arguments[index + 1]
        del arguments[index:index + 2]
    positional = [argument for argument in arguments if argument not in ('--update-baseline', '--strict')]
    root = Path(positional[0] if positional else Path(__file__).resolve().parents[1])
    content, misplaced = load_content(root)
    strict = bool(content.get('strict')) or '--strict' in arguments
    files = shipped(root)
    failures = shipped_data(content, files) + misplaced
    # The registry change of 2026-11-26: the families do not ship. The dezk tree has no families file and no export manifest.
    source = data_file(root, FAMILIES)
    listed = source.relative_to(root).as_posix() if source else FAMILIES
    families_data = json.loads(source.read_text()) if source else None
    lines, refused, new, stale, unused, commercial = [], False, [], [], [], {}
    if families_data is None and (root / EXPORT).is_file():
        failures.append(f'check_open_content: this tree has the export manifest {EXPORT} but no families file '
                        f'{FAMILIES}; restore it')
    elif families_data is None:
        lines.append('open-content families: skipped; this tree has no families file (the dezk tree). The private '
                     'repository runs the family check on each export.')
    else:
        commercial, unused = classify(root, families_data)
        baseline = set(families_data['baseline'])
        new = sorted(set(commercial) - baseline)
        stale = sorted(baseline - set(commercial))
        if strict and baseline:
            failures.append(f'{listed}: the strict check has no family baseline; remove its {len(baseline)} lines')
        if update and stale:
            families_data['baseline'] = sorted(baseline & set(commercial))
            source.write_text(json.dumps(families_data, indent=2) + '\n')
            stale = []
        lines, refused = ratchet(root, families_data['baseline'], base, commercial, listed)
    families = {}
    for name in commercial.values():
        families[name] = families.get(name, 0) + 1
    print(json.dumps({'commercial': len(commercial), 'families': dict(sorted(families.items()))}))
    for line in failures:
        print(line)
    for name in new:
        print(f'{name}: a new file of the commercial family {commercial[name]} in the dezk export; '
              f'leave it out of the export or move it to the extension package')
    for name in stale:
        print(f'{listed}: note: {name} is no longer a commercial file of the export; a cleanup change can remove '
              f'it from the baseline (--update-baseline)')
    for entry in unused:
        print(f'{listed}: keep_open {entry} names no shipped file of a commercial family; remove it')
    # Share one parse and AST analysis across unreferenced() and structure().
    need_unreferenced = 'entry_points' in content
    need_structure = 'structure' in content or strict
    py_cache = (_build_py_cache(root, files, content, include_tests=need_structure)
                if (need_unreferenced or need_structure) else None)
    # A shipped module that nothing names. A content file with no entry_points list (an older base) has no
    # unreferenced module check.
    orphans, idle = ([], []) if not need_unreferenced else unreferenced(
        root, files, content['entry_points'], _cache=py_cache)
    for name in orphans:
        print(f'{name}: an unreferenced module: no shipped module names it and entry_points does not list it; leave '
              f'it out of the export, move it to the extension package, or list it with its reason')
    for entry in idle:
        print(f'{CONTENT_FOLDER}/{source_file(entry)}: entry_points {entry} names no unreferenced shipped module; '
              f'remove it')
    # The registry change of 2026-11-26: a content file without the structure baseline (an older base) has no structural check.
    # S4.8: a strict content file has no baseline, so its structure entry may be absent.
    structural = False
    if need_structure:
        symbols = {}
        found = structure(root, files, content, symbols, _cache=py_cache)
        print(json.dumps({'structure': {check: sum(entries.values()) for check, entries in found.items()}}))
        more, structural, kept = structure_lines(root, found, content.get('structure', {}), base, update, strict,
                                                 content.get('allow', ()), symbols)
        lines = more + lines
        if update and not strict and kept != content['structure']:
            content['structure'] = kept
            save_content(root, content)
    for line in lines:
        print(line)
    return 1 if failures or new or unused or refused or orphans or idle or structural else 0


if __name__ == '__main__':
    raise SystemExit(main())
