"""Post one agent review on a pull request from a checked review result.

The review job runs the model and writes its JSON reply. This script runs apart from the model, with the
reviewer application's token and no model key: in a separate workflow job, or on the dispatcher host. It reads the reply as untrusted data: it checks the shape,
bounds each text and posts it as a review of the exact head that the review job read.
"""
import base64
import json
import os
import sys
import urllib.request

API = 'https://api.github.com'
SEVERITIES = ('blocker', 'suggestion', 'nit')
MARKER = '<!-- dezk-agent-review-v1 -->'
APPS = ('dezk-claude[bot]', 'dezk-gemini[bot]')
AGENT_AUTHORS = ('dezk-claude[bot]', 'dezk-gemini[bot]', 'dezk-codex[bot]', 'dezk-ai-agent[bot]')
HOLD_LABEL = 'agent::hold'


def call(method, path, token, payload=None):
    request = urllib.request.Request(
        API + path, method=method, data=None if payload is None else json.dumps(payload).encode(),
        headers={'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json',
                 'Content-Type': 'application/json', 'X-GitHub-Api-Version': '2022-11-28'})
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read()
    return json.loads(body) if body else None


def reviews(repo, number, token):
    page = 1
    while True:
        batch = call('GET', f'/repos/{repo}/pulls/{number}/reviews?per_page=100&page={page}', token)
        yield from batch
        if len(batch) < 100:
            return
        page += 1


def text(value, limit):
    if not isinstance(value, str):
        raise ValueError('a text field is not a string')
    return value.replace(MARKER, '').strip()[:limit]


def checked(reply):
    """Return (verdict, summary, findings) or raise ValueError for a reply of another shape."""
    if not isinstance(reply, dict) or reply.get('verdict') not in ('approve', 'block'):
        raise ValueError('the reply has no valid verdict')
    findings = reply.get('findings', [])
    if not isinstance(findings, list) or len(findings) > 30:
        raise ValueError('the findings are not a list of at most 30 items')
    rows = []
    for item in findings:
        if not isinstance(item, dict) or item.get('severity') not in SEVERITIES:
            raise ValueError('a finding has no valid severity')
        line = item.get('line', 0)
        if type(line) is not int or line < 0:
            raise ValueError('a finding has no valid line')
        rows.append((item['severity'], text(item.get('file', ''), 200), line, text(item.get('body', ''), 2000)))
    verdict = 'block' if any(row[0] == 'blocker' for row in rows) else reply['verdict']
    return verdict, text(reply.get('summary', ''), 1000), rows


def body(reviewer, head, verdict, summary, rows):
    lines = [MARKER, f'**Agent review ({reviewer})** of `{head[:12]}`: **{verdict}**', '', summary]
    for severity in SEVERITIES:
        group = [row for row in rows if row[0] == severity]
        if group:
            lines += ['', f'**{severity.capitalize()}**']
            lines += [f'- `{file}{f":{line}" if line else ""}`: {note}' for _, file, line, note in group]
    if not rows:
        lines += ['', 'No findings.']
    text = '\n'.join(lines)
    # GitHub refuses a review body over 65,536 characters.
    return text if len(text) <= 60000 else text[:60000] + '\n\n(The review is cut at 60,000 characters.)'


def should_enable_auto_merge(pull, repo):
    """Return True if an approving agent review should arm squash auto-merge for ``pull``.

    ``agent::hold`` must be added before approval; once auto-merge is enabled, adding the label later does not
    disable it automatically unless another review run occurs.
    """
    if pull.get('draft') or pull.get('auto_merge'):
        return False
    if ((pull.get('head') or {}).get('repo') or {}).get('full_name') != repo:
        return False
    if (pull.get('user') or {}).get('login') not in AGENT_AUTHORS:
        return False
    labels = {(lbl.get('name') or '') for lbl in (pull.get('labels') or [])}
    return HOLD_LABEL not in labels


def enable_auto_merge(node_id, head_sha, token, caller=call):
    """Enable squash auto-merge for ``node_id`` at ``head_sha`` via GitHub GraphQL."""
    response = caller('POST', '/graphql', token, {
        'query': 'mutation($id: ID!, $head: GitObjectID!) { enablePullRequestAutoMerge(input: {pullRequestId: $id, '
                 'expectedHeadOid: $head, mergeMethod: SQUASH}) { pullRequest { number } } }',
        'variables': {'id': node_id, 'head': head_sha},
    })
    if isinstance(response, dict) and response.get('errors'):
        raise ValueError(response['errors'])
    return response


def main():
    token, repo = os.environ['GH_TOKEN'], os.environ['GITHUB_REPOSITORY']
    number, head, reviewer = int(os.environ['PR_NUMBER']), os.environ['PR_HEAD'], os.environ['REVIEWER']
    pull = call('GET', f'/repos/{repo}/pulls/{number}', token)
    if pull['head']['sha'] != head:
        print('The pull request has a newer head; the next run reviews it.')
        return 0
    try:
        verdict, summary, rows = checked(json.loads(base64.b64decode(os.environ['RESULT'])))
    except (ValueError, KeyError, TypeError) as error:
        call('POST', f'/repos/{repo}/issues/{number}/comments', token,
             {'body': f'{MARKER}\nAgent review ({reviewer}) of `{head[:12]}` gave no usable result ({error}). '
                      'A maintainer reviews this change.'})
        return 1
    event = 'APPROVE' if verdict == 'approve' else 'REQUEST_CHANGES'
    call('POST', f'/repos/{repo}/pulls/{number}/reviews', token,
         {'commit_id': head, 'event': event, 'body': body(reviewer, head, verdict, summary, rows)})
    if event == 'APPROVE':
        # A change request of an earlier head blocks the merge until it is dismissed.
        for review in reviews(repo, number, token):
            if (review['state'] == 'CHANGES_REQUESTED' and (review.get('user') or {}).get('login') in APPS
                    and review['commit_id'] != head):
                call('PUT', f'/repos/{repo}/pulls/{number}/reviews/{review["id"]}/dismissals', token,
                     {'message': f'Superseded by the agent review of {head[:12]}.', 'event': 'DISMISS'})
        if should_enable_auto_merge(pull, repo) and pull.get('node_id'):
            try:
                enable_auto_merge(pull['node_id'], head, token)
                print('Enabled auto-merge (squash).')
            except Exception as exc:
                print(f'Could not enable auto-merge automatically: {exc}')
    print(f'Posted {event} for {head[:12]}.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
