"""The build facts the About box shows (ADR 0178 amendment 2026-10-20).

A build or deploy step writes one small JSON file; the web process only reads it.
Each value must match a closed pattern, so the file cannot carry a host name, a
path, or a key into a page. A missing file, a missing value, or a value that does
not match reads as None, and the page says "Not recorded". Nothing is guessed.
This module imports no Django, so the writer script can use it on a deploy host.
"""
import json
import os
import re
from pathlib import Path
from control_plane import dezk_env

NOT_RECORDED = 'Not recorded'
ENVIRONMENT = 'DEZK_BUILD_INFO'
# The deploy step writes here; the runtime copy of control_plane carries it into each world.
DEFAULT_PATH = Path(__file__).resolve().parent / 'build-info.json'
# An install release carries its facts here. The upgrade tells an install from a development checkout by the
# absence of build-info.json, so that name stays with the checkout.
RELEASE_PATH = DEFAULT_PATH.with_name('release-info.json')
MAXIMUM_BYTES = 4096

PATTERNS = {
    # A release build gives 2026.11.27, 2026.11.27.4 or either with a label of 1 to 16 lower-case letters, such as
    # 2026.11.27.4-dev (scripts/release_bundle.py VERSION); A labelled version read as "Not recorded"
    # before the label part.
    'version': re.compile(r'\d{1,4}\.\d{1,4}\.\d{1,6}(?:[.+-][0-9A-Za-z.]{1,24})?(?:-[a-z]{1,16})?'),
    'build': re.compile(r'[0-9]{1,12}'),
    'commit': re.compile(r'[0-9a-f]{7,12}'),
    'built_at': re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z'),
}


def clean(values):
    """Only the known fields, each a string that matches its pattern; others are None."""
    values = values if isinstance(values, dict) else {}
    return {name: value if isinstance(value, str) and pattern.fullmatch(value) else None
            for name, pattern in PATTERNS.items() for value in (values.get(name),)}


def path():
    configured = dezk_env.get(ENVIRONMENT, '')
    if configured:
        return Path(configured)
    return DEFAULT_PATH if DEFAULT_PATH.exists() else RELEASE_PATH


_cache = {}


def raw(source=None):
    """The file's JSON value as written, not yet cleaned. A changed file is read again; an unreadable one gives {}."""
    source = Path(source) if source is not None else path()
    try:
        status = source.stat()
        key = (str(source), status.st_mtime_ns, status.st_size)
        if key not in _cache:
            if status.st_size > MAXIMUM_BYTES:
                raise ValueError('Build information file is too large.')
            _cache.clear()
            _cache[key] = json.loads(source.read_text(encoding='utf-8'))
        return _cache[key]
    except (OSError, ValueError):
        return {}


def read(source=None):
    """The cleaned build facts."""
    return clean(raw(source))


def shown(values):
    """The same facts as page text: a missing value reads "Not recorded"."""
    return {name: value if value is not None else NOT_RECORDED for name, value in clean(values).items()}
