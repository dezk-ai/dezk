#!/usr/bin/env python3
"""docs/editions.md decision 6: fail when shipped code names code that the dezk export leaves out.

    python3 scripts/check_open_imports.py [ROOT]

Every Python file under ROOT (default: the repository) outside the extension package (``PACKAGE``) is an open module of the
``dezk`` repository. An ``import`` or ``from ... import`` of the extension package, at module level or inside a
function, fails the check, and so does a string that is a dotted name in the package (a Django setting, an
``importlib`` argument, a patch target).
The check also refuses a shipped file that names a first-party module, package or script that the export
leaves out, at module level, in a function, as a relative import or as such a dotted string.
It resolves the name to a module file, a package ``__init__`` or a namespace folder of the repository.
``scripts/check_open_imports_baseline.txt`` lists the known findings that has not removed yet.
A new finding fails; a stale line is a note.
The commercial edition adds its plugins through entry points (decision 2), so open code never names the package.
Exit 0 with no finding; exit 1 and one ``path:line: text`` line per finding otherwise. A static check: it does
not see a name built at run time, and it is a review aid, not a security boundary.
"""
import ast
import json
import os
import re
import sys
from pathlib import Path

PACKAGE = 'dezk_enterprise'
# .gitlab holds this repository's own CI, which the dezk export leaves out (scripts/dezk_export.json).
SKIP = {'.git', '.gitlab', '.venv', 'node_modules', PACKAGE, '__pycache__'}
# The split tools name the package by design.
TOOLS = {'scripts/check_open_imports.py', 'scripts/check_open_content.py', 'scripts/dezk_export.py',
         '.gitlab/test_open_imports.py'}


MANIFEST = 'scripts/dezk_export.json'


def exported(root):
    """The export selection of ``root`` (scripts/dezk_export.json): open code is what the dezk export ships.
    Without a manifest every file is open."""
    path = root / MANIFEST
    if not path.is_file():
        return lambda relative: True
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from dezk_export import selector
    select = selector(json.loads(path.read_text()))
    return lambda relative: select(relative) is not None


def python_files(root):
    """The relative paths of the Python files of ``root``, outside the SKIP folders."""
    found = []
    for folder, folders, names in os.walk(root):
        folders[:] = sorted(name for name in folders if name not in SKIP)
        base = Path(folder).relative_to(root)
        found += [(base / name).as_posix() for name in sorted(names) if name.endswith('.py')]
    return found


def module_table(files, shipped):
    """``{dotted name: shipped}`` for each module, package ``__init__`` and namespace folder, and the first-party
    top-level names: the packages and the modules at the repository root, and scripts/. A folder without
    ``__init__`` ships when the export ships one of its files."""
    table, roots, namespaces = {}, set(), {}
    for relative in files:
        parts = relative[:-3].split('/')
        if parts[-1] == '__init__':
            parts = parts[:-1]
        if len(parts) == 1:
            roots.add(parts[0])
        table['.'.join(parts)] = is_shipped = shipped(relative)
        folders = relative.split('/')[:-1]
        for depth in range(1, len(folders) + 1):
            folder = '.'.join(folders[:depth])
            namespaces[folder] = namespaces.get(folder, False) or is_shipped
    # scripts/ is first-party also as a namespace folder: its tools import each other by ``scripts.NAME``.
    return {**namespaces, **table}, roots | ({'scripts'} & namespaces.keys())


def resolve(name, table, roots, here):
    """``(dotted name, shipped)`` of the longest module prefix of the dotted ``name``, or None for a name outside
    the repository. A first-party name resolves from the repository root; with ``here`` (the package parts of the
    importing file), another name resolves beside the importing file and then in scripts/, as a script on its own
    path imports. The rest of a name may name a class or a function in the module."""
    parts = name.split('.')
    if parts[0] in roots:
        candidates = [(parts, 1)]
    elif here is None:
        return None
    else:
        candidates = [(prefix + parts, len(prefix) + 1) for prefix in (here, ['scripts']) if prefix]
    for candidate, shortest in candidates:
        for end in range(len(candidate), shortest - 1, -1):
            module = '.'.join(candidate[:end])
            if module in table:
                return module, table[module]
    return None


DOTTED = re.compile(r'[A-Za-z_]\w*(?:\.\w+)+(?::\w+)?')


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


def imports(data, relative):
    """``(line, level, module, names)`` of each import of a Python file, and ``(line, None, text, ())`` of each
    string that is a dotted name: Django settings, importlib, patch targets. Prose is not."""
    try:
        tree = ast.parse(data, relative)
    except (SyntaxError, ValueError) as error:
        # A file that this interpreter cannot parse fails the check; a text reading of it missed its strings.
        raise SystemExit(f'check_open_imports: cannot parse {relative} with Python {sys.version.split()[0]}: '
                         f'{error}; a file that the check cannot read fails it (run the check with Python 3.14)') from None
    Import = ast.Import
    ImportFrom = ast.ImportFrom
    Constant = ast.Constant
    fullmatch = DOTTED.fullmatch
    for node in _walk_nodes(tree):
        node_type = type(node)
        if node_type is Import:
            for alias in node.names:
                yield node.lineno, 0, alias.name, ()
        elif node_type is ImportFrom:
            yield node.lineno, node.level, node.module or '', tuple(alias.name for alias in node.names)
        elif node_type is Constant and type(node.value) is str:
            text = node.value.strip()
            if fullmatch(text) or text == PACKAGE:
                yield node.lineno, None, text.split(':')[0], ()


