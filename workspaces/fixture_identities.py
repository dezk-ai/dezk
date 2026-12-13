"""Compatibility shim; canonical module lives in ``testing.fixture_identities``."""
import sys

import testing.fixture_identities as _target

sys.modules[__name__] = _target
