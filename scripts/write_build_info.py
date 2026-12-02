#!/usr/bin/env python3
"""Write the build facts the About box shows (ADR 0178 amendment 2026-10-20).

A deploy runs this in the source tree after it checks out a commit and builds the
frontend. It records the pyproject version, a build number, the short commit and the
build time.
The build number is BUILD_NUMBER or CI_PIPELINE_IID when set, else the count of
commits that lead to HEAD. A fact it cannot read is left out, and the page then
says "Not recorded". It writes nothing else and changes no service.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import tomllib
from datetime import datetime, timezone
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY))
from control_plane.build_info import DEFAULT_PATH, clean  # noqa: E402


def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def git(source, *arguments):
    try:
        return subprocess.run(['git', '-C', str(source), *arguments], capture_output=True, text=True,
                              timeout=30, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def version(source):
    try:
        return tomllib.loads((source / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError):
        return None


def facts(source, *, environment=os.environ, at=None):
    at = at or now()
    build = environment.get('BUILD_NUMBER') or environment.get('CI_PIPELINE_IID') or git(source, 'rev-list', '--count', 'HEAD')
    values = {'version': version(source), 'build': build, 'commit': git(source, 'rev-parse', '--short=9', 'HEAD'),
              'built_at': at}
    return {name: value for name, value in clean(values).items() if value is not None}


def write(output, values):
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', dir=output.parent, prefix='.build-info-', delete=False,
                                     encoding='utf-8') as handle:
        json.dump({'schema': 1, **values}, handle, sort_keys=True)
        handle.write('\n')
    os.chmod(handle.name, 0o644)
    os.replace(handle.name, output)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=REPOSITORY)
    parser.add_argument('--output', type=Path, default=DEFAULT_PATH)
    args = parser.parse_args(argv)
    values = facts(args.source)
    write(args.output, values)
    print('build information: ' + ', '.join(f'{name} {values[name]}' for name in values))


if __name__ == '__main__':
    main()
