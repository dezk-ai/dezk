#!/usr/bin/env python3
"""Static AST, packaging, and shell invariant checks.

Enforces mechanically checkable repository rules:
1. membership-scalar-role: forbid scalar membership.role comparisons and Membership ORM
   role= filters (use has_role / has_any_role or tenancy.roles.role_query).
2. fake-in-product-package: forbid fake, fixture, or test-support modules inside product
   packages (put them in testing/).
3. tcp-missing-nodelay: require socket.TCP_NODELAY in non-test Python files that open or
   serve raw TCP sockets.
4. self-matching-pgrep: forbid unbracketed pgrep -f / pkill -f patterns in shell scripts
   that can match their own shell command.

These checks are static build, packaging, and workflow guards, not security boundaries.
"""
import argparse
import ast
import os
from pathlib import Path
import re
import shlex
import sys

_ROOT = Path(__file__).resolve().parents[1]

SKIP_DIRS = frozenset({
    '.artifacts', '.demo-venvs', '.dezk-export', '.git', '.uv-tools', '.venv',
    '__pycache__', 'frontend', 'node_modules',
})

PRODUCT_PACKAGE_ROOTS = (
    'control_plane',
    'publication',
    'schema_authority',
    'tenancy',
    'workspaces',
)

SHELL_SCAN_ROOTS = ('scripts',)

_FAKE_NAME_MARKERS = ('fake_', '_fake', 'test_support', '_fixture', 'fixture_', 'test_fixtures')
_ORM_QUERY_METHODS = frozenset({'filter', 'exclude', 'get', 'values', 'values_list'})
_PGREP_F = re.compile(r'(?<![\w-])(?:pgrep|pkill)\s+([^\n#;`|&]+)')
_VALUE_FLAGS = frozenset({'-d', '-F', '-g', '-G', '-O', '-P', '-s', '-t', '-u', '-U', '--delimiter', '--euid',
                            '--group', '--parent', '--pgroup', '--pidfile', '--runstate', '--session', '--signal',
                            '--terminal', '--uid'})


def _normalize_roots(roots, base_root):
    if isinstance(roots, (str, Path)):
        root_list = [Path(roots)]
    else:
        root_list = [Path(item) for item in roots]
    if base_root is not None:
        resolved_base = Path(base_root).resolve()
    elif len(root_list) == 1:
        single = root_list[0].resolve()
        resolved_base = single.parent if single.is_file() else single
    else:
        resolved_base = _ROOT
    return root_list, resolved_base


def _relative_posix(path, base_root):
    try:
        return path.resolve().relative_to(base_root).as_posix()
    except ValueError:
        return path.as_posix()


def python_files(roots, *, base_root=None, skip_dirs=SKIP_DIRS):
    """Return sorted ``(path, rel)`` pairs for Python files under ``roots``."""
    root_list, resolved_base = _normalize_roots(roots, base_root)
    seen = set()
    entries = []
    for entry in root_list:
        if entry.is_file():
            if entry.suffix == '.py':
                rel = _relative_posix(entry, resolved_base)
                if rel not in seen:
                    seen.add(rel)
                    entries.append((entry, rel))
            continue
        if not entry.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(entry):
            dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs and d != 'migrations')
            for filename in sorted(filenames):
                if not filename.endswith('.py'):
                    continue
                path = Path(dirpath) / filename
                rel = _relative_posix(path, resolved_base)
                if rel not in seen:
                    seen.add(rel)
                    entries.append((path, rel))
    return sorted(entries, key=lambda item: item[1])


def _iter_file_entries(files):
    for item in files:
        if isinstance(item, tuple):
            path, rel = item
            yield Path(path), str(rel)
        else:
            path = Path(item)
            yield path, path.as_posix()


def _read_python_text(path):
    try:
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return None


def _read_python_ast(path, rel, source=None):
    if source is None:
        source = _read_python_text(path)
        if source is None:
            return None, None
    try:
        tree = ast.parse(source, filename=rel)
    except (SyntaxError, ValueError):
        return None, None
    return source, tree


def _walk_nodes(tree):
    """Iterative pre-order DFS yielding AST nodes in source order with lower overhead than ast.walk."""
    stack = [tree]
    append = stack.append
    pop = stack.pop
    AST = ast.AST
    while stack:
        node = pop()
        yield node
        for field in reversed(node._fields):
            value = getattr(node, field, None)
            if isinstance(value, AST):
                append(value)
            elif type(value) is list:
                for item in reversed(value):
                    if isinstance(item, AST):
                        append(item)


