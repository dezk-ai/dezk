## What this changes

<!-- Say what the change does and why. Link the issue, for example "Fixes #123". -->

## Tests

<!-- Name the tests that you ran, and the result. -->

## Checks

- [ ] Each commit has a `Signed-off-by` line (`git commit -s`).
- [ ] The change adds no tests net of those it removes, and at most one test module (`python3 scripts/check_test_budget.py`).
- [ ] `python3 scripts/check_open_imports.py` and `python3 scripts/check_open_content.py` pass.
- [ ] The change keeps the security rules in [CONTRIBUTING.md](../CONTRIBUTING.md#security-rules).
