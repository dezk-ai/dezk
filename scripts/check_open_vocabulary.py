#!/usr/bin/env python3
"""docs/editions.md: fail when a shipped open file names more of a reviewed vocabulary than its
baseline allows.

    python3 scripts/check_open_vocabulary.py [ROOT] [--vocabulary FILE] [--allow PATH] [--base COMMIT]
                                             [--update-baseline | --record-baseline | --strict | --update-ratchet]
                                             [--shipped-strict]

This file is the engine. It holds no vocabulary. The data does not ship:
- the vocabulary file (default: ``scripts/commercial_vocabulary.json`` in a top-level folder of ROOT) names reviewed
  ``terms`` and ``patterns`` by class, and the ``collect`` sources from which the check takes more identifiers;
- the allow data (default: the folder ``vocabulary/`` beside the vocabulary file, or the older single file
  ``vocabulary_allow.json``) holds reviewed ``allow`` entries, the ``strings`` entries, the ``baseline`` and the
  ``ratchet``.

The allow folder. ``policy.json`` holds the flags (``strict``, ``shipped_strict``) and the comment. The
folder ``files/`` holds one file for each source path or glob of an entry (``check_open_content.source_file``: the
path with ``.json``, and each glob character and colon as ``%XX``), with the ``allow``, ``strings``, ``baseline`` and
``ratchet`` entries of that source only, so that two changes conflict only when they change the entries of the same
source. An entry in the file of another source fails, and so does a file of the older area layout. The check
reads the folder as one list, and it writes each entry back to the file of its source and removes the empty files.

Matching. The check splits each text into word tokens: it splits on each character that is not a letter or a digit,
and it splits a word on case changes and digits, so ``fileName``, ``file_name``, ``file-name`` and "File name" are
all the tokens ``file name``. A term is a token sequence, and it matches a contiguous token sequence, without case.
GT1: the regular inflections of a term's last word (``inflections``) match too, and their hits count under the
term, so "Grant files" is a hit of ``grant file``.
A pattern is a regular expression without case; it matches the raw text.

Collected identifiers. Each ``collect`` source names files (globs over the repository) and a ``kind``:
- ``python_names``: the names of the functions and classes that the files define, at the top level or in the
  classes that ``within`` names;
- ``python_strings``: the string constants, the dictionary keys and the keyword names in the values of the
  top-level assignments that ``names`` names;
- ``call_strings``: the first string argument of each call of a function that ``calls`` names;
- ``ts_exports``: the names that the files export;
- ``excluded_folders``: the last path part of each ``exclude`` entry of the export manifest under ``prefix``.
The sources are read in the repository that holds the vocabulary file (two folders above it), so an export
tree, which has no commercial files, is checked with the same terms. An identifier becomes a term of the class of
its source when it has ``min_tokens`` tokens or more (default 2) and
``ignore`` does not name it; an ``ignore`` entry is a name, or ``{name, reason}`` for a reviewed exclusion. A later
slice adds the kinds of the extension registrations.

Scope. The check reads the shipped files: the files of ROOT that ``scripts/dezk_export.json`` selects, or each file
of a tree without that manifest. It reads the suffixes in ``SUFFIXES``, names without a suffix (including dotfiles),
and the public suffix list. It includes comments. Each file uses its export path, so the same baseline serves the
repository and an export tree. It counts the text
that the export writes: before it counts, it applies the export's changes (``dezk_export.derive``: the rewrite rules
of the manifest and the links to left-out documents) to each file that the export changes.

The rules.
- ``allow`` entries are ``{file, term, count, reason}``; ``file`` is a glob. They take hits first, and each needs
  exactly its count: more hits fail, and fewer hits fail too, so the list stays reviewed. A count below 1 fails: the
  entry matches nothing. An entry without a reason fails: a reviewed entry says why the text keeps the
  word.
- An open test file (``test_file``) has no baseline and no ratchet: each of its hits needs a reviewed
  allow entry with its reason, for example the Q37 test hook that the commercial suite overrides. A baseline or
  ratchet entry that names a test file fails.
- ``baseline`` is ``{file: {term: count}}``, the ratchet. More hits than the baseline fail. GT1: fewer hits
  fail too, so a stale count cannot hide a new hit; ``--update-baseline`` lowers the entries, and it never raises one.
- ``--record-baseline`` writes the current counts. With a base commit (``--base``, or in CI the base that
  ``.gitlab/ci_scope.py`` uses), a term whose baseline total is higher than in the base allow file is refused,
  unless the files of the base already held the new total: the change then only records hits that existed (a new
  term). A base without the allow file skips this part.

Strict mode. With ``"strict": true`` in the allow file, or ``--strict``, the check has no
baseline: each hit that no allow entry takes fails, a non-empty ``baseline`` fails, and the baseline options do not
apply. ``scripts/check_open_strings.py`` reads the same flag for its ``ratchet`` entries.
- ``ratchet`` is ``{file: {term: count}}``, the per-file counts of the open files that still have renamable
  commercial names. It applies only in strict mode, and only to the files and terms that it names: each other
  hit fails. More hits than the entry fail. GT1: fewer hits fail too, so a cleanup change lowers its entries
  with ``--update-ratchet``, which sets them to the current counts, removes empty ones, and never raises one.
- With a base commit, a ratchet entry that is higher than the entry of the base allow data fails, and so does an
  entry that the base does not have. So a change cannot add a commercial name and raise the ratchet together. A base
  without ``ratchet`` skips this part.
- The cutover gate: with ``"shipped_strict": true`` in ``policy.json``, or ``--shipped-strict``, each ratchet
  entry for a shipped file that is not test code fails; a test file has no ratchet in any mode. It is
  off until the cutover change sets it.

A tree without the vocabulary file and without the export manifest (the dezk tree) has no vocabulary: the check
says that it is skipped and passes. A tree with the manifest and without the vocabulary file fails, so a lost file
cannot turn the check off. It prints ``{"terms": N, "hits": N, "files": N, "classes": {...}}``. Exit 0 with no
failure, 1 otherwise. It reads text, not behavior: it is a review aid, not a security boundary.
"""
import ast
import fnmatch
import json
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_open_content import EXPORT, at_base, ci_base, exported_text, repository_files, shipped  # noqa: E402
from check_open_content import parse, test_code  # noqa: E402
from check_open_content import data_file as _data_file  # noqa: E402
from check_open_content import base_parts, folder_parts, source_file, write_parts  # noqa: E402

