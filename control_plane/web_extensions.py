"""docs/editions.md (amendment of 2026-11-26): the web registry (``workspaces.extensions``, kind ``web``) in the web process.

An entry of the web registry may add URL patterns, template tag libraries and named view modules.
The core appends the URL patterns of each entry after its own, in the order of the registry (:func:`urlpatterns`).
It serves no other URL.
A deployed template may load the tag libraries of each entry beside the open ones
(``control_plane.web_templates.template_libraries``).
A web release copies the template and static folders of each entry beside the open ones (:func:`folders`).
Open web code reads a callable or a value of a named view module by its key (:func:`view`, :func:`offered`).
A guard of open code reads a view module of :data:`GUARD_VIEWS` through :func:`required_offered`.

Failure semantics.
The open edition has no entry.
So it has no added URL pattern: such a path answers 404, and ``reverse()`` of such a name raises ``NoReverseMatch``.
A callable of a view module that no entry names answers 404 (``Http404``), and :func:`offered` is False for it.
A commercial edition without its ``dezk.web`` entry point refuses (``workspaces.extensions.registry``).
Two entries that name one view module refuse too.
A tree with extensions whose web registry lacks a key or a name of :data:`GUARD_VIEWS` refuses (``EditionRefused``)
at the start of the web process (:func:`check_views`, which only ``control_plane.wsgi`` and ``control_plane.asgi``
call) and in each guard that reads it (:func:`required_offered`); it never takes the open answer.

Claim class.
This is packaging, an application guard, not an authorization or operating-system boundary.
"""
from importlib import import_module

from django.http import Http404
from django.urls import NoReverseMatch, reverse

from workspaces.edition import EditionRefused
from workspaces.extensions import registry


def urlpatterns():
    """The URL patterns of each entry, in the order of the registry."""
    patterns = []
    for entry in registry('web').entries():
        patterns += entry['urlpatterns']()
    return patterns


def template_libraries():
    """The template tag libraries of each entry, by library name."""
    libraries = {}
    for entry in registry('web').entries():
        libraries.update(entry.get('template_libraries', {}))
    return libraries


def folders():
    """``(template folders, static folders)`` of each entry, in the order of the registry."""
    templates, static = [], []
    for entry in registry('web').entries():
        templates += entry.get('template_folders', ())
        static += entry.get('static_folders', ())
    return tuple(templates), tuple(static)


def _modules():
    modules = {}
    for entry in registry('web').entries():
        for key, module in entry.get('views', {}).items():
            if key in modules:
                raise EditionRefused('Two entries of the web registry name one view module.')
            modules[key] = module
    return modules


def _not_offered(request, *args, **kwargs):
    raise Http404


class _View:
    def __init__(self, key):
        self.key = key

    def __getattr__(self, name):
        module = _modules().get(self.key)
        return _not_offered if module is None else getattr(import_module(module), name)


def view(key):
    """The view module that an entry names ``key``. Without such an entry each of its callables answers 404."""
    return _View(key)


def offered(key, name):
    """Whether an entry names the view module ``key``, so that ``view(key).<name>`` is its own value."""
    return getattr(view(key), name) is not _not_offered


# The view modules that a guard of open code reads, with the names that it reads in each. An open tree
# has none of them; a tree with extensions must give each one.
GUARD_VIEWS = {
    'provider_setup': ('set_authenticator',),
    'sign_in_provider': ('invitation_password', 'invitation_provider', 'invitation_route', 'invitations_offered'),
}


def required_offered(key, name):
    """:func:`offered` for a guard of :data:`GUARD_VIEWS`: False in an open tree, True when an entry names it, and in a
    tree with extensions that lacks it, a refusal (``EditionRefused``) instead of the open answer. A key or name that is
    not in :data:`GUARD_VIEWS` is a programming error (``ValueError``). An application guard, not a security boundary."""
    if name not in GUARD_VIEWS.get(key, ()):
        raise ValueError(f'{key}.{name} is not a guarded view.')
    from workspaces.edition import open_tree
    if open_tree():
        return False
    if not offered(key, name):
        raise EditionRefused('A part of this edition is missing.')
    return True


def check_views():
    """Refuse (``EditionRefused``) a process of a tree with extensions that lacks a key or a name of
    :data:`GUARD_VIEWS`, so that it does not start; nothing in an open tree."""
    for key, names in sorted(GUARD_VIEWS.items()):
        for name in names:
            required_offered(key, name)


def url(name, *args):
    """The path of the URL ``name``, or None when this edition serves no URL of that name."""
    try:
        return reverse(name, args=args)
    except NoReverseMatch:
        return None
