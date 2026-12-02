# ADR 0217: Zero Net Test Growth

- Status: Accepted on 2026-10-28 by the product owner
- Date: 2026-10-28
- Decision owners: Product owner and CI maintainers

## Scope

This record sets the number of tests that one change can add.
It amends the net-growth rule of the ADR 0214 (not in this repository) new-test budget.
It moves the count check to a job that runs on every merge request pipeline.
It limits who can accept an exception.
It adds the test count to the daily audit of ADR 0216 (not in this repository).

This record does not change the time limits of ADR 0214 for one test, one new module, or all new tests.
It does not delete a test or change a test assertion.
It does not change which tests the merge train selects.
It does not set a target size for the suite; the owner sets that in the direction document.
The test budget is a workflow check, not a tenant security boundary.

## Context

The test functions on `main` grew from 7,284 on 2026-10-13 to 16,999 on 2026-10-28.
ADR 0214 limited one change to 20 tests net of the tests it removes.
`main` had about 90 merges each day, so that limit did not limit the total.
On 2026-10-28 the owner removed about 4,100 test functions under an internal issue.

The scheduled `main` pipeline on 2026-10-28 ran 16,547 tests for 4,224 test-seconds, without the coverage map job.
The SQLite application job ran 13,807 tests in 830 s.
The PostgreSQL TLS, protected, and ordinary groups ran 2,468 tests in 2,732 s.
The migration-history job ran 39 tests in 541 s.
The number of tests and the time of the tests are two different costs.
Each test is code that each agent session reads, keeps, and changes.

The count check ran only in the `changed-module-tests` CI job (not in this repository).
That job does not run for a merge request with the `ci::full` label, so that label skipped the count check.
Any session could add the `ci::test-budget` label and accept its own exception.

## Decision

### No net new tests

A change adds no test functions net of the test functions that it removes.
A change still adds at most one new test module.
Extend or replace an existing test before you add one.
Remove a test that another test already covers, and name that test in the merge request.
A regression test for a bug is not an automatic exception.
It replaces or extends a test of the same behavior, or it uses the exception below.

### The check runs on every merge request pipeline

`.gitlab/new_test_budget.py --growth` (not in this repository) counts the added and removed test functions with the git trees of the change.
In a merged-results or merge-train pipeline it compares the diff base with `CI_MERGE_REQUEST_SOURCE_BRANCH_SHA`, not with the synthetic merge, and the `changed-module-tests` time checks do the same.
So changes on `main` and in earlier train entries do not count for or against the change.
It does not run a test.
The `ci-scope-checks` CI job (not in this repository) runs it on each merge request pipeline, with the `ci::full` label too.
The `changed-module-tests` job keeps the ADR 0214 time checks.

### Exceptions need the owner

The `ci::test-budget` label accepts an exception only when the owner account has approved the merge request.
The check reads the approvals of the merge request from the GitLab API.
It uses the `TEST_BUDGET_READ_TOKEN` CI variable when it exists, and the job token when it does not.
It refuses the exception when it cannot read the approvals.
After the owner approves, retry the failed job.
The merge request says why the exception is necessary.

### A split is not growth

Amendment of 2026-11-19 (owner, decision 3 of the architect report of 2026-11-04).
A change that splits one test function into several, in the same module, with no new assertion and no new fixture work, adds no test in the sense of this record.
The check still counts test functions, so such a merge request takes the `ci::test-budget` label, says "split, no new assertion" and names the split function.
The owner approval of the exception rule stays.
A split that also removes a test that another test covers can stay net zero without the label.

### The architect watches the suite

The daily audit of ADR 0216 reports:

- the tests run and the test-seconds of each job in the latest scheduled `main` pipeline;
- the net new test functions of each merge in the previous 24 hours, with the largest five;
- each merge request that used the `ci::test-budget` label, with its reason;
- the trend against the record of seven days earlier.

Amendment note, 2026-10-29: ADR 0226 (not in this repository) adds the executed tests beside the test functions, a ceiling for each job that the nightly run checks, and a weekly lowering of the ceilings by the architect.

The architect opens issues to merge or remove tests that repeat coverage.
Those issues get `priority::critical`, because they simplify the code base.

## Consequences

The suite cannot grow without an owner decision.
A new feature pays for its tests by replacing, extending, or removing other tests.
Some changes need more work to fit a test into an existing test.
A bug fix can need an owner approval for its regression test.
The `ci::full` label no longer skips the count.
Exceptions become visible in the daily report.

The project does not let the author of a merge request approve it, and it removes approvals when new commits arrive.
Since 2026-10-28, agent sessions open merge requests under their own agent service accounts, not under the owner account, so the owner can approve them and the exception works.
A merge request that the owner account opened cannot use the exception, because its author cannot approve it.
The agent accounts and their `glab` wrapper are an application guard, not a boundary.
Agent sessions run as the owner's operating-system user and could still use the owner's login.
The daily report lists each exception, so a misuse is visible.

## Rejected defaults

- Keep 20 tests for each change.
  About 90 merges each day can add about 1,800 tests in one day.
- Allow five tests for each change.
  This still allows about 450 tests each day.
- A committed total for the whole suite that each change updates.
  Every merge request would edit the same file, and parallel sessions would conflict all the time.
- Let any session add the exception label.
  The label then removes the limit for the session that wants to remove it.
- Report growth only, with no CI check.
  The growth from 2026-10-13 to 2026-10-28 happened with a report-only view.

## Open implementation decisions

- Whether the job token can read merge request approvals on this GitLab version.
  If it cannot, the owner adds a read-only `TEST_BUDGET_READ_TOKEN` variable.
- Agent sessions got their own GitLab accounts on 2026-10-28.
  ADR 0216 phase 2 needs the same change.
- The owner account name is a constant in `.gitlab/new_test_budget.py`.

## Required behavioral tests

- A change that adds one test function and removes none fails `new_test_budget.py --growth`.
- A change that replaces one test function with another passes it.
- A change with the `ci::test-budget` label and no owner approval fails, and passes after the owner approval.
- An approval check that cannot reach GitLab, or that gets no merge request number, refuses the exception.
- The `ci-scope-checks` gate runs the growth check after the CI unit tests, and a failure stops the later commands.
