## What this changes

<!-- Say what the change does and why. Link the issue, for example "Fixes #123". -->

## Tests

<!-- Name the tests that you ran, and the result. -->

## Checks

- [ ] Each commit has a `Signed-off-by` line (`git commit -s`).
- [ ] The change adds no tests net of those it removes, and at most one test module. CI checks this with `scripts/check_test_budget.py` in [the Community workflow](https://github.com/dezk-ai/dezk/blob/main/.github/workflows/community.yml).
- [ ] `python3 scripts/check_open_imports.py` and `python3 scripts/check_open_content.py` pass.
- [ ] The change keeps the security rules in [CONTRIBUTING.md](https://github.com/dezk-ai/dezk/blob/main/CONTRIBUTING.md#security-rules).
