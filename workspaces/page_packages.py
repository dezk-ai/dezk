"""Interactive bot pages (ADR 0224): the package a bot shows, and its compile.

A bot shows `<name>.page.json`, a JSON object with `page` (1), `source` (a
React module as TSX text), `data` (an object) and an optional `title`. The
model worker checks the module with the frontend's pinned TypeScript native
compiler before it keeps the file. A failed check shows nothing and returns at
most 20 diagnostics to the bot; a passed check keeps the package with the
compiled `module` and the `runtime` version beside it. A failed check also
returns the page-kit declarations, so the bot can read each component's props.

The compiler runs in `page_compile_child.py` under Landlock and limits, with an
empty environment and a wall clock limit. The check is a quality step for the
bot: the module stays untrusted code, and the chat page runs it only in the
opaque-origin page frame. The shape checks and the bounds are application
guards; Landlock confines the compiler process.
"""
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

PAGE_TYPE = 'application/vnd.agent-platform.page+json'
SUFFIX = '.page.json'
RUNTIME = 1
SOURCE_LIMIT = 256 * 1024
DATA_LIMIT = 4 * 1024 * 1024
TITLE_LIMIT = 200
DIAGNOSTIC_LIMIT = 20
MESSAGE_LIMIT = 400
OUTPUT_LIMIT = 1024 * 1024
TIMEOUT = 10
ASSETS = Path(__file__).resolve().parents[1] / '.artifacts' / 'page-compiler'
CHILD = Path(__file__).with_name('page_compile_child.py')
_FIELDS = frozenset({'page', 'source', 'data'})
_KEPT = _FIELDS | {'module', 'runtime'}
_PAGE_LINE = re.compile(r'^page\.tsx\((\d+),(\d+)\): error (TS\d+): (.*)$')
_OTHER_LINE = re.compile(r'^(?:.*\(\d+,\d+\): )?error (TS\d+): (.*)$')
_CHECK_LINE = re.compile(r'^check\.ts\(\d+,\d+\): error (TS\d+): (.*)$')
# A second module that the worker writes: the page's default export must be a React
# component that takes no props, as the frame renders it.
CHECK = ("import Page from './page';\nimport type {ComponentType} from 'react';\n"
         "export const page: ComponentType = Page;\n")
UNAVAILABLE = {'outcome': 'refused', 'reason': 'page-unavailable',
               'guidance': 'Nothing was shown. Interactive pages cannot be checked here now. '
                           'Show the data as a CSV, Markdown or HTML file instead.'}


class PageRefused(Exception):
    """A package the bot can fix: the message says what to change."""


def is_page_name(name):
    return type(name) is str and len(name) > len(SUFFIX) and name.lower().endswith(SUFFIX)


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise PageRefused(f'The package has the field "{key}" twice.')
        value[key] = item
    return value


