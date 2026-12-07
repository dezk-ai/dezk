# Contributing to Dezk Community Edition

Thank you for helping.
This guide says how to propose a change and what a change must have.

## Before you start

- Read [the architecture](docs/community-architecture.md) and the decision records that it names.

- For a bug, open an issue with the steps that show it, what you expected and what happened.
- For a new feature or a change of behaviour, open an issue first, so that we can agree on the design before you write code.
- Report a security problem privately, as [SECURITY.md](SECURITY.md) says. Do not open a public issue for it.

## Sign off each commit

Each commit needs a Developer Certificate of Origin sign-off (https://developercertificate.org/).
It says that you wrote the change, or that you have the right to submit it under the project's licence.
Add it with `git commit -s`, which adds a line such as:

```
Signed-off-by: Your Name <you@example.com>
```

A pull request with a commit that has no sign-off cannot merge.
The project does not ask for a contributor licence agreement.

## Make the change

- Work on a branch, and open a pull request into `main`.
- Keep a pull request small and about one thing.
- Put a test for the change in the existing test module of the code that you change.
  A change adds no tests net of those it removes, and at most one test module; extend or replace an existing test.
  Each new test must take less than 2 seconds.
  CI checks both rules on each pull request: `scripts/check_test_budget.py --growth` counts the tests, and `scripts/check_test_budget.py test-logs` reads their durations ([the Community workflow](.github/workflows/community.yml)).
- Run the tests of the modules that you change before you push. CI runs the full suite before merge.
- Keep the open edition free of commercial code: `python3 scripts/check_open_imports.py` and `python3 scripts/check_open_content.py` must pass.
- Write documentation in short, plain sentences.

## Security rules

Some design rules hold for every change, and a review checks them.
They state what the code must do; they are not a security guarantee, and no external review has tested them:

- A tenant, member or run identity comes from a trusted adapter. A model or a client never supplies it.
- Missing, invalid or conflicting identity fails closed. An object of another tenant appears not to exist.
- A member's computer has no access to the host file system or to another member's state.
- Network access from a computer goes through the host-enforced network rules.
- Do not call an application check a security boundary. Name what each control is.

## Review

A maintainer approves GitHub Actions runs from outside contributors.
A maintainer reviews the exact commit before it merges.
After the review, a maintainer can also run the checks of the commercial edition on the change.
The maintainer tells you what failed.

## How we triage

A maintainer reads each new issue and pull request.
We aim to give a first answer within 5 business days.

- A new issue gets the label `needs-triage`. The maintainer removes it when the issue has a type and an area.
- `needs-info` means that we need more data from you. We close an issue that waits for data for 30 days. To open it again, add the data in a comment, and a maintainer opens it.
- `area/install`, `area/models`, `area/agents` and `area/admin` name the part of Dezk that the issue is about.
- `good first issue` marks a small, clear change for a new contributor. `help wanted` marks a change that we would accept and do not plan to make soon.
- `duplicate`, `invalid` and `wontfix` close an issue, with a comment that gives the reason.
- A security problem that arrives as a public issue: the maintainer hides its details and moves it to the private process of [SECURITY.md](SECURITY.md).
