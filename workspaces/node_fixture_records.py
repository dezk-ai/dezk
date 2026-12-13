"""Compatibility shim; canonical module lives in ``testing.node_fixture_records``."""
import sys

import testing.node_fixture_records as _target

sys.modules[__name__] = _target