def _scan_file(args):
    root_str, relative, table, roots, open_only = args
    data = (Path(root_str) / relative).read_bytes()
    # In open-only mode (no MANIFEST means every file is shipped), only PACKAGE can be a finding.
    # Also scan files inside PACKAGE/ or containing backslash escapes (e.g. 'dezk\x5fenterprise').
    if (open_only and PACKAGE.encode() not in data and b'\\' not in data
            and not relative.startswith(PACKAGE + '/')):
        try:
            ast.parse(data, relative)
        except (SyntaxError, ValueError) as error:
            raise SystemExit(
                f'check_open_imports: cannot parse {relative} with Python {sys.version.split()[0]}: '
                f'{error}; a file that the check cannot read fails it (run the check with Python 3.14)'
            ) from None
        return []
    package = relative[:-3].split('/')[:-1]
    file_found = []
    for line, level, module, aliases in imports(data, relative):
        if level:
            base = package[:len(package) - level + 1] if level > 1 else package
            module = '.'.join(base + ([module] if module else []))
        # ``from a import b`` names the submodule a.b when there is one, else the module a.
        names = (module,) if module.split('.')[0] == PACKAGE or not aliases else tuple(
            f'{module}.{alias}'.lstrip('.') for alias in aliases)
        for name in names:
            if name == PACKAGE or name.startswith(PACKAGE + '.'):
                file_found.append((Path(relative), line, name))
                continue
            if open_only:
                continue
            # A string names a module only from the repository root: scripts/ by its full name.
            resolved = resolve(name, table, roots, None if level is None else package)
            if resolved and not resolved[1]:
                file_found.append((Path(relative), line, resolved[0]))
    return file_found


def _scan_batch(batch):
    results = []
    for item in batch:
        results.extend(_scan_file(item))
    return results


def findings(root):
    """``(path, line, text)`` of each name in a file that the export ships of the commercial package, or of a
    first-party module, package or script that the export leaves out: an import at any level, a relative import,
    or a dotted string (an ``importlib`` argument, a patch target, a Django setting)."""
    shipped = exported(root)
    files = python_files(root)
    open_only = not (root / MANIFEST).is_file()
    table, roots = ({}, set()) if open_only else module_table(files, shipped)
    root_str = str(root)
    tasks = [
        (root_str, relative, table, roots, open_only)
        for relative in files
        if relative not in TOOLS and (open_only or shipped(relative))
    ]
    found = []
    if len(tasks) >= 100 and hasattr(os, 'fork'):
        import multiprocessing
        from concurrent.futures import ProcessPoolExecutor
        from concurrent.futures.process import BrokenProcessPool
        workers = min(os.cpu_count() or 1, 8)
        if workers > 1:
            size = (len(tasks) + workers - 1) // workers
            batches = [tasks[i:i + size] for i in range(0, len(tasks), size)]
            try:
                ctx = multiprocessing.get_context('fork')
                with ProcessPoolExecutor(max_workers=len(batches), mp_context=ctx) as pool:
                    for batch_found in pool.map(_scan_batch, batches):
                        found.extend(batch_found)
                return list(dict.fromkeys(found)) + missing_static(root, shipped)
            except (OSError, PermissionError, BrokenProcessPool):
                found.clear()
    for task in tasks:
        found.extend(_scan_file(task))
    return list(dict.fromkeys(found)) + missing_static(root, shipped)


STATIC_TAG = re.compile(r"{%\s*static\s+(['\"])([^'\"]+)\1")


def missing_static(root, shipped):
    """``(path, line, 'static NAME')`` of each static reference in a shipped template whose file the export leaves
    out. Template publication binds every reference, whatever its condition, so a fresh install would stop."""
    assets = {path.relative_to(root).as_posix().split('/static/', 1)[1]
              for path in root.glob('*/static/**/*') if path.is_file() and shipped(path.relative_to(root).as_posix())}
    found = []
    for path in sorted(root.glob('*/templates/**/*.html')):
        relative = path.relative_to(root)
        if SKIP & set(relative.parts) or not shipped(relative.as_posix()):
            continue
        for number, line in enumerate(path.read_text(errors='replace').splitlines(), 1):
            for match in STATIC_TAG.finditer(line):
                if match.group(2) not in assets:
                    found.append((relative, number, f'static {match.group(2)}'))
    return found


BASELINE = 'scripts/check_open_imports_baseline.txt'


def baseline(root):
    """The known findings that has not removed yet: ``path<TAB>name`` lines. It may not grow."""
    path = root / BASELINE
    if not path.is_file():
        return set()
    return {tuple(line.split('\t', 1)) for line in path.read_text().splitlines()
            if line.strip() and not line.startswith('#')}


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    root = Path(arguments[0] if arguments else Path(__file__).resolve().parents[1])
    found = findings(root)
    known = baseline(root)
    seen = {(str(path), name) for path, _, name in found}
    new = [(path, line, name) for path, line, name in found if (str(path), name) not in known]
    stale = sorted(known - seen)
    for path, line, name in new:
        if name.startswith('static '):
            print(f'{path}:{line}: names the static file {name[7:]}, which the dezk export leaves out')
        elif name == PACKAGE or name.startswith(PACKAGE + '.'):
            print(f'{path}:{line}: imports {name}, the commercial package')
        else:
            print(f'{path}:{line}: imports {name}, which the dezk export leaves out')
    # A stale line is a note, as in check_open_content.py: parallel split changes do not edit one file.
    for path, name in stale:
        print(f'{BASELINE}: note: {path} no longer names {name}; a cleanup change can remove the line')
    if new:
        print(f'{len(new)} new finding(s): shipped code names code that the dezk export leaves out. Use an '
              'extension point or a plugin entry point, or ship the module.')
    return 1 if new else 0

if __name__ == '__main__':
    raise SystemExit(main())
