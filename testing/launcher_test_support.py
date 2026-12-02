"""Hermetic launcher test inputs; this helper starts no service."""
import os
from unittest.mock import patch


def without_client_environment(test):
    # The launch part ``client_environment`` names the client settings that an extension reads from the
    # environment; this clears them for the test. Without the part there is nothing to clear.
    from workspaces.extensions import launch_part
    part = launch_part('client_environment')
    environment = patch.dict(os.environ, {}, clear=False)
    environment.start()
    test.addCleanup(environment.stop)
    for key in () if part is None else part():
        os.environ.pop(key, None)


def launch_parts(**parts):
    """docs/editions.md (amendment of 2026-11-26): replace the named launch parts ``parts`` (``workspaces.extensions``) for
    the duration of a ``with``; the launch registry still gives every other part. A value of None removes a part,
    as in an edition without it."""
    from workspaces import extensions
    real = extensions.launch_part

    def part(name, environment=None):
        return parts[name] if name in parts else real(name, environment)
    return patch.object(extensions, 'launch_part', part)
