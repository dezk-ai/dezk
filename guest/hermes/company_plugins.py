"""Company plugins the host offered for this turn (ADR 0096).

The host sends each plugin's files after the turn frame. They are written to
a turn-private directory outside ``HERMES_HOME`` and loaded one by one through
Hermes's own loader, with discovery still off. A plugin is kept only when its
recorded registrations are exactly the declared tools (by name and parameter
schema) and a subset of the declared hooks; anything else unloads it and its
tools stay undeclared. Every company plugin is unloaded when the agent closes.

ADR 0300: several turns can run at once in one runner. A turn that is offered a plugin
that another turn has loaded, with the same files, uses the loaded plugin; the last turn
that uses a plugin unloads it. A different revision under a loaded name is refused.

A plugin runs with the worker's authority and is not isolated from other bots
in the workspace. The digest check and the surface comparison are
compatibility guards, not a boundary.
"""

import hashlib
import json
import shutil
import sys
import tempfile
import threading
from pathlib import Path

ALLOWED_KINDS = frozenset({"tool", "hook", "tool_override_policy"})


def _write(root, name, files):
    directory = root / name
    for relative, text in files.items():
        target = (directory / relative).resolve()
        if not str(target).startswith(str(directory.resolve()) + "/"):
            raise ValueError("A plugin file leaves its directory.")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return directory


def _registrations(manager, key):
    return [(record.kind, record.key) for record in manager._registration_order if record.plugin_key == key]


def _surface_matches(manager, key, loaded, entry):
    from tools.registry import registry
    declared = {item["function"]["name"]: item["function"]["parameters"] for item in entry["tools"]}
    if not loaded.enabled or loaded.error:
        return False
    if any(kind not in ALLOWED_KINDS for kind, _ in _registrations(manager, key)):
        return False
    if loaded.middleware_registered or loaded.commands_registered:
        return False
    if set(loaded.tools_registered) != set(declared) or not set(loaded.hooks_registered) <= set(entry["hooks"]):
        return False
    for name, parameters in declared.items():
        registered = registry.get_entry(name)
        if registered is None or registered.schema.get("parameters") != parameters:
            return False
    return True


# ADR 0300: the plugins that turns of this runner hold, by manifest key.
_LOCK = threading.Lock()
_SHARED = {}  # key -> {"identity", "module", "toolsets", "root", "turns"}


def _identity(entry, files):
    text = json.dumps([entry, files], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class CompanyPlugins:
    """Load a turn's plugins before the agent exists and unload them after it closes."""

    def __init__(self, offered):
        self.offered = list(offered)  # [(entry, files)] in the turn's order
        self.loaded = []  # [(entry, key, module name, toolsets)]
        self.refused = []  # [(name, reason)]
        self.root = None

    def load(self):
        if not self.offered:
            return self
        from hermes_cli.plugins import get_plugin_manager
        from hermes_cli.plugins_manifest import manifest_key, parse_manifest_file
        from tools.registry import registry
        self.root = Path(tempfile.mkdtemp(prefix="company-plugins-"))
        manager = get_plugin_manager()
        for entry, files in self.offered:
            try:
                with _LOCK:
                    self._load_one(manager, registry, parse_manifest_file, manifest_key, entry, files)
            except Exception as exc:  # noqa: BLE001 - one plugin's failure never fails the turn
                self.refused.append((entry["name"], str(exc)[:200] or type(exc).__name__))
        return self

    def _load_one(self, manager, registry, parse_manifest_file, manifest_key, entry, files):
        identity = _identity(entry, files)
        directory = _write(self.root, entry["name"], files)
        manifest = parse_manifest_file(directory / "plugin.yaml", directory, "user", "")
        if manifest is None or manifest.name != entry["name"] or manifest.kind != "standalone":
            raise ValueError("manifest")
        key = manifest_key(manifest)
        shared = _SHARED.get(key)
        if shared is not None:
            if shared["identity"] != identity:
                raise ValueError("name in use")
            shared["turns"] += 1
            self.loaded.append((entry, key, shared["module"], shared["toolsets"]))
            return
        if key in manager._plugins:
            raise ValueError("name in use")
        # The plugin's files stay until the last turn that uses it closes.
        root = Path(tempfile.mkdtemp(prefix="company-plugin-"))
        directory = _write(root, entry["name"], files)
        manifest.path = str(directory)
        manager._load_plugin(manifest)
        loaded = manager._plugins.get(key)
        module = getattr(getattr(loaded, "module", None), "__name__", None)
        if loaded is None or not _surface_matches(manager, key, loaded, entry):
            manager.unload(key)
            _forget_module(module)
            shutil.rmtree(root, ignore_errors=True)
            raise ValueError("surface")
        toolsets = sorted({registry.get_entry(name).toolset for name in loaded.tools_registered})
        _SHARED[key] = {"identity": identity, "module": module, "toolsets": toolsets, "root": root, "turns": 1}
        self.loaded.append((entry, key, module, toolsets))

    @property
    def loads(self):
        """(name, revision, "loaded" or "refused") for every offered plugin, in the turn's order."""
        loaded = {entry["name"] for entry, _, _, _ in self.loaded}
        return tuple((entry["name"], entry["revision"], "loaded" if entry["name"] in loaded else "refused")
                     for entry, _ in self.offered)

    @property
    def declarations(self):
        """The turn's own declarations of the loaded plugins' tools, in order."""
        return tuple(item for entry, _, _, _ in self.loaded for item in entry["tools"])

    @property
    def tool_names(self):
        return frozenset(item["function"]["name"] for item in self.declarations)

    @property
    def toolsets(self):
        return sorted({toolset for _, _, _, toolsets in self.loaded for toolset in toolsets})

    def close(self):
        if not self.loaded and self.root is None:
            return
        from hermes_cli.plugins import get_plugin_manager
        manager = get_plugin_manager()
        for _, key, module, _ in reversed(self.loaded):
            with _LOCK:
                shared = _SHARED.get(key)
                if shared is not None:
                    shared["turns"] -= 1
                    if shared["turns"] > 0:
                        continue
                    del _SHARED[key]
                try:
                    manager.unload(key)
                finally:
                    _forget_module(module)
                    if shared is not None:
                        shutil.rmtree(shared["root"], ignore_errors=True)
        self.loaded = []
        if self.root is not None:
            shutil.rmtree(self.root, ignore_errors=True)
            self.root = None


def _forget_module(name):
    if name:
        for module in [key for key in sys.modules if key == name or key.startswith(name + ".")]:
            sys.modules.pop(module, None)
