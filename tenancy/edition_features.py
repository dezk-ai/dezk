"""docs/editions.md: the web side of the ``FeatureSet`` extension point, and the ``edition`` registry.

A feature group is a named set of routes, page actions, cards, roles, capabilities and settings that one extension
adds (``workspaces.extensions.FeatureGroup``, amendment of 2026-11-26).
The core shows or serves a member of a group only when the edition offers the group: ``settings.FEATURES`` holds
the groups that the edition's ``FeatureSet`` offers.
A route of a group that is not offered answers 404, a Security page action of such a group answers 404, and the
page data leaves the group out, so neither client offers it.

The core keeps its own open keys in allowlists: the open roles here, the open capabilities in
``tenancy.capabilities`` and the open Security page actions in ``tenancy.security_views``.
A key that is neither open nor in an offered group is not offered, so an empty registry opens nothing.
The open edition registers no group: each group identifier is then unknown, and :func:`enabled` is False for it.
A commercial edition refuses an unknown identifier, because the open code and the extension must agree.

This is an application guard of the web process, not an authorization or operating-system boundary.
It does not remove the stored tables, which stay empty in the open edition (docs/editions.md decision 1).
"""
import functools
from types import MappingProxyType

from django.conf import settings
from django.http import Http404

from workspaces.edition import EditionRefused
from workspaces.extensions import registry as _registry


def registry(kind):
    """The registry of this code tree's edition. The tree decides, not the environment or the settings: an
    open tree has no group. ``settings.FEATURES`` holds the groups of the tree's own edition; DEZK_EDITION does not
    change them."""
    from workspaces.edition import COMMERCIAL, OPEN, open_tree
    return _registry(kind, {'DEZK_EDITION': OPEN if open_tree() else COMMERCIAL})

# The roles of the core (tenancy.capabilities.ROLE_CAPABILITIES). Another stored role value exists only where an
# offered feature group lists it.
OPEN_ROLES = frozenset({'member', 'security_admin', 'company_admin', 'network_admin', 'company_owner',
                        'activity_viewer'})
FIELDS = ('routes', 'page_actions', 'cards', 'roles', 'capabilities', 'settings')


def groups():
    """The feature groups of this edition's extensions, in registry order."""
    return registry('edition').entries()


@functools.cache
def _tables(edition_registry):
    tables = {field: {} for field in FIELDS}
    for group in edition_registry.entries():
        for field in FIELDS:
            for key in group[field]:
                if tables[field].setdefault(key, group['id']) != group['id']:
                    raise EditionRefused(f'Two feature groups list the {field} key {key}.')
    return MappingProxyType({field: MappingProxyType(table) for field, table in tables.items()})


def table(field):
    """``{key: group}``: the keys of one field (:data:`FIELDS`) that the feature groups of this edition list. Read
    once per registry, so a request does not build it again."""
    return _tables(registry('edition'))[field]


def enabled(group):
    """Whether this web process offers the feature group. An edition whose extensions register groups refuses an
    identifier that they do not register. The open edition registers no group and its ``FeatureSet`` offers none
    (``workspaces.edition.enabled_features``), so the answer is False there for each identifier."""
    groups = registry('edition').keys()
    if not groups:
        # Audit 17 (P2H-16): a tree with extensions whose edition registry is empty refuses; it never answers
        # as the open edition does (a False that sets the open public link values over the stored ones).
        from workspaces.edition import open_only
        open_only('This edition registers no feature group.')
    elif group not in groups:
        raise ValueError('Unknown feature group.')
    return group in settings.FEATURES


def snapshot():
    """Each registered feature group and whether it is offered: display data for both clients, it grants nothing.
    The open edition has no group, so its map is empty and a client offers no group."""
    return {group['id']: group['id'] in settings.FEATURES for group in groups()}


def _offered(field, key):
    group = table(field).get(key)
    return group is not None and group in settings.FEATURES


def offers_role(role):
    """Whether this edition offers the role: an open role, a role that an offered feature group lists, or a role that
    an extension offers in each of its editions (the named part ``added_grants``, docs/editions.md). A value that is
    no role at all is left to the caller's own check. The tree decides that part, not the environment, as in
    ``tenancy.capabilities``: an open tree offers no such role, and a commercial tree without the part refuses."""
    from .capabilities import ROLE_CAPABILITIES
    if role in OPEN_ROLES or _offered('roles', role) or role not in ROLE_CAPABILITIES:
        return True
    from workspaces.edition import COMMERCIAL, open_tree
    from workspaces.extensions import provided
    grants = None if open_tree() else provided('added_grants', {'DEZK_EDITION': COMMERCIAL})
    return grants is not None and role in grants.OFFERED_ROLES


def offered_roles(choices):
    """The role choices that this edition offers, in their order."""
    return [(key, label) for key, label in choices if offers_role(key)]


def hidden_security_cards():
    """The Security page cards of the registered feature groups that this edition does not offer."""
    return sorted(card for card, group in table('cards').items() if group not in settings.FEATURES)


def require_page_action(action):
    """Refuse a Security page action that no offered feature group lists: it does not exist. The caller checks its
    open actions first."""
    if not _offered('page_actions', action):
        raise Http404


class FeatureRoutesMiddleware:
    """Answer 404 for a route of a feature group that this edition does not offer."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        match = getattr(request, 'resolver_match', None)
        name = match.url_name if match is not None else None
        group = table('routes').get(name)
        if group is not None and group not in settings.FEATURES:
            raise Http404
        return None
