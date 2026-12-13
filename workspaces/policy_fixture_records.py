"""Compatibility shim; canonical module lives in ``testing.policy_fixture_records``."""
import sys

import testing.policy_fixture_records as _target

sys.modules[__name__] = _target
