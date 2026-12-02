"""Hermes's bundled security-guidance warnings on local file writes.

The plugin appends a warning to a ``write_file`` or ``patch`` result whose
content matches a known dangerous pattern, and the file is still written.
It is advice to the model, not a guard: a bot can ignore it, and a write
through ``terminal`` or ``execute_code`` is never scanned.

Plugin discovery stays off (``HERMES_SAFE_MODE``), because it would read the
workspace-writable ``HERMES_HOME`` and package store. This loads the one
bundled plugin from the image's Hermes tree and registers only its
result hook, so its opt-in block mode cannot be enabled.
"""

import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace


PLUGIN = "security-guidance"
MODULE = "agent_platform_security_guidance"
HOOK = "transform_tool_result"


def load_bundled(directory):
    """Import the plugin package from ``directory`` under a private name."""
    directory = Path(directory)
    spec = importlib.util.spec_from_file_location(
        MODULE, directory / "__init__.py", submodule_search_locations=[str(directory)])
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Hermes bundled plugin {PLUGIN} is unavailable.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[MODULE] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        forget()
        raise
    return module


def forget():
    """Drop the private package and its submodules from the import cache."""
    for name in [name for name in sys.modules if name == MODULE or name.startswith(MODULE + ".")]:
        sys.modules.pop(name, None)


def result_hook(module):
    """The plugin's result callback, captured from its own ``register``.

    Its ``pre_tool_call`` callback is dropped; it acts only in block mode.
    """
    hooks = {}
    module.register(SimpleNamespace(register_hook=lambda name, callback: hooks.setdefault(name, callback)))
    if not callable(hooks.get(HOOK)):
        raise RuntimeError(f"Hermes bundled plugin {PLUGIN} registers no {HOOK} hook.")
    return hooks[HOOK]


def install_security_guidance():
    from hermes_cli.plugins import get_bundled_plugins_dir, get_plugin_manager

    manager = get_plugin_manager()
    callbacks = manager._hooks.setdefault(HOOK, [])
    installed = [callback for callback in callbacks if getattr(callback, "__module__", None) == MODULE]
    if installed:
        return installed[0]
    callback = result_hook(load_bundled(get_bundled_plugins_dir() / PLUGIN))
    callbacks.append(callback)
    return callback