def _title(value):
    return (type(value) is str and 0 < len(value) <= TITLE_LIMIT
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def package(data):
    """The bot's package: page 1, a TSX source, a data object, and an optional title."""
    try:
        value = json.loads(data.decode('utf-8'), object_pairs_hook=_object)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise PageRefused('A page package must be one UTF-8 JSON object.') from None
    if type(value) is not dict:
        raise PageRefused('A page package must be one UTF-8 JSON object.')
    try:
        json.dumps(value, ensure_ascii=False).encode('utf-8')
    except UnicodeEncodeError:
        raise PageRefused('Remove the unpaired surrogate escapes (such as \\ud800): text must be valid Unicode.') from None
    if {'module', 'runtime'} & set(value):
        raise PageRefused('Remove "module" and "runtime": the platform adds them when it checks the page.')
    unknown = set(value) - _FIELDS - {'title'}
    if unknown or not _FIELDS <= set(value):
        raise PageRefused('A page package has exactly "page", "source" and "data", and optionally "title".')
    if type(value['page']) is not int or value['page'] != 1:
        raise PageRefused('Set "page" to 1.')
    if type(value['source']) is not str or not value['source'].strip():
        raise PageRefused('Set "source" to the page module as TSX text.')
    if len(value['source'].encode('utf-8')) > SOURCE_LIMIT:
        raise PageRefused(f'Keep "source" to {SOURCE_LIMIT // 1024} KiB or less.')
    if type(value['data']) is not dict:
        raise PageRefused('Set "data" to a JSON object.')
    if len(json.dumps(value['data'], ensure_ascii=False, separators=(',', ':')).encode('utf-8')) > DATA_LIMIT:
        raise PageRefused(f'Keep "data" to {DATA_LIMIT // (1024 * 1024)} MiB or less; include only what the page shows.')
    if 'title' in value and not _title(value['title']):
        raise PageRefused(f'Use a "title" of at most {TITLE_LIMIT} printable characters.')
    return value


def kept(data):
    """A kept page's fields, or None when the bytes are not a kept page."""
    try:
        value = json.loads(data.decode('utf-8'), object_pairs_hook=_object)
    except (UnicodeDecodeError, ValueError, RecursionError, PageRefused):
        return None
    if (type(value) is not dict or not _KEPT <= set(value) or set(value) - _KEPT - {'title'}
            or type(value['page']) is not int or value['page'] != 1 or type(value['source']) is not str
            or type(value['data']) is not dict or type(value['module']) is not str
            or type(value['runtime']) is not int or value['runtime'] != RUNTIME
            or ('title' in value and not _title(value['title']))):
        return None
    return value


def _tsconfig(types):
    return {'compilerOptions': {
        'strict': True, 'jsx': 'react-jsx', 'module': 'esnext', 'target': 'es2022', 'moduleResolution': 'bundler',
        'lib': ['es2022', 'dom', 'dom.iterable'], 'types': [], 'noEmitOnError': True, 'skipLibCheck': True,
        'isolatedModules': True, 'resolveJsonModule': False, 'allowJs': False, 'outDir': 'out',
        'paths': {'react': [str(types / 'react' / 'index.d.ts')],
                  'react/jsx-runtime': [str(types / 'react' / 'jsx-runtime.d.ts')],
                  'csstype': [str(types / 'csstype' / 'index.d.ts')]}},
        'files': ['page.tsx', 'check.ts', str(types / 'page-kit' / 'index.d.ts')]}


def diagnostics(text, hidden):
    """At most 20 compiler errors, each with its page line and column, and no host path.
    An indented line that follows an error explains it, for example the missing property,
    so it is kept with its error."""
    found, detail = [], 0
    for line in text.splitlines():
        for path in hidden:
            line = line.replace(path + '/', '').replace(path, '')
        if line[:1].isspace() and line.strip() and found and detail < MESSAGE_LIMIT:
            more = line.strip()[:MESSAGE_LIMIT - detail]
            found[-1], detail = f'{found[-1]} {more}', detail + len(more)
            continue
        if len(found) == DIAGNOSTIC_LIMIT:
            detail = MESSAGE_LIMIT
            continue
        detail = 0
        page, check, other = _PAGE_LINE.match(line), _CHECK_LINE.match(line), _OTHER_LINE.match(line)
        if check:
            found.append(f'page.tsx: {check.group(1)} export default a React component that takes no props '
                         f'({check.group(2)[:MESSAGE_LIMIT]})')
        elif page:
            row, column, code, message = page.groups()
            found.append(f'page.tsx({row},{column}): {code} {message[:MESSAGE_LIMIT]}')
        elif other:
            found.append(f'{other.group(1)} {other.group(2)[:MESSAGE_LIMIT]}')
        else:
            detail = MESSAGE_LIMIT
    return found


class PageCompiler:
    """The staged compiler: `tsc/` with its standard declarations, `types/`, and a manifest."""

    def __init__(self, assets=ASSETS, *, run=subprocess.run, python=sys.executable):
        self.assets, self.run, self.python = Path(assets), run, python
        self.lock, self.checked = threading.Lock(), None

    def _ready(self):
        with self.lock:
            if self.checked is None:
                try:
                    manifest = json.loads((self.assets / 'manifest.json').read_text())
                    with open(self.assets / 'tsc' / 'tsc', 'rb') as binary:
                        digest = hashlib.file_digest(binary, 'sha256').hexdigest()
                    self.checked = (type(manifest) is dict and manifest.get('runtime') == RUNTIME
                                    and manifest.get('tsc_sha256') == digest)
                except (OSError, ValueError):
                    self.checked = False
            return self.checked

    def interface(self):
        """The page-kit declarations that a page compiles against, or None."""
        try:
            return (self.assets / 'types' / 'page-kit' / 'index.d.ts').read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            return None

    def compile(self, source):
        """('module', js) when the module checks, ('diagnostics', [..]) when it does not,
        or None when the compiler cannot run here."""
        if not self._ready():
            return None
        types = self.assets / 'types'
        with tempfile.TemporaryDirectory(prefix='page-') as work:
            folder = Path(work)
            (folder / 'page.tsx').write_text(source, encoding='utf-8')
            (folder / 'check.ts').write_text(CHECK, encoding='utf-8')
            (folder / 'tsconfig.json').write_text(json.dumps(_tsconfig(types)), encoding='utf-8')
            report = folder / 'report.txt'
            try:
                with open(report, 'wb') as output:
                    finished = self.run([self.python, '-I', str(CHILD), str(self.assets / 'tsc'), str(types), work],
                                        env={}, cwd=work, stdin=subprocess.DEVNULL, stdout=output,
                                        stderr=subprocess.DEVNULL, timeout=TIMEOUT, check=False)
            except (OSError, subprocess.TimeoutExpired):
                return None
            module = folder / 'out' / 'page.js'
            if finished.returncode == 0 and module.is_file():
                return 'module', module.read_text(encoding='utf-8')
            if finished.returncode not in (1, 2):
                return None
            with open(report, 'rb') as output:
                text = output.read(OUTPUT_LIMIT).decode('utf-8', 'replace')
            found = diagnostics(text, (work, str(self.assets)))
            return ('diagnostics', found) if found else None


_default = None


def default_compiler():
    global _default
    if _default is None:
        _default = PageCompiler()
    return _default


def prepare(data, compiler=None):
    """The kept bytes of a page package, or the refusal the model reads."""
    try:
        value = package(data)
    except PageRefused as refused:
        return None, {'outcome': 'refused', 'reason': 'invalid-page', 'guidance': f'Nothing was shown. {refused}'}
    compiler = compiler or default_compiler()
    result = compiler.compile(value['source'])
    if result is None:
        return None, dict(UNAVAILABLE)
    kind, detail = result
    if kind == 'diagnostics':
        refusal = {'outcome': 'refused', 'reason': 'page-check-failed', 'diagnostics': detail,
                   'guidance': 'Nothing was shown. Fix these errors in "source" and show the file again.'}
        declarations = compiler.interface()
        if declarations:
            refusal['page_kit'] = declarations
            refusal['guidance'] += ' "page_kit" declares every component and prop that a page can use.'
        return None, refusal
    kept_value = {**value, 'module': detail, 'runtime': RUNTIME}
    return json.dumps(kept_value, ensure_ascii=False, separators=(',', ':')).encode('utf-8'), None
