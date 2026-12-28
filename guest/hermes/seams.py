"""Private Hermes internals the guest adapter depends on.

Each entry names one module, top-level name, class member, parameter, or
configuration key that code in ``guest/hermes`` imports, calls, replaces or
sets. ``scripts/check_hermes_seams.py`` checks every entry against a Hermes
source tree before a pin is staged, so an upstream rename fails there rather
than in a guest. ``workspaces/test_hermes_seams.py`` keeps this list complete
by scanning the adapter for upstream uses it does not name.

This is a compatibility check, not a security control.
"""

MODULES = (
    "agent.inline_tool_executors", "agent.tool_executor", "agent.turn_explainers",
    "tools.budget_config", "tools.code_kernel", "tools.interrupt", "tools.process_registry",
    "tools.terminal_tool_lifecycle", "tools.tool_result_storage", "hermes_cli.config", "hermes_cli.config_defaults",
    "hermes_cli.env_loader", "hermes_cli.plugins", "hermes_cli.plugins_ledger",
    "hermes_cli.plugins_manifest", "hermes_cli.skills_hub", "model_tools",
    "plugins.security-guidance", "run_agent", "toolsets", "gateway.session_context",
    "tools.checkpoint_maintenance", "tools.checkpoint_manager", "tools.checkpoint_pruning", "tools.clarify_tool", "tools.code_execution_env", "tools.code_execution_tool", "tools.code_kernel",
    "tools.lazy_deps", "tools.mcp_tool", "tools.mcp_tool_discovery", "tools.mcp_tool_lifecycle",
    "tools.mcp_tool_schema", "tools.mcp_tool_scope", "tools.memory_tool_store", "tools.registry", "tools.skill_manager_tool", "tools.skills_guard",
    "tools.skills_hub", "tools.skills_hub_clawhub", "tools.skills_hub_github", "tools.skills_hub_install",
    "tools.skills_hub_models", "tools.skills_hub_search", "tools.skills_tool", "tools.todo_tool", "tools.tool_search",
    "tools.vision_tools",
)

# module -> top-level names bound there (def, class, assignment or import).
NAMES = {
    "agent.inline_tool_executors": ("INLINE_TOOL_EXECUTORS",),
    # ADR 0243 section 10: the tool runner runs these with no AIAgent.
    "agent.tool_executor": ("_ensure_file_checkpoint",),
    "agent.turn_explainers": ("_extract_landed_file_mutation_paths", "file_mutation_result_landed"),
    "tools.budget_config": ("DEFAULT_BUDGET",),
    # ADR 0300: a turn's session ID reaches the environment of its commands.
    "gateway.session_context": ("scoped_current_session_id",),
    # ADR 0300: a turn close stops the kernels of its own tasks only.
    "tools.code_kernel": ("KERNEL_RUNNER_SOURCE", "shutdown_kernels_for_owner"),
    "tools.interrupt": ("is_interrupted", "set_interrupt"),
    "tools.process_registry": ("process_registry",),
    "tools.terminal_tool_lifecycle": ("cleanup_vm", "get_active_env"),
    "tools.tool_result_storage": ("maybe_persist_tool_result",),
    "hermes_cli.config": ("load_config", "load_config_readonly", "read_raw_config",
                          "read_raw_config_readonly", "read_user_config_raw"),
    "hermes_cli.config_defaults": ("DEFAULT_CONFIG",),
    "hermes_cli.env_loader": ("load_hermes_dotenv",),
    "hermes_cli.plugins": ("LoadedPlugin", "PluginManager", "get_bundled_plugins_dir", "get_plugin_manager"),
    "hermes_cli.plugins_ledger": ("PluginRegistration",),
    "hermes_cli.plugins_manifest": ("PluginManifest", "manifest_key", "parse_manifest_file"),
    "hermes_cli.skills_hub": ("_resolve_source_meta_and_bundle", "_sources"),
    "plugins.security-guidance": ("register",),
    "run_agent": ("AIAgent",),
    "toolsets": ("_HERMES_CORE_TOOLS",),
    "tools.checkpoint_maintenance": ("store_status",),
    "tools.checkpoint_manager": ("CHECKPOINT_BASE", "CheckpointManager", "DEFAULT_EXCLUDES", "_MAX_FILES", "_dir_file_count",
                                 "_resolve_checkpoint_base"),
    "tools.checkpoint_pruning": ("store_lock",),
    "tools.clarify_tool": ("check_clarify_requirements",),
    # A session kernel gets its RPC token in a file, not in its environment.
    "tools.code_execution_env": ("_build_child_env",),
    "tools.code_execution_tool": ("SANDBOX_ALLOWED_TOOLS", "_TOOL_STUBS", "generate_hermes_tools_module"),
    # ADR 0230: Hermes's own MCP client, connected through the route proxy.
    "tools.mcp_tool_discovery": ("register_mcp_servers",),
    "tools.mcp_tool_lifecycle": ("shutdown_mcp_servers",),
    # ADR 0230: the same client runs the guest-local stdio servers, and the
    # fixed local tools read each server's listed tools and Hermes's name for each.
    "tools.mcp_tool": ("MCPServerTask", "_servers"),
    "tools.mcp_tool_schema": ("mcp_prefixed_tool_name",),
    "tools.mcp_tool_scope": ("_resolve_server_key",),
    # ADR 0230: Hermes's own memory store, pointed at this bot's note and the profile.
    "tools.memory_tool_store": ("MemoryStore",),
    # ADR 0300: each turn's own tools live in Hermes's session overlay.
    "tools.registry": ("ToolEntry", "ToolRegistry", "registry", "session_tool_scope"),
    "tools.skills_guard": ("scan_skill", "should_allow_install"),
    "tools.skills_hub": ("HubLockFile", "skills_hub_http_session"),
    "tools.skills_hub_clawhub": ("ClawHubSource",),
    "tools.skills_hub_github": ("GitHubAuth",),
    "tools.skills_hub_install": ("install_from_quarantine", "quarantine_bundle"),
    "tools.skills_hub_models": ("_referenced_support_paths",),
    "tools.skills_hub_search": ("create_source_router", "unified_search"),
    "tools.skills_tool": ("check_skills_requirements",),
    "tools.todo_tool": ("check_todo_requirements",),
    "tools.tool_search": ("ToolSearchConfig", "assemble_tool_defs"),
    "tools.vision_tools": ("_prepare_image", "_resize_image_for_vision", "_unlink_quietly"),
}