VOCABULARY = 'scripts/commercial_vocabulary.json'
ALLOW = 'vocabulary'
LEGACY_ALLOW = 'vocabulary_allow.json'
POLICY = 'policy.json'
SOURCES = 'files'
LISTS, TABLES = ('allow', 'strings'), ('baseline', 'ratchet')
SUFFIXES = ('.py', '.ts', '.tsx', '.js', '.mjs', '.cjs', '.css', '.html', '.txt', '.json', '.sh', '.toml', '.service',
            '.timer', '.md', '.yml', '.yaml', '.conf', '.cfg', '.ini', '.desktop', '.patch', '.sql', '.xml', '.config',
            '.Dockerfile', '.svg', '.lock')
# Audit 16 SH-G4: an escape sequence of the source text (``\n``, ``\t``, ``\r``) separates words, so that
# ``'\nword'`` is the token ``word``. A doubled backslash is a backslash, not the start of an escape, so ``'\\\\word'``
# keeps the token ``word``: the scan reads each backslash pair before the next character.
ESCAPE = re.compile(r'\\(.)', re.DOTALL)
WORD = re.compile(r'[A-Za-z0-9]+')
PART = re.compile(r'[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+')


def tokens(text):
    """The lower-case word tokens of ``text``."""
    text = ESCAPE.sub(lambda match: ' ' if match[1] in 'ntr' else match[0], text)
    return [part.lower() for word in WORD.findall(text) for part in PART.findall(word)]


def _matches(path, patterns):
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def _string_values(node):
    """The string constants, dictionary keys and keyword names in ``node``."""
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and type(child.value) is str:
            yield child.value
        elif isinstance(child, ast.keyword) and child.arg:
            yield child.arg


