"""Operator, fixture and qualification scripts.

This file makes scripts a package so test discovery finds scripts/test_*.py; before 2026-10-20 CI
discovered none of them. Scripts still run directly as files.
"""
from pathlib import Path

# Browser checks named test_*.py: they drive Chrome when imported and hold no unit tests.
# Run each one directly with Python; discovery must not import them.
BROWSER_CHECKS = frozenset({'test_chat_client', 'test_desktop_client'})


def load_tests(loader, tests, pattern):
    for path in sorted(Path(__file__).parent.glob(pattern or 'test*.py')):
        if path.stem not in BROWSER_CHECKS:
            tests.addTests(loader.loadTestsFromName(f'{__name__}.{path.stem}'))
    return tests