def check_membership_scalar_role(files):
    """Flag scalar membership.role comparisons and Membership ORM role= filters."""
    hits = []
    Compare = ast.Compare
    Attribute = ast.Attribute
    Call = ast.Call
    Constant = ast.Constant
    for path, rel in _iter_file_entries(files):
        raw = _read_python_text(path)
        if raw is None or (raw.isascii() and ('role' not in raw or 'membership' not in raw.lower())):
            continue
        _source, tree = _read_python_ast(path, rel, raw)
        if tree is None:
            continue
        for node in _walk_nodes(tree):
            nt = type(node)
            if nt is Compare:
                for part in (node.left, *node.comparators):
                    if type(part) is Attribute and part.attr == 'role':
                        target = ast.unparse(part.value).lower()
                        if 'membership' in target:
                            hits.append((
                                'membership-scalar-role',
                                f'{rel}:{node.lineno}',
                                f'forbidden scalar role comparison `{ast.unparse(node)}`; '
                                'use has_role / has_any_role or tenancy.roles.role_query',
                            ))
                            break
            elif (nt is Call and type(node.func) is Attribute
                  and node.func.attr in _ORM_QUERY_METHODS):
                chain = ast.unparse(node.func.value)
                if 'Membership.objects' in chain or '.memberships' in chain or chain == 'memberships':
                    for kw in node.keywords:
                        if kw.arg and (kw.arg == 'role' or kw.arg.startswith('role__')):
                            hits.append((
                                'membership-scalar-role',
                                f'{rel}:{node.lineno}',
                                f'forbidden Membership ORM filter `{kw.arg}=`; '
                                'use tenancy.roles.role_query with explicit company and status scope',
                            ))
                    if node.func.attr in ('values', 'values_list'):
                        for arg in node.args:
                            if type(arg) is Constant and isinstance(arg.value, str) and (
                                    arg.value == 'role' or arg.value.startswith('role__')):
                                hits.append((
                                    'membership-scalar-role',
                                    f'{rel}:{node.lineno}',
                                    f'forbidden Membership ORM field `{arg.value}`; '
                                    'use tenancy.roles.role_query with explicit company and status scope',
                                ))
    return hits


def check_fake_in_product_package(roots, *, base_root=None, skip_dirs=SKIP_DIRS):
    """Flag fake, fixture, or test-support modules placed inside product packages."""
    root_list, resolved_base = _normalize_roots(roots, base_root)
    hits = []
    for pkg_dir in root_list:
        if not pkg_dir.is_dir():
            continue
        for path in sorted(pkg_dir.rglob('*.py')):
            rel = _relative_posix(path, resolved_base)
            rel_parts = Path(rel).parts
            if any(part in skip_dirs or part == 'migrations' for part in rel_parts):
                continue
            if path.name.startswith('test_'):
                continue
            stem = path.stem.lower()
            if any(marker in stem for marker in _FAKE_NAME_MARKERS):
                hits.append((
                    'fake-in-product-package',
                    rel,
                    'put fakes, fixtures, and test-support modules in testing/, not in product packages',
                ))
    return hits


