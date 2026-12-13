"""Compatibility shim; canonical module lives in ``workspaces.service_identities``."""
import sys

import workspaces.service_identities as _target

sys.modules[__name__] = _target
