"""docs/editions.md: the member- and model-facing texts that an extension may give in its own words.

Each key of :data:`OPEN` has the open text, which names only what the open edition offers. An extension gives the
named part ``texts`` of the providers registry: a mapping from some of these keys to its own text, so that its pages
keep their words. A key that the part does not name keeps the open text. The part may also give a key that only the
extension's own code reads, or that open code reads only where the extension's part gives a value; such a key has
no open text. A text may be a format string or a mapping
of labels; the caller formats it. Display text only, not a security boundary.
"""
from collections.abc import Mapping

OPEN = {
    'admin.connector_page': 'Use the Admin page for a server on a private company address.',
    # The issuer of an announcement change that no member made (tenancy.admin_announcements).
    'announcements.other_issuer': 'Not a company member',
    'admin.proposal_titles': {},
    # The labels of the fields of a proposal of an action that an extension adds (tenancy.admin_proposal_views).
    'admin.proposal_labels': {},
    'admin.no_price': 'no price, so it shows no cost tier.',
    'admin.retention_note': 'conversation_days null means no saved period; the default is {days} days. Attached files are deleted with their turns.',
    # The stop of an Admin assistant reply or routine at a model cost limit (tenancy.admin_commands.message).
    'admin.budget': 'The assistant reached the cost limit of one step.',
    # The refusal of a routine run's step that only reads (tenancy.admin_command_service).
    'admin.routine_read_only': 'A routine can only read settings. It cannot prepare a change. Ask the assistant directly for one.',
    'controls.presets_refused': 'This is not offered in this edition. Set each company control instead.',
    'computers.choose': 'Choose the app sharing setting.',
    'computers.changed': 'App sharing settings changed. Reload before saving.',
    'computers.authority_unavailable': 'Group app sharing authority is unavailable.',
    'computers.rule_label': 'Company team computer access policy',
    'connectors.choose_route': 'Choose a listed connector route.',
    'connectors.plain_http': 'The origin must use https. Plain http is allowed only for an MCP server on a private company address: tick "Server on a private company address" and pin its addresses.',
    'connectors.private_pins': 'A private MCP server may pin only private addresses: loopback, link-local, metadata and multicast addresses are refused.',
    'connectors.public_only': 'A remote MCP server must be public: private addresses are refused unless "Server on a private company address" is ticked.',
    'connectors.storage_unconfigured': 'Connector token storage is not configured.',
    # A connector that does not run has a source (workspaces.connector_endpoint_registry.resolve_endpoint). An
    # extension gives the refusal and the Overview state of a source of its own route, by source.
    'connectors.route_refusals': {},
    'connectors.route_states': {},
    # The people's names of the providers of connector grants that are constants, not choices (tenancy.models).
    'connectors.provider_names': {},
    'network.restricted_default': "The company security settings restrict egress, so the default rule must be 'No egress' or 'Team grants only'.",
    'rooms.source_labels': {},
    'sign_in.ended_admin': 'You are now a company administrator. Sign in again.',
    'search.key_storage': 'Web search key storage is not configured.',
    'search.kept': 'The query and the results are kept in the conversation and, for 24 hours, in the connector call log.',
    'tabs.labels': {},
    # The labels of the controls that only an extension's feature uses (security_control_contract.LABELS).
    'controls.labels': {},
    # The footer of the public pages (owner, 2026-11-28): the open install runs the open-source edition.
    'public.attribution': 'Runs Dezk Community Edition, open-source software by Equ Digital Inc.',
    # The mail of an invitation and of a password recovery link (tenancy.enrollment, tenancy.password_recovery).
    'invitations.mail_link': 'Open this private link to join:',
    'invitations.mail_return': 'If you create a password, use this invited email address when you return to sign in.\n',
    'recovery.mail_unchanged': 'Your company permissions do not change.\n',
    # What happens to a deleted member's records once their computer is freed, and while freeing it is pending
    # (tenancy.views._freed_notice). The open daily expiry run erases them (workspaces.open_expiry).
    'people.freed_records': 'Their conversations, notes, agents and routines are erased by the daily cleanup.',
    'people.pending_records': 'Their conversations, notes, agents and routines are erased by the daily cleanup '
                              'after their computer is freed.',
    # The labels of the stored sign-in policies (tenancy.models.Organization.sign_in_policy_label).
    'sign_in.policy_labels': {'password_allowed': 'Password'},
}


def text(key):
    """The text of ``key``: the extension's text where the part ``texts`` gives one, else the open text."""
    from workspaces.extensions import provided
    given = provided('texts')
    value = given.get(key) if isinstance(given, Mapping) else None
    return OPEN[key] if value is None else value