# (module, class) -> members, looked up through base classes in the source tree.
# ``methods`` must be defined; ``attributes`` must be assigned on ``self``, declared
# as a field, be a method or property, or be assigned on the named variable in an
# ``initializers`` module; ``parameters`` must be accepted by name.
CLASSES = {
    # The runner asks for a tool's own threshold before it saves a result that the record bound cannot hold.
    ("tools.budget_config", "BudgetConfig"): {
        "methods": ("resolve_threshold",), "attributes": (), "parameters": {"resolve_threshold": ("tool_name",)}},
    ("tools.skills_hub_clawhub", "ClawHubSource"): {
        "methods": ("_parse_identifier",), "attributes": (), "parameters": {"_parse_identifier": ("identifier",)}},
    ("run_agent", "AIAgent"): {
        "methods": (),
        "attributes": ("_checkpoint_mgr", "_todo_store"),
        # ``AIAgent.__init__`` forwards to ``init_agent(agent, ...)``.
        "initializers": {"agent.agent_init": "agent"},
        "parameters": {},
    },
    ("hermes_cli.plugins", "PluginManager"): {
        "methods": ("_load_plugin", "has_hook", "invoke_hook", "unload"),
        "attributes": ("_hooks", "_plugins", "_registration_order"),
        "parameters": {},
    },
    ("hermes_cli.plugins", "LoadedPlugin"): {
        "methods": (),
        "attributes": ("commands_registered", "enabled", "error", "hooks_registered",
                       "middleware_registered", "module", "tools_registered"),
        "parameters": {},
    },
    ("hermes_cli.plugins_ledger", "PluginRegistration"): {
        "methods": (),
        "attributes": ("key", "kind", "plugin_key"),
        "parameters": {},
    },
    ("hermes_cli.plugins_manifest", "PluginManifest"): {
        "methods": (),
        "attributes": ("kind", "name", "path"),
        "parameters": {},
    },
    ("tools.registry", "ToolRegistry"): {
        "methods": ("deregister", "get_entry", "get_tool_names_for_toolset", "register"),
        "attributes": (),
        "parameters": {
            "register": ("check_fn", "description", "dynamic_schema_overrides", "emoji", "handler",
                         "is_async", "max_result_size_chars", "name", "requires_env", "schema",
                         "scope", "toolset"),
            "deregister": ("name", "scope"),
            "get_entry": ("name", "scope"),
        },
    },
    ("tools.registry", "ToolEntry"): {
        "methods": (),
        "attributes": ("check_fn", "description", "dynamic_schema_overrides", "emoji", "handler",
                       "is_async", "max_result_size_chars", "name", "requires_env", "schema",
                       "toolset"),
        "parameters": {},
    },
    ("tools.checkpoint_manager", "CheckpointManager"): {
        "methods": ("_take", "diff", "ensure_checkpoint", "get_working_dir_for_path",
                    "list_checkpoints", "record_agent_write", "restore", "_safe_restore_plan"),
        "attributes": ("_checkpointed_dirs", "enabled"),
        "parameters": {},
    },
    ("tools.memory_tool_store", "MemoryStore"): {
        "methods": ("_path_for",),
        "attributes": (),
        "parameters": {"_path_for": ("target",)},
    },
    ("tools.mcp_tool", "MCPServerTask"): {
        "methods": (),
        "attributes": ("_tools", "session"),
        "parameters": {},
    },
    ("tools.tool_search", "ToolSearchConfig"): {
        "methods": ("from_raw",),
        "attributes": (),
        "parameters": {},
    },
}

