"""Check the author sign-off trailer on every contributor commit in a merge request."""
import os
import subprocess
import sys

from ci_merge_request import git, own_change


def check(env, run=git):
    if run('rev-parse', '--is-shallow-repository').strip() != b'false':
        raise ValueError('The sign-off check needs the complete history.')
    pair = own_change(env, run)
    if pair is None:
        raise ValueError('Cannot read the merge request range.')
    base, head = pair
    commits = run('rev-list', f'{base}..{head}').splitlines()
    if not commits:
        raise ValueError('The merge request range contains no commits.')
    format_arg = '--format=%an <%ae>%x00%(trailers:key=Signed-off-by,valueonly,unfold,separator=%x00)'
    for commit in commits:
        author, *signers = run('show', '-s', format_arg, commit).removesuffix(b'\n').split(b'\x00')
        if author not in signers:
            raise ValueError(f'Commit {commit.decode()} needs the author sign-off. Use git commit -s.')


if __name__ == '__main__':
    try:
        check(os.environ)
    except (ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
