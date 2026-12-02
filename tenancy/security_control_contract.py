"""ADR 0163: ordinary company controls, shared by settings and runtime readers.

These values are application guards. Existing broker and host boundaries
continue to enforce their published policy. A profile grants no authority.

docs/editions.md: the controls of a feature group of an extension come from that extension (the ``CONTROLS`` of a
named part of the providers registry): each one's default, label, later default, legacy value and whether it is
Standard-only. The open edition has none. A row that an earlier open release stored can hold such a control; the
open edition reads the row without it (:func:`stored_controls`), and an edition with the extension, which defines it,
reads the row as before.

The labels of the open controls that only an extension's feature uses come from the edition text ``controls.labels``.
The open edition has no label for them, so it does not show them, and a profile or a settings change that names one
refuses (``tenancy.company_controls``); their stored values stay as they are.
"""
from .edition_text import text


def _extension_controls():
    from workspaces.extensions import provided
    part = provided('added_controls')
    return {} if part is None else dict(part.CONTROLS)


_EXTENSION = _extension_controls()

# True permits use subject to the other company, group and member controls.
DEFAULTS = {
    'browser': True, 'desktop': True, 'tunnels': True,
    'connector_writes': 'allowed', 'automated_review': False,
    'package_installation': True, 'skill_hub': True, 'remember_approvals': True,
    'member_devices': True, 'safe_plugins_only': False, 'mcp_read_only_review': False,
    'unmediated_routes': True,
    # Bots search and install public Hermes hub skills only where a company turns this on.
    'hub_skill_install': False,
    # ADR 0080 amendment 2026-10-25: host-relayed web search, on by default; an administrator can turn it off.
    'web_search': True,
    # ADR 0224: the chat page runs a bot's interactive page; on by default under Standard.
    'interactive_pages': True,
    # A member publishes an interactive page at a public link; on by default under Standard.
    'page_publishing': True,
    **{key: control['default'] for key, control in _EXTENSION.items()},
    # Members publish apps and pages for anyone with the link; off makes every one members-only.
    'public_links': True,
    # Owner, 2026-11-11: a visit to a public app starts the owner's stopped computer while the
    # owner is signed out, as a colleague's visit to a members-only app does. Off by default.
    'public_app_wake': False,
}
# Controls added after settings were first stored; a stored row without one reads its default.
# `public_links` is not Standard-only: links published before it stay public until an administrator turns it off.
LATER_DEFAULTS = {'hub_skill_install': False, 'web_search': True, 'interactive_pages': True, 'page_publishing': True,
                  **{key: control['later_default'] for key, control in _EXTENSION.items()},
                  'public_links': True, 'public_app_wake': False}
# ADR 0163 amendment 2026-10-25: under a profile other than the built-in
# Standard, a stored row from before one of these controls reads it off.
STANDARD_ONLY_LATER = frozenset({'web_search', 'interactive_pages', 'page_publishing'} | {
    key for key, control in _EXTENSION.items() if control['standard_only_later']})
LABELS = {
    'browser': 'Browser in agent turns', 'desktop': 'Desktop windows',
    'connector_writes': 'Connector writes',
    'automated_review': 'Require automated review', 'package_installation': 'Package installation',
    'skill_hub': 'Public skill hub', 'remember_approvals': 'Remember approvals',
    'safe_plugins_only': 'Require safe plugin scans',
    'mcp_read_only_review': 'Require MCP read-only confirmation',
    'unmediated_routes': 'Unmediated network routes', 'network_mode': 'Network default rule',
    'hub_skill_install': 'Agents can install public hub skills',
    'web_search': 'Agents can search the web',
    'interactive_pages': 'Agents can show interactive pages',
    'page_publishing': 'Members can publish interactive pages',
    **{key: control['label'] for key, control in _EXTENSION.items()},
    # docs/editions.md decision 2f: the labels of the public link controls are among these; the open edition does not offer
    # those controls (tenancy.company_controls.OPEN_SHARING).
    **text('controls.labels'),
}
WRITES = ('off', 'approval', 'allowed')
NETWORK_MODES = ('none', 'team-only', 'defaults-plus-team', 'allow-all')


def legacy_controls(row):
    """Translate a historical overlay without changing any of its restrictions."""
    if row is None or row.state not in ('on', 'off-requested'):
        return dict(DEFAULTS)
    return {**DEFAULTS, 'browser': row.browser, 'desktop': row.desktop,
            'tunnels': row.tunnels, 'automated_review': row.automated_review,
            'connector_writes': row.connector_writes, 'package_installation': False,
            'skill_hub': False, 'remember_approvals': False, 'member_devices': False,
            'safe_plugins_only': True, 'mcp_read_only_review': True, 'unmediated_routes': False,
            'web_search': False, 'interactive_pages': False, 'page_publishing': False,
            **{key: control['legacy'] for key, control in _EXTENSION.items()},
            'public_links': False, 'public_app_wake': False}


def stored_controls(value):
    """A stored row's controls without the controls that this edition does not define: the open edition reads a
    row that an earlier release stored with a control of an extension without that control. Only a true or false value
    is left out, so any other unknown value still makes the row invalid. An edition with the extension defines each
    control, so it reads every row unchanged."""
    if _EXTENSION or type(value) is not dict:
        return value
    return {key: item for key, item in value.items() if key in DEFAULTS or type(item) is not bool}


def with_later_defaults(value, *, standard):
    """A stored row from before a later control, with that control's default.

    `standard` is False when a profile other than the built-in Standard was
    applied at or before the row, or when the row has no stored identity.
    A Standard-only later control then reads off.
    """
    value = stored_controls(value)
    if type(value) is dict and set(DEFAULTS) - set(value) <= set(LATER_DEFAULTS):
        return {**{key: LATER_DEFAULTS[key] and (standard or key not in STANDARD_ONLY_LATER)
                   for key in set(DEFAULTS) - set(value)}, **value}
    return value


def valid_controls(value):
    value = with_later_defaults(value, standard=False)
    return (type(value) is dict and set(value) == set(DEFAULTS)
            and all((type(value[key]) is str and value[key] in WRITES) if key == 'connector_writes'
                    else type(value[key]) is bool for key in DEFAULTS))


def meets(key, actual, expected):
    """A stricter control meets the declared requirement; no permission is added."""
    if key == 'connector_writes':
        return actual in WRITES and WRITES.index(actual) <= WRITES.index(expected)
    if key == 'network_mode':
        return actual in NETWORK_MODES and NETWORK_MODES.index(actual) <= NETWORK_MODES.index(expected)
    if type(actual) is not bool:
        return False
    if key in ('automated_review', 'safe_plugins_only', 'mcp_read_only_review'):
        return actual or not expected
    return not actual or expected
