#!/usr/bin/env python3
"""Check a Hermes source tree for every private internal the guest adapter uses.

The seams are listed in ``guest/hermes/seams.py``. This reads the source with
``ast`` only, so it needs no Hermes dependencies and imports nothing from the
tree. ``scripts/hermes_runtime.py prepare`` runs it before staging a pin.
The seams are those of the tree's edition (docs/editions.md amendment of 2026-11-25): a
tree with an extension adds the seams of its Hermes patch
(``scripts/package_hermes_guest.py``).

    .venv/bin/python scripts/check_hermes_seams.py --source /path/to/hermes-agent

This is a compatibility check, not a security control.
"""
import argparse
import ast
from pathlib import Path
import sys
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.package_hermes_guest import hermes_files  # noqa: E402

SEAMS = 'guest/hermes/seams.py'


def edition_seams(repository=ROOT):
    """The seams module of the tree's edition. Runs only ``seams.py`` and, when present, ``hermes_overlay.py``."""
    files = hermes_files(repository)
    overlay_key = 'guest/hermes/hermes_overlay.py'
    module = ModuleType('guest_hermes_edition_seams')
    previous = sys.modules.get('hermes_overlay')
    installed_overlay = overlay_key in files
    try:
        if installed_overlay:
            overlay = ModuleType('hermes_overlay')
            exec(compile(files[overlay_key], str(Path(repository) / overlay_key), 'exec'), overlay.__dict__)  # noqa: S102
            sys.modules['hermes_overlay'] = overlay
        exec(compile(files[SEAMS], str(Path(repository) / SEAMS), 'exec'), module.__dict__)  # noqa: S102  # loads repository seams.py data module
    finally:
        if installed_overlay:
            if previous is None:
                sys.modules.pop('hermes_overlay', None)
            else:
                sys.modules['hermes_overlay'] = previous
    return module


seams = edition_seams()


class Source:
    def __init__(self, root):
        self.root = Path(root)
        self.trees = {}

    def path(self, module):
        base = self.root.joinpath(*module.split('.'))
        for candidate in (base.with_suffix('.py'), base / '__init__.py'):
            if candidate.is_file():
                return candidate
        return None

    def tree(self, module):
        if module not in self.trees:
            path = self.path(module)
            self.trees[module] = ast.parse(path.read_text(), str(path)) if path else None
        return self.trees[module]

    @staticmethod
    def _top(tree):
        """Module-level statements, including those under top-level if and try."""
        pending = list(tree.body)
        while pending:
            node = pending.pop(0)
            if isinstance(node, (ast.If, ast.Try)):
                pending.extend(node.body + node.orelse + getattr(node, 'finalbody', [])
                               + [item for handler in getattr(node, 'handlers', []) for item in handler.body])
            else:
                yield node

    def bindings(self, module):
        """name -> (kind, node or imported (module, name))."""
        tree = self.tree(module)
        result = {}
        if tree is None:
            return result
        package = module.rsplit('.', 1)[0] if '.' in module else ''
        if self.path(module) and self.path(module).name == '__init__.py':
            package = module
        for node in self._top(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                result[node.name] = ('def', node)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        result[target.id] = ('value', node)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                result[node.target.id] = ('value', node)
            elif isinstance(node, ast.ImportFrom):
                source = node.module or ''
                if node.level:
                    parts = package.split('.') if package else []
                    parts = parts[:len(parts) - (node.level - 1)] if node.level > 1 else parts
                    source = '.'.join(part for part in (*parts, node.module or '') if part)
                for alias in node.names:
                    result[alias.asname or alias.name] = ('import', (source, alias.name))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    result[alias.asname or alias.name.split('.')[0]] = ('import', (alias.name, None))
        return result

    def resolve(self, module, name, depth=0):
        """Follow imports to the defining node: (module, node) or None."""
        if depth > 8:
            return None
        found = self.bindings(module).get(name)
        if found is None:
            return None
        kind, value = found
        if kind == 'import':
            target, imported = value
            return None if imported is None else self.resolve(target, imported, depth + 1)
        return module, value

    def classes(self, module, name):
        """The class and its bases found in the tree, nearest first."""
        seen, order, pending = set(), [], [(module, name)]
        while pending:
            current = self.resolve(*pending.pop(0))
            if current is None or not isinstance(current[1], ast.ClassDef):
                continue
            key = (current[0], current[1].name)
            if key in seen:
                continue
            seen.add(key)
            order.append(current)
            for base in current[1].bases:
                if isinstance(base, ast.Name):
                    pending.append((current[0], base.id))
                elif isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name):
                    imported = self.bindings(current[0]).get(base.value.id)
                    if imported and imported[0] == 'import':
                        pending.append((imported[1][0], base.attr))
        return order


def _parameters(function):
    arguments = function.args
    return {item.arg for item in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs)}


def _assigned(tree, variable):
    """Attributes assigned on ``variable`` anywhere in ``tree``."""
    found = set()
    for inner in ast.walk(tree):
        targets = (inner.targets if isinstance(inner, ast.Assign)
                   else [inner.target] if isinstance(inner, (ast.AnnAssign, ast.AugAssign)) else [])
        for target in targets:
            if (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                    and target.value.id == variable):
                found.add(target.attr)
    return found


