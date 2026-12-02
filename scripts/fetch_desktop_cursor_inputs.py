#!/usr/bin/env python3
"""Fetch checksum-pinned official display-stack sources; execute no source code."""
import argparse
import hashlib
import json
from pathlib import Path
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    # The Ubuntu 26.04 image builds a smaller stack (ADR 0231): desktop_stack_2604_sources.json.
    parser.add_argument('--sources', type=Path, default=Path(__file__).with_name('desktop_cursor_sources.json'))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    sources = json.loads(args.sources.read_text())
    for name, item in sources.items():
        target = args.output / item['file']
        if not target.exists():
            with urllib.request.urlopen(item['url'], timeout=120) as source:
                value = source.read(32 * 1024 * 1024 + 1)
            if len(value) > 32 * 1024 * 1024:
                raise ValueError('Source archive exceeds the build limit: ' + name)
            if hashlib.sha256(value).hexdigest() != item['sha256']:
                raise ValueError('Source checksum mismatch: ' + name)
            target.write_bytes(value)
        if hashlib.sha256(target.read_bytes()).hexdigest() != item['sha256']:
            raise ValueError('Existing source checksum mismatch: ' + name)
    print('Verified', len(sources), 'pinned source archives.')


if __name__ == '__main__':
    main()
