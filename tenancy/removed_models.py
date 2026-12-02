"""The built-in model choices that ADR 0200 removed.

Platform default (`runtime-default`), the Local pins (`local:<model>`), the former host
pin and `anthropic-direct` are no longer offered (:data:`REMOVED_KEYS`). A saved setting that still names one is read
as absent: the company has no model, a group or a Security model limit ignores the
name, and a bot uses the company default. These are application guards.
Only installs from before the open edition saved such a setting, so its notices and its drop are commercial upgrade
code (docs/editions.md, owner decision ND-TB-1 of 2026-12-01); the read-as-absent guards here stay open.
An extension adds the further removed keys that the saved settings of its older installs hold, with the former
choice label of each (the ``model.removed`` hook, a mapping); the open edition has none, so such a key is not a model
key there.
"""
REMOVED_KEYS = frozenset({'runtime-default', 'anthropic-direct'})
REMOVED_TRANSPORTS = frozenset({'default', 'local', 'anthropic-direct'})


def removed_label(value):
    """The former choice label of a further removed transport of an extension, or None."""
    from workspaces.model_selection_registry import removed_labels
    return removed_labels().get(value)


def removed_key(key):
    """Whether a model key (a group, bot, or Security model limit entry) names a removed choice."""
    if not isinstance(key, str):
        return False
    if key in REMOVED_KEYS or key.startswith('local:'):
        return True
    from workspaces.model_selection_registry import removed_alias
    return removed_alias(key)
