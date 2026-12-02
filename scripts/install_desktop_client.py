#!/usr/bin/env python3
"""Fetch the pinned noVNC public client, retaining its upstream license."""
import argparse
import hashlib
from pathlib import Path
import tarfile
import urllib.request

VERSION = '1.7.0'
SHA256 = 'b1003a11b6e6e8d8f7f5e5586daae7f8ca651d8aee0aa155ff9ac841c48f52c6'
# github.com/novnc/noVNC/archive/... only redirects here; on 2026-11-08 it answered 504 while this answered.
URL = f'https://codeload.github.com/novnc/noVNC/tar.gz/refs/tags/v{VERSION}'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('.artifacts/desktop-client'))
    root = parser.parse_args().root
    root.mkdir(parents=True, exist_ok=True)
    archive = root / f'novnc-{VERSION}.tar.gz'
    if not archive.exists():
        with urllib.request.urlopen(URL, timeout=30) as response:
            data = response.read(16 * 1024 * 1024 + 1)
        if len(data) > 16 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != SHA256:
            raise ValueError('Client archive verification failed.')
        archive.write_bytes(data)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise ValueError('Client archive verification failed.')
    with tarfile.open(archive) as source:
        source.extractall(root, filter='data')
    print(f'noVNC {VERSION} verified and extracted beneath {root}.')


if __name__ == '__main__':
    main()
