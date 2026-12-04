#!/usr/bin/env python3
"""ADR 0214 and ADR 0217: the test budget of a merge request, from the standard GitLab merge request variables.

    python3 scripts/check_test_budget.py --growth
    python3 scripts/check_test_budget.py LOG_DIRECTORY

With --growth the check counts tests and needs no test run: a change adds no tests net of the tests that it
removes, and at most one new test module (ADR 0217).
With LOG_DIRECTORY the check also reads the per-test durations that ``manage.py test --durations 0`` wrote in
the ``*.log`` files of the folder. A new test over NEW_TEST_SECONDS, a new test module over NEW_MODULE_SECONDS,
or new tests over NEW_TOTAL_SECONDS in total fail (ADR 0214). A new test that the run did not measure does not fail.
A test that the change removes from one module and adds to another, with the same class and name, moved: it is not
a new test for the time budgets.
The change is ``CI_MERGE_REQUEST_DIFF_BASE_SHA`` to ``CI_MERGE_REQUEST_SOURCE_BRANCH_SHA`` in a merged results
or merge train pipeline, or to ``CI_COMMIT_SHA`` in an ordinary merge request pipeline.
A merge request pipeline fails if the check cannot read the range.
Outside a merge request pipeline the check reports that it skipped the comparison.
The ``ci::test-budget`` label accepts an exception only when a user that ``TEST_BUDGET_APPROVERS`` names (a
CI/CD variable of user names, with commas between them) approved the merge request. The check reads the
approvals from the GitLab API with ``TEST_BUDGET_READ_TOKEN`` when it is set, and else with no credentials,
which a public project permits. Any doubt is no approval.
Put a new test in the existing module for the code under test, and make a slow test fast before it merges.
A test module is a ``test_*.py`` file outside a hidden folder and outside ``migrations``.
The budget is a workflow check, not a security boundary.
"""
import ast
import collections
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import urllib.error
import urllib.request

from ci_merge_request import git, own_change

NEW_TEST_SECONDS = 2.0
NEW_MODULE_SECONDS = 15.0
NEW_TOTAL_SECONDS = 30.0
NET_NEW_TESTS = 0
NEW_MODULES = 1
LABEL = 'ci::test-budget'
DURATION = re.compile(r'^\s*([\d.]+)s\s+(\S+)\s+\(([\w.]+)\)\s*$')


def module_name(path):
    """The dotted module name of a test module path, or None for another path."""
    p = PurePosixPath(path)
    if (p.suffix != '.py' or not p.name.startswith('test_') or 'migrations' in p.parts
            or any(part.startswith('.') for part in p.parts)):
        return None
    return '.'.join(p.with_suffix('').parts)


def test_names(source):
    """Class-qualified test names per source, or None when it does not parse."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    names = set()

    def collect(node, classes=()):
        if isinstance(node, ast.ClassDef):
            classes = (*classes, node.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith('test'):
            names.add('.'.join((*classes, node.name)))
        for child in ast.iter_child_nodes(node):
            collect(child, classes)

    collect(tree)
    return names


def changed_paths(base, head, statuses, run):
    fields = run('diff', '--name-status', f'--diff-filter={statuses}', '-z', base, head).split(b'\0')
    for index in range(0, len(fields) - 1, 2):
        yield fields[index].decode('ascii'), os.fsdecode(fields[index + 1])


def added_tests(pair, run=git, name_of=module_name):
    """{module: (new module?, {test names added})} for the changed test modules."""
    base, head = pair
    added = {}
    for status, path in changed_paths(base, head, 'AM', run):
        name = name_of(path)
        if not name or not Path(path).name.startswith('test_'):
            continue
        after = test_names(run('show', f'{head}:{path}').decode(errors='replace'))
        new_module = status == 'A'
        before = set() if new_module else test_names(run('show', f'{base}:{path}').decode(errors='replace'))
        if after is None:
            continue
        names = after - (before or set())
        if names:
            added[name] = (new_module, names)
    return added


def removed_test_names(pair, run=git, name_of=module_name):
    """Class-qualified test names that the change deletes, from modified and deleted test modules, with repeats."""
    base, head = pair
    removed = []
    for status, path in changed_paths(base, head, 'MD', run):
        if not name_of(path) or not Path(path).name.startswith('test_'):
            continue
        before = test_names(run('show', f'{base}:{path}').decode(errors='replace')) or set()
        after = set() if status == 'D' else test_names(run('show', f'{head}:{path}').decode(errors='replace'))
        removed += sorted(before - (after or set()))
    return removed


def removed_tests(pair, run=git, name_of=module_name):
    """The number of tests that the change deletes, from modified and deleted test modules."""
    return len(removed_test_names(pair, run, name_of))


def growth(added, removed):
    """Failure lines for a change that adds too many tests or test modules."""
    failures = []
    count = sum(len(names) for _new, names in added.values()) - removed
    modules = sum(1 for new, _names in added.values() if new)
    if count > NET_NEW_TESTS:
        failures.append(f'the change adds {count} tests net, over the {NET_NEW_TESTS}-test limit')
    if modules > NEW_MODULES:
        failures.append(f'the change adds {modules} test modules, over the limit of {NEW_MODULES}')
    return failures


def durations(log_dir):
    """{full dotted test ID: seconds} from the runner's --durations=0 output."""
    found = {}
    for log in sorted(Path(log_dir).glob('*.log')):
        for line in log.read_text(errors='replace').splitlines():
            match = DURATION.match(line)
            if match:
                test_id = match.group(3)
                found[test_id] = found.get(test_id, 0.0) + float(match.group(1))
    return found