def _file_uses_raw_tcp(tree):
    """Return True when AST opens or serves a raw TCP socket (AF_INET/AF_INET6 SOCK_STREAM or TCPServer)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else '')
            if name in ('create_connection', 'create_server'):
                return True
            if name == 'socket':
                expr = ast.unparse(node)
                if 'SOCK_STREAM' in expr and ('AF_INET' in expr or 'AF_INET6' in expr):
                    return True
        elif isinstance(node, ast.ClassDef):
            for base in node.bases:
                if 'TCPServer' in ast.unparse(base):
                    return True
    return False


_RAW_TCP_SOURCE_TOKENS = ('create_connection', 'create_server', 'SOCK_STREAM', 'TCPServer')


def check_tcp_missing_nodelay(files):
    """Flag non-test Python files using raw TCP sockets without setting TCP_NODELAY."""
    hits = []
    for path, rel in _iter_file_entries(files):
        rel_path = Path(rel)
        if rel_path.name.startswith('test_') or 'testing' in rel_path.parts:
            continue
        raw = _read_python_text(path)
        if raw is None or 'TCP_NODELAY' in raw:
            continue
        # Matches the exact symbol names checked in _file_uses_raw_tcp(); skip pre-filter for non-ASCII (NFKC).
        if raw.isascii() and not any(tok in raw for tok in _RAW_TCP_SOURCE_TOKENS):
            continue
        source, tree = _read_python_ast(path, rel, raw)
        if tree is None or 'TCP_NODELAY' in source:
            continue
        if _file_uses_raw_tcp(tree):
            hits.append((
                'tcp-missing-nodelay',
                rel,
                'raw TCP channel file does not set socket.TCP_NODELAY',
            ))
    return hits


def _has_pgrep_f_flag(tokens):
    for tok in tokens:
        if tok == '--':
            return False
        if tok == '--full':
            return True
        if tok.startswith('-') and not tok.startswith('--') and 'f' in tok[1:]:
            return True
    return False


def _pattern_arg_after_flags(tokens):
    skip_next = False
    after_double_dash = False
    for tok in tokens:
        if skip_next:
            skip_next = False
            continue
        if after_double_dash:
            return tok
        if tok == '--':
            after_double_dash = True
            continue
        if tok.startswith('-'):
            if tok in _VALUE_FLAGS:
                skip_next = True
            continue
        return tok
    return ''


def _shell_tokens(raw_args):
    try:
        return shlex.split(raw_args)
    except ValueError:
        return raw_args.split()


def check_self_matching_pgrep(roots, *, base_root=None, skip_dirs=SKIP_DIRS):
    """Flag shell scripts invoking pgrep -f / pkill -f without a bracketed pattern class."""
    root_list, resolved_base = _normalize_roots(roots, base_root)
    hits = []
    for base in root_list:
        if base.is_file():
            candidates = [base]
        elif base.is_dir():
            candidates = sorted(base.rglob('*'))
        else:
            continue
        for path in candidates:
            if not path.is_file() or path.suffix not in ('.sh', ''):
                continue
            rel = _relative_posix(path, resolved_base)
            rel_parts = Path(rel).parts
            if any(part in skip_dirs for part in rel_parts):
                continue
            try:
                text = path.read_text(encoding='utf-8')
            except (OSError, UnicodeDecodeError):
                continue
            if path.suffix == '' and not text.startswith('#!'):
                continue
            for lineno, raw in enumerate(text.splitlines(), 1):
                if raw.lstrip().startswith('#'):
                    continue
                for match in _PGREP_F.finditer(raw):
                    tokens = _shell_tokens(match.group(1))
                    if not _has_pgrep_f_flag(tokens):
                        continue
                    pattern = _pattern_arg_after_flags(tokens)
                    if '[' in pattern and ']' in pattern:
                        continue
                    hits.append((
                        'self-matching-pgrep',
                        f'{rel}:{lineno}',
                        'pgrep -f / pkill -f without a bracket class (e.g. [m]anage.py) can match its own shell',
                    ))
    return hits


def run_checks(
    root=_ROOT,
    *,
    python_roots=None,
    product_roots=PRODUCT_PACKAGE_ROOTS,
    shell_roots=SHELL_SCAN_ROOTS,
    skip_dirs=SKIP_DIRS,
):
    """Run all static invariant checks under ``root`` and return sorted violations."""
    resolved_root = Path(root).resolve()
    py_scan_roots = resolved_root if python_roots is None else [resolved_root / item for item in python_roots]
    py_files = python_files(py_scan_roots, base_root=resolved_root, skip_dirs=skip_dirs)

    violations = []
    violations.extend(check_membership_scalar_role(py_files))
    violations.extend(check_tcp_missing_nodelay(py_files))
    violations.extend(check_fake_in_product_package(
        [resolved_root / pkg for pkg in product_roots],
        base_root=resolved_root,
        skip_dirs=skip_dirs,
    ))
    violations.extend(check_self_matching_pgrep(
        [resolved_root / folder for folder in shell_roots],
        base_root=resolved_root,
        skip_dirs=skip_dirs,
    ))
    return sorted(violations)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Check static AST, packaging, and shell invariants.')
    parser.add_argument('--root', type=Path, default=_ROOT)
    args = parser.parse_args(argv)

    violations = run_checks(args.root)
    if violations:
        for rule, key, msg in violations:
            print(f'INVARIANT VIOLATION [{rule}] {key}: {msg}', file=sys.stderr)
        print(f'check_invariants: {len(violations)} violation(s).', file=sys.stderr)
        return 1

    print('check_invariants: OK (0 violations)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
