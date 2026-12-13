"""Compatibility shim; canonical module lives in ``testing.skill_test_fixtures``."""
import sys

import testing.skill_test_fixtures as _target

sys.modules[__name__] = _target
