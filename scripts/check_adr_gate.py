#!/usr/bin/env python3
"""ADR 0311 section 4: require maintainer approval for added, removed, renamed, or Status-changed decision records.

Reads the pull request diff and GitHub reviews so routine edits to accepted decision records
require only the cross-vendor agent review, while adding, removing, renaming, or changing a
record's ``- Status:`` line still requires approval from a human maintainer.
"""
import json
import os
import re
import subprocess
import sys
import urllib.request

API = 'https://api.github.com'
ADR = re.compile(r'^docs/adr/\d{4}-[^/]+\.md$')
STATUS = re.compile(r'^- Status:.*$', re.MULTILINE)
MAINTAINER_ASSOCIATIONS = frozenset({'OWNER', 'MEMBER'})


def call(method, path, token):
    request = urllib.request.Request(
        API + path,
        method=method,
        headers={
            'Authorization': f'Bearer {token}',
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28',
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read()
    return json.loads(body) if body else None


def fetch_reviews(repo, number, token, caller=call):
    page = 1
    while True:
        batch = caller('GET', f'/repos/{repo}/pulls/{number}/reviews?per_page=100&page={page}', token)
        yield from batch
        if len(batch) < 100:
            return
        page += 1


def adr_reasons(changes):
    """Return reasons a maintainer must approve decision-record changes.

    ``changes`` is an iterable of ``(old_path, path, old_text, new_text)``; ``None`` means absent.
    """
    reasons = []
    for old_path, path, old_text, new_text in changes:
        if not (ADR.match(path) or ADR.match(old_path)):
            continue
        if old_path != path:
            reasons.append(f'{old_path} is renamed to {path}.')
        elif old_text is None:
            reasons.append(f'{path} is a new decision record.')
        elif new_text is None:
            reasons.append(f'{path} is removed.')
        elif STATUS.findall(old_text) != STATUS.findall(new_text):
            reasons.append(f'{path} changes its Status line.')
    return reasons


def maintainer_approved(reviews, head_sha):
    """Return True if a human maintainer holds an active APPROVED review on ``head_sha``."""
    latest = {}
    ordered = sorted(reviews, key=lambda r: (r.get('submitted_at') or '', r.get('id') or 0))
    for review in ordered:
        if review.get('commit_id') != head_sha:
            continue
        user = review.get('user') or {}
        if user.get('type') != 'User':
            continue
        if review.get('author_association') not in MAINTAINER_ASSOCIATIONS:
            continue
        login = user.get('login')
        state = review.get('state')
        if login and state in ('APPROVED', 'CHANGES_REQUESTED', 'DISMISSED'):
            latest[login] = state
    return (
        any(state == 'APPROVED' for state in latest.values())
        and not any(state == 'CHANGES_REQUESTED' for state in latest.values())
    )


def _git(args, cwd=None):
    return subprocess.check_output(['git', *args], cwd=cwd, text=True)


def _git_show(rev, path, cwd=None):
    return _git(['show', f'{rev}:{path}'], cwd=cwd)


def git_changes(base_sha, head_sha, cwd=None):
    """Return ``(old_path, path, old_text, new_text)`` entries for ADR files changed on ``head_sha``."""
    merge_base = _git(['merge-base', base_sha, head_sha], cwd=cwd).strip()
    raw = _git(['diff', '--name-status', '-M', '--no-ext-diff', '-z', merge_base, head_sha], cwd=cwd)
    tokens = raw.split('\0')
    changes = []
    idx = 0
    while idx < len(tokens) and tokens[idx]:
        status = tokens[idx]
        idx += 1
        code = status[0]
        if code in ('R', 'C'):
            old_path, new_path = tokens[idx], tokens[idx + 1]
            idx += 2
        else:
            old_path = new_path = tokens[idx]
            idx += 1
        if not (ADR.match(new_path) or ADR.match(old_path)):
            continue
        if code == 'A':
            changes.append((new_path, new_path, None, ''))
        elif code == 'C':
            changes.append((new_path, new_path, None, ''))
        elif code == 'D':
            changes.append((old_path, old_path, '', None))
        elif code == 'R':
            changes.append((old_path, new_path, '', ''))
        else:
            changes.append((old_path, new_path, _git_show(merge_base, old_path, cwd=cwd),
                            _git_show(head_sha, new_path, cwd=cwd)))
    return changes


def main():
    base_sha = os.environ['PR_BASE']
    head_sha = os.environ['PR_HEAD']
    reasons = adr_reasons(git_changes(base_sha, head_sha))
    if not reasons:
        print('Decision record gate: no added, removed, renamed, or Status-changed decision records.')
        return 0
    repo = os.environ['GITHUB_REPOSITORY']
    number = int(os.environ['PR_NUMBER'])
    token = os.environ['GH_TOKEN']
    if maintainer_approved(fetch_reviews(repo, number, token), head_sha):
        print('Decision record gate: maintainer approval present for decision record change.')
        return 0
    for reason in reasons:
        print(reason)
    print('Approval from a maintainer in @dezk-ai/maintainers is required for this decision record change.')
    return 1


if __name__ == '__main__':
    sys.exit(main())
