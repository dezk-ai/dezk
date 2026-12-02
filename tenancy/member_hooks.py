"""docs/editions.md (amendment of 2026-11-26): the member events that an extension can extend, through the hooks
registry (``workspaces.extensions``).

The core announces two events here, and walks the hooks of each event in registry order:

- ``shell.fields`` (``contribute``): ``handler(member)`` adds display entries to the page shell;
- ``member.erasing`` (``contribute``): ``handler(limit=)`` erases what an extension stored for deleted members,
  and gives its counts to the member sweep.

The open edition registers no hook. So the page shell has no other entry and the member sweep erases nothing more.
``member.erasing`` is a guard (``workspaces.extensions.GUARDS``): a tree with extensions that lacks its hook refuses.

These are application guards, not a security boundary.
"""


def _hooks(event, kind):
    from workspaces.extensions import registry
    return tuple(hook['handler'] for hook in registry('hooks').entries()
                 if hook['event'] == event and hook['kind'] == kind)


def shell_fields(member):
    """The page shell entries that the hooks of ``shell.fields`` add for ``member``: display data only; none in the
    open edition."""
    fields = {}
    for handler in _hooks('shell.fields', 'contribute'):
        fields.update(handler(member))
    return fields


def erase_deleted(*, limit):
    """The erase of the hooks of ``member.erasing`` for deleted members, with their counts; none in an open
    tree. A tree with extensions that lacks its hook refuses (``EditionRefused``, audit 17 P2H-9)."""
    from workspaces.extensions import required_contribution
    return required_contribution('member.erasing', limit=limit)
