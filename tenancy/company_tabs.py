"""The Admin drawer's tab labels, for both web clients (ADR 0084).

The template page and the standalone React page draw the same tabs. Both
read their labels from here: the template through ``company_tab_items`` and
the React page through the bootstrap's ``company_tab_labels``. Before this
module each client kept its own list, and a new tab added to one showed in
the other as a blank tab named People (2026-10-12).
"""

TAB_LABELS = {
    'overview': 'Overview', 'models': 'Models', 'voice': 'Voice',
    'connectors': 'Connectors', 'skills': 'Skills and plugins', 'network': 'Network',
    'people': 'People', 'groups': 'Groups', 'activity': 'Activity', 'security': 'Security',
}


def tab_label(name):
    """The label of a tab: an open tab's label, or the label that an extension gives a tab of its own
    (tenancy.edition_text, key ``tabs.labels``). A tab with no label shows its name."""
    from .edition_text import text
    return TAB_LABELS.get(name) or text('tabs.labels').get(name, name)


def labelled(names):
    """The allowed tabs in order, each with its label."""
    return [(name, tab_label(name)) for name in names]