def collected(root, source, files):
    """The identifiers of one ``collect`` source."""
    kind, names = source['kind'], []
    if kind == 'excluded_folders':
        manifest = json.loads((root / EXPORT).read_text()) if (root / EXPORT).is_file() else {'exclude': []}
        prefix = source['prefix']
        return [name for entry in manifest['exclude'] if entry.startswith(prefix)
                and (name := entry[len(prefix):].strip('/').split('/')[0]) and '.' not in name]
    for path in files:
        if not _matches(path, source['files']):
            continue
        text = (root / path).read_text(errors='replace')
        if kind == 'ts_exports':
            names += re.findall(r'^export\s+(?:default\s+)?(?:async\s+)?(?:const|let|var|function\*?|class|type|'
                                r'interface|enum)\s+([A-Za-z_$][\w$]*)', text, re.M)
            for group in re.findall(r'^export\s*\{([^}]*)\}', text, re.M):
                names += [item.split(' as ')[-1].strip() for item in group.split(',') if item.strip()]
            continue
        tree = parse(path, text, 'check_open_vocabulary')
        for node in tree.body:
            if kind == 'python_names':
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    names.append(node.name)
                if isinstance(node, ast.ClassDef) and node.name in source.get('within', ()):
                    names += [item.name for item in node.body
                              if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
            elif kind == 'python_strings' and isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(isinstance(target, ast.Name) and target.id in source['names'] for target in targets):
                    names += list(_string_values(node.value))
            elif kind == 'call_strings':
                for child in ast.walk(node):
                    if isinstance(child, ast.Call) and getattr(child.func, 'id', getattr(child.func, 'attr', None)) \
                            in source['calls'] and child.args and isinstance(child.args[0], ast.Constant) \
                            and type(child.args[0].value) is str:
                        names.append(child.args[0].value)
        if kind not in ('python_names', 'python_strings', 'call_strings'):
            raise SystemExit(f'check_open_vocabulary: unknown collect kind {kind!r}')
    return names


def phrases(vocabulary, sources):
    """The commercial phrases of ``vocabulary`` for ``scripts/check_open_strings.py``: its ``strings``, and each
    collected identifier with a hyphen of the classes that ``string_classes`` names (an identifier such as a seed
    id is shown as it is)."""
    found = list(vocabulary.get('strings', ()))
    files = repository_files(sources)
    for source in vocabulary.get('collect', ()):
        if source['class'] in vocabulary.get('string_classes', ()):
            found += [name for name in collected(sources, source, files) if '-' in name and name not in found]
    return found


def vocabulary_terms(root, vocabulary, files):
    """``(terms, patterns)``: {token tuple: (key, class)} and [(key, class, compiled pattern)]."""
    terms, ignore = {}, {tuple(tokens(item['name'] if isinstance(item, dict) else item))
                         for item in vocabulary.get('ignore', ())}
    for kind, words in vocabulary.get('terms', {}).items():
        for word in words:
            terms.setdefault(tuple(tokens(word)), kind)
    minimum = vocabulary.get('min_tokens', 2)
    for source in vocabulary.get('collect', ()):
        for name in collected(root, source, files):
            key = tuple(tokens(name))
            if len(key) >= source.get('min_tokens', minimum) and key not in ignore:
                terms.setdefault(key, source['class'])
    patterns = [(f're:{pattern}', kind, re.compile(pattern, re.I))
                for kind, listed in vocabulary.get('patterns', {}).items() for pattern in listed]
    found = {key: (' '.join(key), kind) for key, kind in terms.items() if key}
    # GT1: an inflected last word ("grant files") counts under the term, so its entries keep their keys.
    # An exact term keeps its own entry, and an ignored name stays ignored.
    for key, value in list(found.items()):
        for form in inflections(key[-1]):
            if key[:-1] + (form,) not in ignore:
                found.setdefault(key[:-1] + (form,), value)
    return found, patterns


def inflections(word):
    """The regular inflections of a word: s or es, ed or d, ing, and ies and ied for a consonant and y. It does not
    know irregular forms or a doubled consonant (``stopped``)."""
    if not word.isalpha():
        return set()
    forms = {word + 'es' if word.endswith(('s', 'x', 'z', 'ch', 'sh')) else word + 's', word + 'ed', word + 'ing'}
    if word.endswith('e'):
        forms |= {word + 'd', word[:-1] + 'ing'}
        forms -= {word + 'ed', word + 'ing'}
    if len(word) > 2 and word.endswith('y') and word[-2] not in 'aeiou':
        forms = {word[:-1] + 'ies', word[:-1] + 'ied', word + 'ing'}
    return forms - {word}


def count(text, terms, patterns, first=None):
    """{term key: hits} in ``text``."""
    first = first if first is not None else _first(terms)
    found = {}
    words = tokens(text)
    for index, word in enumerate(words):
        for size, key in first.get(word, ()):
            if tuple(words[index:index + size]) == key:
                name = terms[key][0]
                found[name] = found.get(name, 0) + 1
    for name, _, pattern in patterns:
        if hits := len(pattern.findall(text)):
            found[name] = hits
    return found


def _first(terms):
    first = {}
    for key in terms:
        first.setdefault(key[0], []).append((len(key), key))
    return first


def shipped_paths(root, pairs=None):
    """Map repository paths to exported text paths. Read suffixless files, including dotfiles.
    The public suffix list is UTF-8 text. Other .dat files can be binary."""
    if pairs is None:
        renamed = json.loads((root / EXPORT).read_text()).get('rename', {}) if (root / EXPORT).is_file() else {}
        pairs = {path: renamed.get(path, path) for path in shipped(root)}
    return {path: out for path, out in pairs.items() if (root / path).is_file()
            and (not Path(out).suffix or out.endswith(SUFFIXES) or Path(out).name == 'public_suffix_list.dat')}


def scan(root, vocabulary, sources):
    """``(counts, classes)``: {export path: {term: hits}} and {term: class}, of the text that the export ships."""
    pairs, exported = exported_text(root)
    paths = shipped_paths(root, pairs)
    terms, patterns = vocabulary_terms(sources, vocabulary, repository_files(sources))
    first = _first(terms)
    counts = {}
    for path, out in sorted(paths.items()):
        try:
            text = exported(out, (root / path).read_text())
        except (OSError, UnicodeDecodeError):
            continue
        if found := count(text, terms, patterns, first):
            counts[out] = found
    classes = {name: kind for name, kind in terms.values()}
    classes.update({name: kind for name, kind, _ in patterns})
    return counts, classes, (terms, patterns)


def place(path):
    """The per-source file of an entry path or glob, relative to the allow folder."""
    return f'{SOURCES}/{source_file(path)}'


def allow_data(folder):
    """The default allow data beside the vocabulary file: the folder, or the older single file."""
    if (folder / ALLOW).is_dir() or not (folder / LEGACY_ALLOW).is_file():
        return folder / ALLOW
    return folder / LEGACY_ALLOW


def merge(parts):
    """``(listed, misplaced)`` from {file name relative to the folder: data} of an allow folder. A file of the older
    area layout (``workspaces.json``) is read too, so that a base from before an internal change compares, but it is misplaced."""
    listed, misplaced = {}, []
    for name, data in sorted(parts.items()):
        for key, value in data.items():
            if key in LISTS:
                listed.setdefault(key, []).extend(value)
            elif key in TABLES:
                listed.setdefault(key, {}).update(value)
            elif name == POLICY:
                listed[key] = value
            else:
                misplaced.append(f'{ALLOW}/{name}: the key {key} belongs in {ALLOW}/{POLICY}')
        if name == POLICY:
            continue
        if not name.startswith(f'{SOURCES}/'):
            misplaced.append(f'{ALLOW}/{name}: a file of the older area layout; the split script beside the '
                             f'vocabulary file moves its entries to one file for each source under {ALLOW}/{SOURCES}/')
            continue
        misplaced += [f'{ALLOW}/{name}: the entry for {item["file"]} belongs in {ALLOW}/{place(item["file"])}'
                      for key in LISTS for item in data.get(key, ()) if place(item['file']) != name]
        misplaced += [f'{ALLOW}/{name}: the {key} of {path} belongs in {ALLOW}/{place(path)}'
                      for key in TABLES for path in data.get(key, {}) if place(path) != name]
    return listed, misplaced


def load(path):
    """``(listed, misplaced)``: the allow data of a folder or of a single file, as one dictionary."""
    if path is not None and path.is_dir():
        return merge(folder_parts(path))
    return (json.loads(path.read_text()) if path is not None and path.is_file() else {}), []


def load_at_base(root, base, path):
    """The allow data of ``base`` at the place of ``path``, or of the older single file beside it; None if the base
    has neither. It raises ValueError when ``path`` is not in ``root``."""
    listed = path.resolve().relative_to(root).as_posix()
    folder = listed if path.is_dir() or path.name == ALLOW else str(PurePosixPath(listed).parent / ALLOW)
    if parts := base_parts(root, base, folder):
        return merge(parts)[0]
    single = str(PurePosixPath(folder).parent / LEGACY_ALLOW)
    try:
        return json.loads(at_base(root, base, 'show', f'{base}:{single}'))
    except (subprocess.CalledProcessError, ValueError):
        return None


def sort_key(entry):
    """The stable order of the entries of one source: by term or string, then by the whole entry."""
    return entry.get('term', entry.get('string', '')), json.dumps(entry, sort_keys=True, ensure_ascii=False)


def save(path, listed):
    """Write ``listed`` to a single allow file, or to the policy file and the per-source files of an allow folder.
    It removes the files of the older area layout and each per-source file that has no entry left."""
    if not path.is_dir():
        path.write_text(dumps(listed))
        return
    head = {key: value for key, value in listed.items() if key not in LISTS + TABLES}
    text = json.dumps(head, indent=1, ensure_ascii=False) + '\n'
    if not (path / POLICY).is_file() or (path / POLICY).read_text() != text:
        (path / POLICY).write_text(text)
    parts = {}
    for key in LISTS:
        for item in listed.get(key, ()):
            parts.setdefault(source_file(item['file']), {}).setdefault(key, []).append(item)
    for key in TABLES:
        for file, entries in listed.get(key, {}).items():
            parts.setdefault(source_file(file), {}).setdefault(key, {})[file] = dict(sorted(entries.items()))
    for name, part in list(parts.items()):
        parts[name] = {key: sorted(part[key], key=sort_key) if key in LISTS else part[key]
                       for key in LISTS + TABLES if key in part}
    for item in path.glob('*.json'):
        if item.name != POLICY:
            item.unlink()
    write_parts(path / SOURCES, parts)


def where(allow_path, file):
    """The allow file that holds the entry for ``file``, as a message names it."""
    return f'{ALLOW}/{place(file)}' if allow_path.is_dir() else allow_path.name


def base_check(root, base, baseline, matcher, allow_path):
    """Lines and whether one is refused, for the baseline terms whose total grows against ``base``."""
    if base is None:
        return ['open-vocabulary ratchet: skipped; no base commit (give --base COMMIT, or run in CI)'], False
    try:
        listed = allow_path.resolve().relative_to(root).as_posix()
        old = load_at_base(root, base, allow_path)
    except ValueError:
        return ['open-vocabulary ratchet: skipped; the allow file is not in this tree'], False
    if old is None:
        return [f'open-vocabulary ratchet: skipped; this clone cannot read {listed} of the base commit {base}'], False
    old = old.get('baseline', {})
    manifest = {}
    try:
        manifest = json.loads(at_base(root, base, 'show', f'{base}:{EXPORT}'))
    except (subprocess.CalledProcessError, ValueError):
        pass
    renamed = {out: path for path, out in manifest.get('rename', {}).items()}

    def totals(table):
        result = {}
        for entries in table.values():
            for term, hits in entries.items():
                result[term] = result.get(term, 0) + hits
        return result
    new, before = totals(baseline), totals(old)
    lines, refused = [], False
    terms, patterns = matcher
    for term in sorted(name for name, hits in new.items() if hits > before.get(name, 0)):
        held = 0
        for out, entries in baseline.items():
            if term in entries:
                try:
                    text = at_base(root, base, 'show', f'{base}:{renamed.get(out, out)}')
                except subprocess.CalledProcessError:
                    continue
                held += count(text, {key: value for key, value in terms.items() if value[0] == term},
                              [item for item in patterns if item[0] == term]).get(term, 0)
        if held >= new[term]:
            lines.append(f'{listed}: the baseline of "{term}" grows from {before.get(term, 0)} to {new[term]}, '
                         f'allowed: the base {base[:12]} already held {held} hits')
        else:
            refused = True
            lines.append(f'{listed}: the baseline of "{term}" grows from {before.get(term, 0)} to {new[term]}, '
                         f'refused: the base {base[:12]} held {held} hits, so the change adds them; make the text '
                         f'neutral, move it to the commercial package, or add a reviewed allow entry')
    return [f'open-vocabulary ratchet: {len(lines)} baseline terms grow against the base {base[:12]}'] + lines, refused


def ratchet_check(root, base, ratchet, allow_path):
    """Lines and whether one is refused, for the ratchet entries that are higher than in the base allow file."""
    if base is None:
        return ['open-vocabulary: strict; ratchet base comparison skipped; no base commit (give --base COMMIT, or '
                'run in CI)'], False
    try:
        old = load_at_base(root, base, allow_path)
    except ValueError:
        old = None
    if old is None:
        return [f'open-vocabulary: strict; ratchet base comparison skipped; this clone cannot read the allow data '
                f'of the base commit {base}'], False
    if 'ratchet' not in old:
        return [f'open-vocabulary: strict; ratchet base comparison skipped; the base {base[:12]} has no ratchet'], \
            False
    lines = [f'{where(allow_path, path)}: the ratchet entry for "{term}" in {path} is {hits}, but the base '
             f'{base[:12]} allows '
             f'{old["ratchet"].get(path, {}).get(term, 0)}; the ratchet never grows: make the text neutral, move it '
             f'to the commercial package, or add a reviewed allow entry'
             for path, entries in sorted(ratchet.items()) for term, hits in sorted(entries.items())
             if hits > old['ratchet'].get(path, {}).get(term, 0)]
    return [f'open-vocabulary: strict; {len(lines)} ratchet entries grow against the base {base[:12]}'] + lines, \
        bool(lines)


def dumps(listed):
    """The allow file as text: one line for each allow entry and for the baseline of each file, so that a change
    to the baseline is a short diff."""
    def items(name):
        rows = ',\n'.join('  ' + json.dumps(entry, ensure_ascii=False) for entry in listed[name])
        return f' "{name}": [\n{rows}\n ]' if rows else f' "{name}": []'

    def table(name):
        rows = ',\n'.join(f'  {json.dumps(path)}: {json.dumps(entries, ensure_ascii=False)}'
                           for path, entries in listed[name].items())
        return f' "{name}": {{\n{rows}\n }}' if rows else f' "{name}": {{}}'
    head = {key: value for key, value in listed.items() if key not in LISTS + TABLES}
    parts = [json.dumps(head, indent=1, ensure_ascii=False)[2:-2]] if head else []
    parts += [items(key) for key in LISTS if key in listed] + [table(key) for key in TABLES if key in listed]
    return '{\n' + ',\n'.join(parts) + '\n}\n'


def test_file(path):
    """True for an open test file: test code (``check_open_content.test_code``) or a frontend spec."""
    return test_code(path) or '.spec.' in path.rsplit('/', 1)[-1]


def data_file(root):
    """The vocabulary file of ``root``: ``scripts/commercial_vocabulary.json`` in one top-level folder, or None."""
    return _data_file(root, VOCABULARY)


def check(root, vocabulary_path, allow_path, base, mode=None, shipped_strict=False):
    """``(lines, failed)`` for ``root``."""
    if vocabulary_path is None or not vocabulary_path.is_file():
        if (root / EXPORT).is_file():
            return [f'check_open_vocabulary: this tree has the export manifest {EXPORT} but no vocabulary file; '
                    f'restore it'], True
        return ['open-vocabulary: skipped; this tree has no vocabulary file (the dezk tree). The private repository '
                'runs the check on each export.'], False
    vocabulary = json.loads(vocabulary_path.read_text())
    listed, misplaced = load(allow_path)
    listed.setdefault('allow', [])
    listed.setdefault('baseline', {})
    counts, classes, matcher = scan(root, vocabulary, vocabulary_path.resolve().parents[2])
    allow, baseline = listed['allow'], listed['baseline']
    used = [0] * len(allow)
    lines, failed, rest = list(misplaced), bool(misplaced), {}
    shipped_strict = shipped_strict or bool(listed.get('shipped_strict'))
    strict = mode in ('strict', 'lower') or shipped_strict or bool(listed.get('strict'))
    ratchet = listed.get('ratchet', {}) if strict else {}
    if strict and mode in ('update', 'record'):
        return [f'{allow_path.name}: the strict check has no baseline to update or record'], True
    if strict and any(baseline.values()):
        failed = True
        lines.append(f'{allow_path.name}: the strict check has no baseline; remove the baseline of '
                     f'{len(baseline)} files')
    if strict:
        baseline = {}
    for path, found in sorted(counts.items()):
        for term, hits in sorted(found.items()):
            for index, entry in enumerate(allow):
                if entry['term'] == term and fnmatch.fnmatchcase(path, entry['file']):
                    taken = min(hits, entry['count'] - used[index])
                    used[index] += taken
                    hits -= taken
            if hits:
                rest.setdefault(path, {})[term] = hits
    for index, entry in enumerate(allow):
        if type(entry['count']) is not int or entry['count'] < 1:
            failed = True
            lines.append(f'{where(allow_path, entry["file"])}: the allow entry for "{entry["term"]}" in '
                         f'{entry["file"]} allows {entry["count"]} hits; an entry that allows no hit matches nothing, '
                         f'remove it')
        elif not isinstance(entry.get('reason'), str) or not entry['reason'].strip():
            failed = True
            lines.append(f'{where(allow_path, entry["file"])}: the allow entry for "{entry["term"]}" in '
                         f'{entry["file"]} has no reason; a reviewed entry says why the text keeps the word')
        elif used[index] != entry['count']:
            failed = True
            lines.append(f'{where(allow_path, entry["file"])}: the allow entry for "{entry["term"]}" in '
                         f'{entry["file"]} allows '
                         f'{entry["count"]} hits, but the check found {used[index]}; lower its count or remove it')
    if mode == 'record':
        baseline = {path: found for path, found in rest.items() if not test_file(path)}
    if mode == 'lower':
        ratchet = {path: kept for path, entries in ratchet.items()
                   if (kept := {term: min(hits, rest.get(path, {}).get(term, 0)) for term, hits in entries.items()
                                if rest.get(path, {}).get(term, 0)})}
        listed['ratchet'] = ratchet
        save(allow_path, listed)
    for path, found in sorted(rest.items()):
        for term, hits in sorted(found.items()):
            if test_file(path):
                # Note: a hit of an open test file needs a reviewed allow entry; no ratchet or baseline takes it.
                failed = True
                lines.append(f'{path}: {hits} hits of "{term}" ({classes.get(term, "?")}) in an open test file, which '
                             f'has no ratchet; add a reviewed allow entry with its reason, make the text '
                             f'neutral, or move it to the commercial package')
                continue
            allowed = (ratchet if strict else baseline).get(path, {}).get(term, 0)
            if hits > allowed:
                failed = True
                lines.append(f'{path}: {hits} hits of "{term}" ({classes.get(term, "?")}), the '
                             f'{("ratchet" if allowed else "strict check") if strict else "baseline"} allows '
                             f'{allowed}; make the text neutral, move it to the commercial package, or add a '
                             f'reviewed allow entry')
    tested = sorted(path for path in {**baseline, **ratchet} if test_file(path))
    failed = failed or bool(tested)
    lines += [f'{where(allow_path, path)}: the {"ratchet" if strict else "baseline"} entry for the open test file '
              f'{path} fails; a test file has no ratchet, so each hit needs a reviewed allow entry with its reason'
              for path in tested]
    # GT1: a ratchet entry needs exactly its count. A higher entry would let a new hit in, so it fails until
    # --update-ratchet lowers it.
    above = [(path, term, hits) for path, entries in sorted(ratchet.items()) for term, hits in sorted(entries.items())
             if rest.get(path, {}).get(term, 0) < hits or type(hits) is not int or hits < 1]
    failed = failed or bool(above)
    lines += [f'{where(allow_path, path)}: the ratchet entry for "{term}" in {path} allows {hits} hits, but the check '
              f'found {rest.get(path, {}).get(term, 0)}; the count must be exact, lower it (--update-ratchet)'
              for path, term, hits in above]
    if shipped_strict:
        gated = sorted(path for path in ratchet if not test_file(path))
        failed = failed or bool(gated)
        lines += [f'{where(allow_path, path)}: the cutover gate (shipped_strict) allows no ratchet for the shipped '
                  f'file {path} ({sum(ratchet[path].values())} hits); make the text neutral, move it to the '
                  f'commercial package, or add a reviewed allow entry' for path in gated]
    lower = [(path, term, hits) for path, entries in sorted(baseline.items()) for term, hits in sorted(entries.items())
             if rest.get(path, {}).get(term, 0) < hits]
    if lower and mode == 'update':
        baseline = {path: kept for path, entries in baseline.items()
                    if (kept := {term: min(hits, rest.get(path, {}).get(term, 0)) for term, hits in entries.items()
                                 if rest.get(path, {}).get(term, 0)})}
        lower = []
    if mode in ('update', 'record'):
        listed['baseline'] = {path: dict(sorted(baseline[path].items())) for path in sorted(baseline)}
        save(allow_path, listed)
    # GT1: a baseline entry needs exactly its count too, until --update-baseline lowers it.
    failed = failed or bool(lower)
    lines += [f'{allow_path.name}: the baseline of "{term}" in {path} is {hits}, but the check found '
              f'{rest.get(path, {}).get(term, 0)}; the count must be exact, lower it (--update-baseline)'
              for path, term, hits in lower]
    if strict:
        held = sum(hits for entries in ratchet.values() for hits in entries.values())
        compared, refused = ratchet_check(root, base, ratchet, allow_path)
        ratchet = [f'open-vocabulary: strict; no baseline; the ratchet holds {held} hits in {len(ratchet)} files']
        ratchet += compared
    else:
        ratchet, refused = base_check(root, base, baseline, matcher, allow_path)
    totals = {}
    for found in counts.values():
        for term, hits in found.items():
            totals[classes.get(term, '?')] = totals.get(classes.get(term, '?'), 0) + hits
    summary = {'terms': len(classes), 'hits': sum(totals.values()), 'files': len(counts),
               'classes': dict(sorted(totals.items()))}
    return [json.dumps(summary)] + lines + ratchet, failed or refused


def main(argv=None, env=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    options = {}
    for name in ('--vocabulary', '--allow', '--base'):
        if name in arguments:
            index = arguments.index(name)
            options[name] = arguments[index + 1]
            del arguments[index:index + 2]
    modes = [name for flag, name in (('--update-baseline', 'update'), ('--record-baseline', 'record'),
                                     ('--strict', 'strict'), ('--update-ratchet', 'lower')) if flag in arguments]
    if len(modes) > 1:
        raise SystemExit('check_open_vocabulary: give one of --update-baseline, --record-baseline, --strict and '
                         '--update-ratchet')
    mode = modes[0] if modes else None
    positional = [argument for argument in arguments if not argument.startswith('--')]
    root = Path(positional[0] if positional else Path(__file__).resolve().parents[1]).resolve()
    base = options.get('--base', ci_base(os.environ if env is None else env))
    vocabulary = Path(options['--vocabulary']) if '--vocabulary' in options else data_file(root)
    allow = Path(options['--allow']) if '--allow' in options else allow_data(vocabulary.parent) if vocabulary else None
    lines, failed = check(root, vocabulary, allow, base, mode, '--shipped-strict' in arguments)
    print('\n'.join(lines))
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
