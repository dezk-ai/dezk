"""Compatibility shim; canonical module lives in ``testing.membership_test_fixtures``."""
import sys

import testing.membership_test_fixtures as _target

sys.modules[__name__] = _target
