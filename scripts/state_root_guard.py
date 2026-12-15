"""The persistent state roots of this host, and the path checks that keep a private fixture out of them.

docs/editions.md: formerly in scripts/deployment_target.py, which still gives each of these names.

These are application guards of a launcher or harness input. They are not an approval boundary.
"""
from pathlib import Path


def host_state_roots():
    """The persistent state roots of this host, from a part of the tree. The tree decides, not the
    environment: an open tree has none, and another tree without the part refuses."""
    from workspaces.edition import COMMERCIAL, open_tree
    from workspaces.extensions import provided
    if open_tree():
        return ()
    return tuple(Path(root) for root in provided('guarded_roots', {'DEZK_EDITION': COMMERCIAL}))


def paths_overlap(left, right):
    left, right = Path(left).resolve(), Path(right).resolve()
    return left == right or left.is_relative_to(right) or right.is_relative_to(left)


def overlaps_guarded_root(path, *, roots=None):
    """Whether ``path`` is, holds or is in one of the persistent state ``roots`` of this host (``host_state_roots``)."""
    roots = host_state_roots() if roots is None else roots
    return any(paths_overlap(path, root) for root in roots)
