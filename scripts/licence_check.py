#!/usr/bin/env python3
"""Refuse a third-party package whose licence is not on the approved list (docs/editions.md decision 6).

The release build runs this check on the packages that a release ships:

- the Python wheels of the release environment and of the free-threaded content environment;
- the guest Hermes runtime packages that ``guest/hermes/runtime-0.22.5/licenses.json`` records;
- the npm packages of the frontend that are not development packages, read from ``node_modules``
  after ``npm ci`` and before the build removes it.

``scripts/licence_approved.json`` is the one approved list. Both repositories of docs/editions.md read it.
A package passes when its licence expression is permissive: each ``AND`` part has at least one ``OR``
choice in ``permissive``. A package that is not permissive passes only when ``packages`` names it with the
exact licence that it declares, so a changed licence fails again. A package with no licence fails unless
``packages`` names it with an empty licence after a read of its licence file.

This is a release build check of declared package metadata. It is not legal advice, and it does not read
the licence files of a package.

    python3 scripts/licence_check.py [--wheels DIR]... [--hermes FILE] [--npm FRONTEND_DIR]
"""
import argparse
import json
from pathlib import Path
import re
import sys
import zipfile
from email.parser import HeaderParser

APPROVED = Path(__file__).with_name('licence_approved.json')
# Trove classifiers and free-text licence names that packages declare in place of an SPDX expression.
NAMES = {
    'mit license': 'MIT', 'mit': 'MIT', 'mit-cmu': 'MIT-CMU',
    'bsd license': 'BSD-3-Clause', 'bsd': 'BSD-3-Clause', 'new bsd': 'BSD-3-Clause',
    'new bsd license': 'BSD-3-Clause', '3-clause bsd license': 'BSD-3-Clause', 'bsd-3-clause license': 'BSD-3-Clause',
    'apache software license': 'Apache-2.0', 'apache license 2.0': 'Apache-2.0', 'apache 2.0': 'Apache-2.0',
    'apache-2.0 license': 'Apache-2.0', 'apache license, version 2.0': 'Apache-2.0', 'apache 2': 'Apache-2.0',
    'python software foundation license': 'PSF-2.0', 'psf': 'PSF-2.0', 'psfl': 'PSF-2.0',
    'isc license (iscl)': 'ISC', 'isc license': 'ISC',
    'mozilla public license 2.0 (mpl 2.0)': 'MPL-2.0',
    'gnu lesser general public license v3 (lgplv3)': 'LGPL-3.0-only',
    'the unlicense (unlicense)': 'Unlicense', 'zlib/libpng license': 'Zlib',
    'dual license': 'Apache-2.0 OR BSD-3-Clause',
}


def fail(message):
    raise SystemExit(message)


def normalized(text):
    """An SPDX-like expression for a declared licence, or '' for none."""
    text = (text or '').strip()
    if not text or text.upper() in ('UNKNOWN', 'NONE', 'UNLICENSED'):
        return ''
    if '::' in text:  # A trove classifier, such as 'OSI Approved :: MIT License'.
        return ' AND '.join(dict.fromkeys(normalized(part.split('::')[-1]) for part in text.split(' AND ')))
    return NAMES.get(text.lower(), text)


def permitted(expression, permissive):
    """Whether each AND part of `expression` has a permissive OR choice."""
    parts = re.split(r'\s+AND\s+', expression.replace('(', ' ').replace(')', ' ').strip())
    return all(any(choice.strip() in permissive for choice in re.split(r'\s+OR\s+', part)) for part in parts)


def wheel_licence(path):
    """The licence that a wheel's METADATA declares: its expression, its licence classifiers, or its field."""
    with zipfile.ZipFile(path) as wheel:
        name = next((item for item in wheel.namelist()
                     if item.count('/') == 1 and item.endswith('.dist-info/METADATA')), None)
        if name is None:
            fail(f'{path.name} has no METADATA.')
        metadata = HeaderParser().parsestr(wheel.read(name).decode('utf-8', 'replace'))
    if metadata.get('License-Expression'):
        return metadata['Name'], normalized(metadata['License-Expression'])
    classifiers = [normalized(item) for item in metadata.get_all('Classifier') or []
                   if item.startswith('License ::') and item.split('::')[-1].strip() != 'OSI Approved']
    if classifiers:
        return metadata['Name'], ' AND '.join(dict.fromkeys(classifiers))  # Each classifier applies.
    return metadata['Name'], normalized((metadata.get('License') or '').splitlines()[0] if metadata.get('License') else '')


def hermes_licences(path):
    for package in json.loads(Path(path).read_text())['packages']:
        yield package['name'], normalized(package.get('license_expression') or package.get('declared_license')
                                          or ' AND '.join(package.get('license_classifiers') or []))


def npm_licences(frontend):
    """The shipped npm packages: every lockfile package that is not a development package."""
    frontend = Path(frontend)
    for key, entry in json.loads((frontend / 'package-lock.json').read_text())['packages'].items():
        if not key or entry.get('dev') or entry.get('devOptional'):
            continue
        manifest = frontend / key / 'package.json'
        if not manifest.is_file():
            if entry.get('optional'):
                continue  # An optional package of another platform is not installed and does not ship.
            fail(f'{key} is in the lockfile but not installed; run npm ci first.')
        data = json.loads(manifest.read_text())
        licence = data.get('license')
        if isinstance(licence, dict):
            licence = licence.get('type')
        if licence is None and isinstance(data.get('licenses'), list):
            licence = ' OR '.join(item.get('type', '') for item in data['licenses'])
        yield 'npm:' + key.split('node_modules/')[-1], normalized(licence)


def refused(packages, approved=None, own=()):
    """The packages that the approved list does not permit, as sorted messages. ``own`` adds the names of the
    project wheels of the build (docs/editions.md decision 9) to the ``own`` list of the approved file."""
    approved = approved or json.loads(APPROVED.read_text())
    permissive, named, own = set(approved['permissive']), approved['packages'], set(approved['own']) | set(own)
    problems = set()
    for name, licence in packages:
        if name in own or (licence and permitted(licence, permissive)):
            continue
        if name in named and named[name]['declared'] == licence:
            continue  # Reviewed by name, including a package whose metadata declares no licence.
        problems.add(f'{name}: {licence or "no licence"}')
    return sorted(problems)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--wheels', type=Path, action='append', default=[])
    parser.add_argument('--hermes', type=Path)
    parser.add_argument('--npm', type=Path)
    args = parser.parse_args(argv)
    packages = [wheel_licence(path) for directory in args.wheels for path in sorted(directory.glob('*.whl'))]
    if args.hermes:
        packages += list(hermes_licences(args.hermes))
    if args.npm:
        packages += list(npm_licences(args.npm))
    problems = refused(packages)
    if problems:
        fail('A shipped package has a licence that scripts/licence_approved.json does not permit:\n  '
             + '\n  '.join(problems))
    print(f'{len(packages)} package licences checked.')


if __name__ == '__main__':
    main()