def check(added, measured, moved=frozenset()):
    """Failure lines and a summary for the measured new tests; a name in ``moved`` is a moved test, not a new one."""
    failures, total, unmeasured = [], 0.0, 0
    per_module = collections.Counter()
    for module, (new_module, names) in sorted(added.items()):
        for name in sorted(names - set(moved)):
            seconds = measured.get(f'{module}.{name}')
            if seconds is None:
                unmeasured += 1
                continue
            total += seconds
            per_module[module] += seconds
            if seconds > NEW_TEST_SECONDS:
                failures.append(f'{module} {name}: {seconds:.2f}s is over the {NEW_TEST_SECONDS:.0f}s new-test budget')
        if new_module and per_module[module] > NEW_MODULE_SECONDS:
            failures.append(f'{module}: new module takes {per_module[module]:.1f}s, over {NEW_MODULE_SECONDS:.0f}s')
    if total > NEW_TOTAL_SECONDS:
        failures.append(f'new tests take {total:.1f}s in total, over the {NEW_TOTAL_SECONDS:.0f}s budget')
    count = sum(len(names - set(moved)) for _new, names in added.values())
    modules = sum(1 for new, _names in added.values() if new)
    carried = sum(len(names & set(moved)) for _new, names in added.values())
    summary = (f'Test budget: {count} new tests ({modules} in new modules), {total:.1f}s measured, '
               f'{unmeasured} not run by this job, {carried} moved.')
    return failures, summary


def approved_by(env, approvers, opener=urllib.request.urlopen, job_token=False):
    """Whether one of ``approvers`` approved this merge request; any doubt is False. With ``job_token`` and no
    TEST_BUDGET_READ_TOKEN the request carries the CI job token."""
    try:
        project = env.get('CI_MERGE_REQUEST_PROJECT_ID') or env['CI_PROJECT_ID']
        url = (f"{env['CI_API_V4_URL']}/projects/{int(project)}"
               f"/merge_requests/{int(env['CI_MERGE_REQUEST_IID'])}/approvals")
    except (KeyError, ValueError):
        return False
    token = env.get('TEST_BUDGET_READ_TOKEN')
    headers = {'PRIVATE-TOKEN': token} if token else {'JOB-TOKEN': env.get('CI_JOB_TOKEN', '')} if job_token else {}
    try:
        with opener(urllib.request.Request(url, headers=headers), timeout=30) as response:
            approvals = json.load(response)
    except (OSError, ValueError, urllib.error.URLError):
        return False
    return any(entry.get('user', {}).get('username') in approvers for entry in approvals.get('approved_by') or ())


def evaluate(argv, env, pair, approved, approvers_text, run=git, name_of=module_name):
    """The exit status of one budget run of the change ``pair``; prints its lines."""
    if pair is None:
        if env.get('CI_PIPELINE_SOURCE') == 'merge_request_event':
            print('Test budget: cannot read the merge request range. Fetch the full history (GIT_DEPTH=0) '
                  'and verify the diff base and source commit. For a detached pipeline, check out CI_COMMIT_SHA.',
                  file=sys.stderr)
            return 1
        print('Test budget: comparison unavailable; not checked.')
        return 0
    added = added_tests(pair, run, name_of)
    if argv[1] == '--growth':
        removed = removed_tests(pair, run, name_of)
        failures = growth(added, removed)
        print(f'Test budget: {sum(len(names) for _new, names in added.values())} tests added, {removed} removed.')
    else:
        removed = removed_test_names(pair, run, name_of)
        failures, summary = check(added, durations(argv[1]), set(removed))
        failures += growth(added, len(removed))
        print(summary)
    if not failures:
        return 0
    for failure in failures:
        print(f'Test budget: {failure}')
    if re.search(rf'(^|,){re.escape(LABEL)}(,|$)', env.get('CI_MERGE_REQUEST_LABELS', '')):
        if approved(env):
            print(f'Test budget: the {LABEL} label and the approval of {approvers_text} accept this exception.')
            return 0
        print(f'Test budget: the {LABEL} label needs an approval from {approvers_text} (ADR 0217); '
              'retry this job after the approval.')
        return 1
    print('Make the new tests faster, extend or replace an existing test instead of adding one, '
          'or remove a test that another test already covers. See ADR 0214 and ADR 0217.')
    return 1


def approvers_of(env):
    return frozenset(name.strip() for name in env.get('TEST_BUDGET_APPROVERS', '').split(',') if name.strip())


def main(argv=sys.argv, env=os.environ, approved=None):
    if len(argv) != 2:
        raise SystemExit('usage: check_test_budget.py --growth | <test log directory>')
    approvers = approvers_of(env)
    if approved is None:
        def approved(env):
            return bool(approvers) and approved_by(env, approvers)
    pair = own_change(env)
    return evaluate(argv, env, pair, approved,
                    ', '.join(sorted(approvers)) or 'a user that TEST_BUDGET_APPROVERS names')


if __name__ == '__main__':
    raise SystemExit(main())