def _members(chain):
    methods, attributes = {}, set()
    for _module, node in chain:
        for item in node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                methods.setdefault(item.name, item)
                attributes |= _assigned(item, 'self')
            elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                attributes.add(item.target.id)
            elif isinstance(item, ast.Assign):
                attributes.update(target.id for target in item.targets if isinstance(target, ast.Name))
    return methods, attributes


def _dict_keys(node):
    if not isinstance(node, ast.Dict):
        return None
    return {key.value: value for key, value in zip(node.keys, node.values, strict=True)
            if isinstance(key, ast.Constant) and isinstance(key.value, str)}


def _called_with(tree, strings):
    """Whether one call in ``tree`` takes ``strings``, in order, as literal arguments."""
    for node in ast.walk(tree) if tree is not None else ():
        if isinstance(node, ast.Call):
            found = [arg.value for arg in node.args
                     if isinstance(arg, ast.Constant) and isinstance(arg.value, str)]
            if any(tuple(found[i:i + len(strings)]) == strings for i in range(len(found))):
                return True
    return False


def check_source(root, spec=seams):
    """Every missing or changed seam, as one readable line each.

    A seam in ``spec.FALLBACKS`` that is missing passes when its fallback is
    present, or when it has none (the adapter then does without it).
    """
    source = Source(root)
    problems = []
    fallbacks = getattr(spec, 'FALLBACKS', {})

    def met_by_fallback(key):
        if key not in fallbacks:
            return False
        fallback = fallbacks[key]
        if fallback is None:
            return True
        if len(key) == 2:
            return source.path(fallback[0]) is not None and source.resolve(*fallback) is not None
        chain = source.classes(key[0], key[1])
        return bool(chain) and fallback in _members(chain)[0]

    for module in spec.MODULES:
        if source.path(module) is None and not all(met_by_fallback((module, name))
                                                   for name in spec.NAMES.get(module, (None,))):
            problems.append(f'module {module} is missing')
    for module, names in spec.NAMES.items():
        if source.path(module) is None:
            continue
        for name in names:
            if source.resolve(module, name) is None and not met_by_fallback((module, name)):
                problems.append(f'{module}.{name} is not defined')
    for (module, name), expected in spec.CLASSES.items():
        chain = source.classes(module, name)
        if not chain:
            problems.append(f'class {module}.{name} is not defined')
            continue
        methods, attributes = _members(chain)
        for initializer, variable in expected.get('initializers', {}).items():
            tree = source.tree(initializer)
            if tree is None:
                problems.append(f'initializer module {initializer} is missing')
            else:
                attributes |= _assigned(tree, variable)
        for method in expected['methods']:
            if method not in methods and not met_by_fallback((module, name, method)):
                problems.append(f'{module}.{name}.{method}() is not defined')
        for attribute in expected['attributes']:
            if attribute not in attributes and attribute not in methods:
                problems.append(f'{module}.{name}.{attribute} is never assigned')
        for method, parameters in expected['parameters'].items():
            if method in methods:
                missing = sorted(set(parameters) - _parameters(methods[method]))
                if missing:
                    problems.append(f'{module}.{name}.{method}() no longer accepts {", ".join(missing)}')
    for (module, name), parameters in spec.FUNCTION_PARAMETERS.items():
        found = source.resolve(module, name)
        if found is None or not isinstance(found[1], (ast.FunctionDef, ast.AsyncFunctionDef)):
            problems.append(f'function {module}.{name} is not defined')
            continue
        missing = sorted(set(parameters) - _parameters(found[1]))
        if missing:
            problems.append(f'{module}.{name}() no longer accepts {", ".join(missing)}')
    defaults = source.resolve(*spec.DEFAULTS) if source.path(spec.DEFAULTS[0]) else None
    config = _dict_keys(defaults[1].value) if defaults and isinstance(defaults[1], ast.Assign) else None
    if config is None:
        problems.append(f'{".".join(spec.DEFAULTS)} is not a dict literal')
    else:
        for path in spec.CONFIG_KEYS:
            level = config
            for depth, key in enumerate(path):
                if level is None or key not in level:
                    problems.append(f'configuration key {".".join(path)} is not a Hermes default')
                    break
                if depth + 1 < len(path):
                    level = _dict_keys(level[key])
    for path, module in getattr(spec, 'READ_KEYS', {}).items():
        if not _called_with(source.tree(module), path):
            problems.append(f'configuration key {".".join(path)} is no longer read in {module}')
    for strings, module in getattr(spec, 'CALL_STRINGS', ()):
        if not _called_with(source.tree(module), strings):
            problems.append(f'{module} no longer passes {", ".join(map(repr, strings))} to a call')
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--source', type=Path, required=True, help='Hermes source tree')
    args = parser.parse_args(argv)
    problems = check_source(args.source)
    for problem in problems:
        print(problem)
    if problems:
        print(f'{len(problems)} Hermes seam(s) changed', file=sys.stderr)
        return 1
    print('every Hermes seam is present')
    return 0


if __name__ == '__main__':
    sys.exit(main())
