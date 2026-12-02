"""Install one pinned science environment inside an existing workspace project.

Run with the guest's Python, not a host or system package manager.
This is a reproducibility helper, not an execution or network security boundary.
"""
import argparse
import hashlib
import json
import platform
import subprocess
import sys
import venv
from pathlib import Path

GROUPS = ('core', 'mesh', 'training')


def prepare(project, group):
    if group not in GROUPS:
        raise ValueError('Choose core, mesh, or training.')
    if (platform.python_implementation() != 'CPython' or sys.version_info[:2] != (3, 14) or platform.system() != 'Linux'
            or platform.machine() != 'x86_64'):
        raise ValueError('These locks need CPython 3.14 on Linux x86_64; do not use unpinned substitutes.')
    project = Path(project).resolve(strict=True)
    if not project.is_dir():
        raise ValueError('Use an existing workspace project directory.')
    lock = Path(__file__).resolve().with_name(group + '.lock')
    digest = hashlib.sha256(lock.read_bytes()).hexdigest()
    target = project / '.science-env'
    if target.is_symlink() or (target.exists() and not (target / 'pyvenv.cfg').is_file()):
        raise ValueError('The environment path is occupied; choose a fresh project.')
    if not target.exists():
        venv.EnvBuilder(with_pip=True).create(target)
    python = target / 'bin' / 'python'
    # --isolated ignores pip configuration; host-enforced egress and TLS still apply.
    # Every transitive dependency is in each complete lock, so no resolver fetch is needed.
    subprocess.run([str(python), '-I', '-m', 'pip', '--isolated', 'install',
                    '--index-url', 'https://pypi.org/simple', '--only-binary=:all:',
                    '--require-hashes', '--no-deps', '-r', str(lock)], check=True)
    subprocess.run([str(python), '-I', '-m', 'pip', 'check'], check=True)
    result = {'group': group, 'lock_sha256': digest, 'python': str(python)}
    # No success receipt on a refused, interrupted, or partial install.
    (project / ('science-' + group + '.json')).write_text(json.dumps(result, indent=2) + '\n')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--group', choices=GROUPS, default='core')
    args = parser.parse_args()
    try:
        print(json.dumps(prepare(args.project, args.group)))
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, str(error) + '\n')
