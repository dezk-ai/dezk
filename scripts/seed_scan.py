#!/usr/bin/env python3
"""Scan the platform skill seeds of one release with the pinned Hermes scanner.

Usage: seed_scan.py SEEDS_DIRECTORY OUTPUT_JSON

An install has no scanner, so the release build scans its seeds once and carries the result in
source.tar.gz as `seed-scan.json`. The release manifest covers that archive. The file maps each
seed name to the digest of the scanned files and the verdict. `refresh_platform_seeds` publishes
a seed only when the digest of its files matches and the verdict is `safe`.
The scan is a candidate gate and an application guard, not a boundary (ADR 0124).
"""
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# The host's pinned hub copy is named in this file (SKILL_HUB_SOURCE, SKILL_HUB_PYTHON).
HUB_ENV = Path('/etc/agent-platform/skill-hub.env')
PYTHON = '/usr/bin/python3.13'


def hub_file(path=HUB_ENV):
    """The ``NAME=value`` settings of the host's skill hub file; empty when it is absent or unreadable."""
    try:
        text = path.read_text()
    except OSError:
        return {}
    values = {}
    for line in text.splitlines():
        name, equals, value = line.strip().removeprefix('export ').partition('=')
        if equals and name.strip().isidentifier():
            values[name.strip()] = value.strip().strip('"\'')
    return values


def hub_roots(environ=None, path=HUB_ENV, fallback_roots=()):
    """The scanner roots to try, in order: SKILL_HUB_ROOT alone when it is set; otherwise the root that
    the host's skill hub file names, followed by ``fallback_roots``."""
    environ = os.environ if environ is None else environ
    if environ.get('SKILL_HUB_ROOT'):
        return [Path(environ['SKILL_HUB_ROOT'])]
    named = hub_file(path)
    roots = [Path(named['SKILL_HUB_ROOT'])] if named.get('SKILL_HUB_ROOT') else []
    if named.get('SKILL_HUB_SOURCE'):
        roots.append(Path(named['SKILL_HUB_SOURCE']).parent)
    return list(dict.fromkeys([*roots, *fallback_roots]))


def hub_python(environ=None, path=HUB_ENV):
    environ = os.environ if environ is None else environ
    return Path(environ.get('SKILL_HUB_PYTHON') or hub_file(path).get('SKILL_HUB_PYTHON') or PYTHON)


def find_hub(environ=None, path=HUB_ENV, fallback_roots=()):
    """``(root, tried)``: the first root that holds the pinned scanner, or None, and each root that was tried."""
    roots = hub_roots(environ, path, fallback_roots=fallback_roots)
    return next((root for root in roots if (root / 'source/tools/skills_hub_search.py').is_file()), None), roots


def hub_config(root=None, home='', environ=None, path=HUB_ENV, fallback_roots=()):
    """The pinned hub on the build host, or None when this host has none."""
    root = find_hub(environ, path, fallback_roots=fallback_roots)[0] if root is None else root
    python = hub_python(environ, path)
    if root is None or not (root / 'source/tools/skills_hub_search.py').is_file() or not python.is_file():
        return None
    return {'python': str(python), 'source': str(root / 'source'), 'packages': str(root / 'packages'), 'home': home}


def missing_hub(environ=None, path=HUB_ENV, fallback_roots=()):
    """The message of a build host with no scanner; a release build stops with it."""
    tried = ', '.join(str(root) for root in hub_roots(environ, path, fallback_roots=fallback_roots))
    return (f'No skill scanner on this build host (tried {tried}, with the Python {hub_python(environ, path)}). '
            f'Set SKILL_HUB_ROOT and SKILL_HUB_PYTHON, or name the hub copy in {path}. '
            'A release with no seed scan publishes no platform skill, so the build stops.')


def scan(seeds, hub):
    """``{name: {'digest', 'verdict'}}``; a seed the scanner refuses has the verdict `refused`."""
    from workspaces.skill_hub import SkillHubRefused
    from workspaces.skill_store import bundle_digest, seed_files
    from workspaces.firecracker import ProviderDenied
    result = {}
    for folder in sorted(path for path in seeds.iterdir() if (path / 'SKILL.md').is_file()):
        files = seed_files(folder)
        try:
            verdict = hub.scan(folder.name, files)['scan_verdict']
        except SkillHubRefused:
            verdict = 'refused'
        except ProviderDenied as exc:
            if type(exc) is not ProviderDenied:
                raise  # The scanner did not answer: no result is better than a wrong one.
            verdict = 'refused'  # The store's bounds refuse this bundle.
        result[folder.name] = {'digest': bundle_digest(files), 'verdict': verdict}
    return result


def main(argv):
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    from workspaces.skill_hub import SkillHub
    with tempfile.TemporaryDirectory(prefix='seed-scan-') as home:
        config = hub_config(home=home)
        if config is None:
            print(missing_hub(), file=sys.stderr)
            return 3
        seeds = scan(Path(argv[0]), SkillHub(config))
    Path(argv[1]).write_text(json.dumps({'schema': 1, 'seeds': seeds}, indent=1, sort_keys=True) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