# module-level function -> parameters it must accept by name.
FUNCTION_PARAMETERS = {
    ("tools.tool_result_storage", "maybe_persist_tool_result"): ("content", "tool_name", "tool_use_id", "env",
                                                                  "config", "threshold"),
    ("tools.vision_tools", "_prepare_image"): ("image_url", "task_id", "region", "validate_decode"),
    ("tools.vision_tools", "_resize_image_for_vision"): ("image_path", "mime_type", "max_base64_bytes", "max_dimension", "force_jpeg"),
    ("tools.vision_tools", "_unlink_quietly"): ("path",),
    # ADR 0096: the guest parses a company plugin's manifest as a ``user`` source.
    ("hermes_cli.plugins_manifest", "parse_manifest_file"): ("manifest_file", "plugin_dir", "prefix", "source"),
    ("tools.tool_search", "assemble_tool_defs"): ("config", "context_length"),
    ("tools.mcp_tool_discovery", "register_mcp_servers"): ("servers",),
    ("tools.mcp_tool_lifecycle", "shutdown_mcp_servers"): ("names", "scope"),
    ("tools.code_kernel", "shutdown_kernels_for_owner"): ("owner",),
    ("tools.code_execution_env", "_build_child_env"): ("rpc_endpoint", "rpc_token", "tmpdir", "child_python"),
    ("tools.code_execution_tool", "generate_hermes_tools_module"): ("enabled_tools", "transport"),
    ("gateway.session_context", "scoped_current_session_id"): ("session_id",),
    ("tools.mcp_tool_schema", "mcp_prefixed_tool_name"): ("server_name", "tool_name"),
    ("tools.mcp_tool_scope", "_resolve_server_key"): ("name",),
}

# Where Hermes keeps its configuration defaults, as one dict literal.
DEFAULTS = ("hermes_cli.config_defaults", "DEFAULT_CONFIG")

# Configuration keys ``bootstrap.fixed_config`` sets. An absent key would be
# silently ignored upstream, so each must exist in ``DEFAULT_CONFIG``.
# ``fallback_model`` is also set there but is not read on the guest's path; the
# worker passes ``fallback_model=None`` to ``AIAgent`` directly, checked above.
CONFIG_KEYS = (
    ("agent", "api_max_retries"), ("agent", "bot_mode_protocol"), ("agent", "environment_probe"),
    ("agent", "execution_guidance"), ("agent", "intent_ack_continuation"),
    ("agent", "parallel_tool_call_guidance"), ("agent", "stall_guards"),
    ("agent", "task_completion_guidance"), ("agent", "tool_use_enforcement"),
    ("approvals", "mode"), ("code_execution", "mode"), ("compression", "enabled"),
    ("curator", "enabled"), ("hooks",), ("memory", "memory_char_limit"), ("memory", "memory_enabled"),
    ("memory", "nudge_interval"), ("memory", "provider"), ("memory", "user_char_limit"),
    ("memory", "user_profile_enabled"), ("memory", "write_approval"), ("model",), ("security", "allow_lazy_installs"),
    ("security", "allow_private_urls"),
    ("telemetry", "shared_metrics"), ("terminal", "backend"), ("terminal", "cwd"),
    ("terminal", "env_passthrough"), ("terminal", "home_mode"), ("tools", "tool_search"),
    ("updates", "check"),
)

# Keys Hermes deliberately leaves out of its defaults but reads: each must appear,
# in order, as string arguments of one call in the named module.
READ_KEYS = {
    ("plugins", "disabled"): "hermes_cli.plugins_discovery",
    ("plugins", "enabled"): "hermes_cli.plugins_discovery",
}

# Strings that must still appear, in order, as arguments of one call in the named
# module: environment switches the guest sets and the hook it registers.
CALL_STRINGS = (
    (("HERMES_BUNDLED_PLUGINS",), "hermes_cli.plugins"),
    (("HERMES_SAFE_MODE",), "hermes_cli.plugins"),
    (("transform_tool_result",), "model_tools"),
    (("transform_tool_result",), "plugins.security-guidance"),
)

# The seams above are Hermes 0.22.5's, for the Ubuntu 26.04 image. Until the 24.04
# image and its Hermes 0.21.5 pin retire (ADR 0231), the adapter falls back
# to the 0.21.5 seam named here, or does without a seam named with None. The check
# accepts a fallback only where the 0.22.5 seam is missing. Each key is
# (module, name) or (module, class, member).
FALLBACKS = {
    ("tools.checkpoint_maintenance", "store_status"): ("tools.checkpoint_manager", "store_status"),
    ("tools.checkpoint_manager", "_resolve_checkpoint_base"): None,
    ("tools.checkpoint_pruning", "store_lock"): None,
    ("tools.checkpoint_manager", "CheckpointManager", "_safe_restore_plan"): "safe_restore_plan",
}


def _load_overlay():
    import importlib
    try:
        return (importlib.import_module(".hermes_overlay", __package__) if __package__
                else importlib.import_module("hermes_overlay"))
    except ModuleNotFoundError as exc:
        if exc.name != (f"{__package__}.hermes_overlay" if __package__ else "hermes_overlay"):
            raise
        return None


_overlay = _load_overlay()
if _overlay is not None:
    MODULES, NAMES, CLASSES = _overlay.merged_seams(MODULES, NAMES, CLASSES)
del _load_overlay, _overlay
