#!/usr/bin/env python3
"""Verify the prepared guardian's packet helper with the publisher's PATH.

This disposable network namespace contains no guest and no external interface.
It does not qualify the desktop lifecycle or production network isolation.
"""
import json
import os
import subprocess
from uuid import uuid4

from workspaces.browser_network import nft, namespace


def run():
    if os.geteuid() != 0:
        raise RuntimeError('Trusted host invocation required.')
    state = {'owner': {'workspace': str(uuid4())}, 'generation': 1}
    name = namespace(state)
    previous = os.environ.get('PATH')
    os.environ['PATH'] = '/usr/bin:/bin'
    report = {}
    subprocess.run(['/usr/sbin/ip', 'netns', 'add', name], check=True)
    try:
        old = subprocess.run(['/usr/sbin/ip', 'netns', 'exec', name, 'nft', '--version'], capture_output=True)
        report['old_path_lookup_failed'] = old.returncode != 0
        assert report['old_path_lookup_failed']
        nft(state, 'add table inet preparation_probe\n')
        checked = subprocess.run(['/usr/sbin/ip', 'netns', 'exec', name, '/usr/sbin/nft',
                                  'list', 'table', 'inet', 'preparation_probe'], check=True, capture_output=True)
        report['explicit_path_packet_operation_passed'] = b'preparation_probe' in checked.stdout
        assert report['explicit_path_packet_operation_passed']
    finally:
        subprocess.run(['/usr/sbin/ip', 'netns', 'del', name], check=True)
        report['namespace_removed'] = True
        if previous is None:
            os.environ.pop('PATH', None)
        else:
            os.environ['PATH'] = previous
    print(json.dumps(report, sort_keys=True))


if __name__ == '__main__':
    run()
