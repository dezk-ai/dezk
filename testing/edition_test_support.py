"""docs/editions.md: the edition aids of the tests.

``open_edition`` names the edition of this code tree (``workspaces.edition.open_tree``), never ``DEZK_EDITION``
, so a hand-set ``DEZK_EDITION`` cannot skip or select a variant of a test.

``model_audit_support`` gives a test fixture its model audit. The commercial edition gives the PostgreSQL
model audit through the ``dezk.test_support`` plugin. The open edition gives ``NullAudit``, which the open edition
also runs. This is a test double, not an audit control.
"""
import os

from workspaces.edition import NullAuditCore


def open_edition():
    """True in an open tree, which runs the open variant of a test that the commercial edition extends. The tree
    decides, not ``DEZK_EDITION``."""
    from workspaces.edition import open_tree
    return open_tree()


def no_extensions(*kinds):
    """A patch under which each registry of ``workspaces.extensions`` is empty, as in the open edition, so that a
    test of the open answer of a registry consumer runs in both editions. With ``kinds``, only the registries
    of those kinds are empty and the others keep their entries: for example, the ``providers`` values that a
    commercial edition must give."""
    from unittest.mock import patch
    from workspaces import extensions
    registry = extensions._registry
    return patch.object(extensions, '_registry', lambda kind, edition: extensions.Registry(kind, ())
                        if not kinds or kind in kinds else registry(kind, edition))


def as_open_edition(*kinds):
    """A patch under which the process selects the open edition (``DEZK_EDITION=open``), the tree reads as open
    (``workspaces.edition.open_tree``) and the registries of :func:`no_extensions` are empty, so that a test of an
    open answer that the edition selection decides runs in both editions. A registry lookup takes the tree's
    edition, not ``DEZK_EDITION``: without the open tree, an empty registry in a commercial tree refuses
    (``EditionRefused``)."""
    from contextlib import ExitStack
    from unittest.mock import patch
    stack = ExitStack()
    stack.enter_context(patch.dict(os.environ, {'DEZK_EDITION': 'open'}))
    stack.enter_context(patch('workspaces.edition.open_tree', return_value=True))
    stack.enter_context(no_extensions(*kinds))
    return stack


def edge_route_part():
    """``(part, patch)``: a routes part of the shell edge (``scripts/desktop_edge.edge_routes``) and a patch under
    which the edge mounts with it, so that a test of the edge's handling of a part's routes names no route of a
    registered part. The test support of an extension (:func:`commercial_support`) gives its own part; else
    this gives a synthetic part with example routes, and the patch gives it to the edge. This is a test double, not an
    edge control."""
    support = commercial_support()
    if support is not None:
        return support.edge_route_part()
    from types import SimpleNamespace
    from unittest.mock import patch
    from workspaces import extensions
    part = SimpleNamespace(REQUEST_HEADERS={'/example/key-route/': ('Authorization', 'Mcp-Protocol-Version')},
                           UPLOAD_LIMITS={'/example/assistant/api/': 256 * 1024},
                           SLOW_ACTIONS=frozenset(('/example/slow/first', '/example/slow/second')),
                           SLOW_ACTIONS_TIMEOUT=65, SLOW_ACTIONS_ANSWER={'error': 'Example timeout answer.'},
                           DOWNLOAD_PATHS=frozenset(('/example/download/a/', '/example/download/b/',
                                                     '/example/download/c/')),
                           DOWNLOAD_PROBE='check', DOWNLOAD_LIMIT=256 * 1024 * 1024)
    provided = extensions.provided
    return part, patch.object(extensions, 'provided',
                              lambda name, environment=None: part if name == 'edge_routes' else provided(name, environment))


def open_tree_audit(test):
    """In an open run of this repository's tree (``DEZK_EDITION=open``), let the open ``NullAudit`` answer
    ``UNRECORDED`` as the dezk export does. ``workspaces.edition.audit_accepted`` takes that answer only in a tree
    that declares the open edition, and this tree declares the commercial edition, so without this an open
    run refuses each window event that the open ``SinkWindowStore`` sends and each model audit record. The
    commercial run is unchanged."""
    if open_edition():
        from unittest.mock import patch
        enter = test.enterClassContext if isinstance(test, type) else test.enterContext
        enter(patch('workspaces.edition.declared_edition', return_value='open'))


class NullModelAuditFixture:
    """The open model audit of a test: the ``NullAudit`` sink that the open edition runs (docs/editions.md decision 5).

    The model audit is commercial, so an open fixture gets no audit database. Each call gives the in-process
    ``NullAuditCore``: a reservation gets an event identifier and a record request gets ``UNRECORDED``.
    A test that reads audit records checks the commercial model audit and does not use this fixture.
    """
    shared_audit = False

    def fix_audit_clock(self, when):
        """There is no audit record time to fix."""

    def class_model_audit(self):
        open_tree_audit(self)
        return NullModelAudit()

    def model_audit(self, allowed_uid=None, **options):
        open_tree_audit(self)
        return NullModelAudit()


class NullModelAudit(NullAuditCore):
    """``NullAuditCore`` with the ``close`` of a model audit service; it holds no store."""

    def close(self):
        pass


def share_null_audit(target, source):
    """The open :func:`share_audit_database`: there is no audit store to share."""
    target.shared_audit = True
    return target


def commercial_support():
    """The commercial test support of the ``dezk.test_support`` plugin, or None in the open edition. Open test code
    reaches a commercial fixture through it and names no commercial module."""
    from workspaces.plugins import plugins
    found = plugins('test_support')
    return found[0] if found else None


def model_audit_support():
    """``(fixture, share)``: the model audit mixin of a test fixture and its share function: the commercial
    PostgreSQL model audit (:func:`commercial_support`), or :class:`NullModelAuditFixture` in the open edition."""
    support = commercial_support()
    if support is not None:
        return support.ModelAuditPostgreSQLFixture, support.share_audit_database
    return NullModelAuditFixture, share_null_audit


def operator_history():
    """A patch that lists the fields that each operator action gives its history writer
    (``tenancy.operator_actions.operator_history``), in order. The writer of the tree still runs: an open
    tree keeps no row, and an extension writes its own. A test aid, not an audit control."""
    from contextlib import contextmanager
    from unittest.mock import patch
    from workspaces import extensions
    original = extensions.required_around

    @contextmanager
    def listed():
        rows = []

        def around(event, call):
            writer = original(event, call)
            if event != 'operator.history':
                return writer

            def write(**fields):
                rows.append(fields)
                return writer(**fields)
            return write
        with patch.object(extensions, 'required_around', around):
            yield rows
    return listed()


def security_records(sent, event='', reserved=False):
    """The records in ``sent`` (the records that a test caught at ``tenancy.audit_sink._send``) whose event starts
    with ``event``. An open record is ``{'kind': event, **fields}`` (``tenancy.audit_sink.composed``), and the open
    edition adds nothing to a reservation (``reserved``). The test support of an extension
    (:func:`commercial_support`) reads its own record shape. A test aid, not an audit control."""
    support = commercial_support()
    if support is not None:
        return support.security_records(sent, event, reserved)
    return [item for item in sent if item['kind'].startswith(event)]


def content_service_answer(request):
    """The answer of a fake content service to an action that only an extension's publisher sends: the test support
    of an extension (:func:`commercial_support`) gives it. The open publisher sends none (docs/editions.md), so this
    gives None. A test aid."""
    support = commercial_support()
    return None if support is None else support.content_service_answer(request)
