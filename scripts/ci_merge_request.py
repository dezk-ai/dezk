"""Read the contributor commit range from GitLab merge request metadata."""
import os
from pathlib import Path
import re
import subprocess


SHA = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')


def git(*args):
    """A git command on the checkout. A CI job that runs as root over a checkout that another user owns trusts
    this one checkout, for this command only."""
    command = ['git']
    project = os.environ.get('CI_PROJECT_DIR')
    if project and Path(project).resolve() == Path.cwd().resolve():
        command += ['-c', f'safe.directory={Path.cwd().resolve()}']
    return subprocess.check_output([*command, *args], stderr=subprocess.PIPE)


def own_change(env, run=git):
    """Return the verified diff base and contributor head, or None if either is unavailable."""
    if env.get('CI_PIPELINE_SOURCE') != 'merge_request_event':
        return None
    base = env.get('CI_MERGE_REQUEST_DIFF_BASE_SHA', '')
    event = env.get('CI_MERGE_REQUEST_EVENT_TYPE')
    if event == 'detached':
        head = env.get('CI_COMMIT_SHA', '')
    elif event in ('merged_result', 'merge_train'):
        head = env.get('CI_MERGE_REQUEST_SOURCE_BRANCH_SHA', '')
    else:
        return None
    if not all(SHA.fullmatch(value) for value in (base, head)):
        return None
    try:
        if any(run('cat-file', '-t', value) != b'commit\n' for value in (base, head)):
            return None
        run('merge-base', '--is-ancestor', base, head)
    except subprocess.CalledProcessError:
        return None
    return base, head
