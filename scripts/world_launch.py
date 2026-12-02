"""World provisioning loop (ADR 0107, slice 17b); it runs at each launch of each install (docs/editions.md).

The launcher marks its launch companies ready and then, every few seconds,
prepares each company assigned to its world and pending, and marks it ready.
An extension or a fixture creates a pending assignment. A failure for
one company is logged and retried on the next pass without delaying the others.
"""
import logging
import threading
import time

log = logging.getLogger('agent_platform.world_provisioner')
PASS_SECONDS = 5
PER_PASS = 20
# The wait before each next attempt to attach a company that failed to attach.
RETRY_SECONDS = (30, 60, 120, 300)
ATTACH_FAILED = 'Company attach failed: '


def mark_launch_ready(organizations, world_id):
    """The launch companies are served by this world from the start."""
    from django.db import transaction
    from tenancy.models import WorldAssignment
    from tenancy.operator_actions import operator_history
    from tenancy.world_assignment import assign
    history = operator_history()
    for organization in organizations:
        with transaction.atomic():
            row = WorldAssignment.objects.select_for_update().filter(organization=organization).first()
            if row is not None and row.state == WorldAssignment.State.READY:
                continue
            # Note: a new assignment is ready at once; an older pending or refused row is made ready here.
            previous = None if row is None else row.state
            if row is None:
                row = assign(organization)
            else:
                row.state, row.reason = WorldAssignment.State.READY, ''
                row.save(update_fields=['state', 'reason', 'updated_at'])
            history(action='world.ready', organization=organization, operator='world-launcher',
                    reason='Launch company of this world', detail={'previous': previous, 'world': row.world_id})
        # ADR 0107 amendment of 2026-11-12: a ready company has a published statement.
        from publication.statement import publish_platform_statement
        publish_platform_statement(organization.pk, actor='world-launcher')


def attach_company(node_runtime, network_world, node_socket, publisher_uid, organization_id):
    """ADR 0107: open a ready company's node journal and let the world's
    network owner refresh it from the publisher, naming the company."""
    from tenancy.models import Organization
    from workspaces.node_authority import NodeAuthorityBinding
    from workspaces.node_authority_source import LocalNodeAuthoritySource
    epoch = Organization.objects.values_list('authority_epoch', flat=True).get(pk=organization_id)
    binding = NodeAuthorityBinding(node_runtime.node.binding.node, str(organization_id), str(epoch))
    store = node_runtime.add_tenant(binding)
    network_world.add_tenant(store, LocalNodeAuthoritySource(node_socket, binding, publisher_uid=publisher_uid,
                                                             named=True))
    return binding


def company_statement(organization_id, world_id, *, wait=None):
    """ADR 0107: the pinned statement of a company ready in this world; the pin waits for the publisher
    to record it. The amendment of 2026-11-12: the world publishes a ready company's platform
    default when it makes or finds the company ready, so a turn admission only pins and writes nothing."""
    from django.db import close_old_connections
    from publication.services import LeaseDenied
    from publication.statement import pin_company_statement
    from tenancy.models import WorldAssignment
    from workspaces.firecracker import ProviderDenied
    close_old_connections()
    if not WorldAssignment.objects.filter(organization_id=organization_id, world_id=world_id,
                                          state=WorldAssignment.State.READY).exists():
        raise ProviderDenied('Published company statement unavailable.')

    def pin():
        try:
            return pin_company_statement(organization_id)
        except LeaseDenied as exc:
            raise ProviderDenied('Published company statement unavailable.') from exc
    return pin() if wait is None else wait(pin)


def ready_organizations(world_id, *, exclude=()):
    """ADR 0107: the companies ready in this world, oldest assignment first."""
    from tenancy.models import Organization, WorldAssignment
    skip = {str(getattr(item, 'pk', item)) for item in exclude}
    rows = Organization.objects.filter(world_assignment__world_id=world_id,
                                       world_assignment__state=WorldAssignment.State.READY).order_by('created_at', 'pk')
    return [row for row in rows if str(row.pk) not in skip]


class AttachRetry:
    """Attach companies to this world's node, and retry a failed attach while the world runs.

    Each attach step returns the existing journal for the same binding, so a retry is safe.
    A failure names the company and the reason in the log, and the company's world assignment
    shows it to an operator until the company attaches."""

    def __init__(self, world_id, attach, clock=time.monotonic):
        self.world_id, self.attach, self.clock = world_id, attach, clock
        self.failed = {}

    def run(self, organization_id):
        """Attach one company; True when it is attached."""
        key = str(organization_id)
        try:
            self.attach(organization_id)
        except Exception as exc:  # noqa: BLE001 - one company never blocks the others
            attempts = self.failed.get(key, (0, 0.0))[0] + 1
            self.failed[key] = (attempts, self.clock() + RETRY_SECONDS[min(attempts, len(RETRY_SECONDS)) - 1])
            self._record(key, failure=exc, attempts=attempts)
            return False
        failed = self.failed.pop(key, None)
        if failed is not None:
            self._record(key, attempts=failed[0])
        return True

    def retry_due(self):
        """Attach again each failed company whose wait has ended."""
        now = self.clock()
        for key, (_attempts, due) in list(self.failed.items()):
            if due <= now:
                self.run(key)

    def _record(self, key, *, attempts, failure=None):
        from django.db import transaction
        from tenancy.models import WorldAssignment
        from tenancy.operator_actions import operator_history
        from workspaces.firecracker import ProviderDenied
        if failure is not None:
            # ProviderDenied messages are fixed text; other exceptions keep only their type.
            reason = type(failure).__name__ + (f': {failure}' if isinstance(failure, ProviderDenied) else '')
            log.warning('Company attach failed: company=%s attempt=%d reason=%s', key[:8], attempts, reason[:160])
            if attempts > 1:
                return
        else:
            log.warning('Company attached after retry: company=%s attempts=%d', key[:8], attempts)
        try:
            history = operator_history()
            with transaction.atomic():
                rows = WorldAssignment.objects.filter(organization_id=key, world_id=self.world_id,
                                                      state=WorldAssignment.State.READY)
                if failure is not None:
                    changed = rows.update(reason=(ATTACH_FAILED + reason.rstrip('.') + '. Retrying while the world runs.')[:200])
                else:
                    changed = rows.filter(reason__startswith=ATTACH_FAILED).update(reason='')
                if changed:
                    history(
                        action='world.attach_failed' if failure is not None else 'world.attached',
                        organization=None, organization_id=key, operator='world-provisioner',
                        reason='Company attach failed' if failure is not None else 'Company attached after retry',
                        detail={'world': self.world_id, 'attempts': attempts,
                                **({'error': type(failure).__name__} if failure is not None else {})})
        except Exception as exc:  # noqa: BLE001 - the log line above already names the company
            log.warning('Company attach record failed: company=%s reason=%s', key[:8], type(exc).__name__)


def attach_ready(world_id, attach, retry=None):
    """At start, attach every company already ready in this world except the launch ones."""
    from django.db import close_old_connections
    from tenancy.models import WorldAssignment
    from publication.statement import publish_platform_statement
    close_old_connections()
    retry = retry or AttachRetry(world_id, attach)
    ready = list(WorldAssignment.objects.filter(
        world_id=world_id, state=WorldAssignment.State.READY).values_list('organization_id', flat=True))
    for organization_id in ready:
        # ADR 0107 amendment of 2026-11-12: a company made ready before it has its default now.
        try:
            if publish_platform_statement(organization_id, actor='world-provisioner') is not None:
                log.info('Platform default statement published: company=%s', str(organization_id)[:8])
        except Exception as exc:  # noqa: BLE001 - one company's failure never stops the others
            log.warning('Platform default statement failed: company=%s reason=%s', str(organization_id)[:8],
                        type(exc).__name__)
    return [organization_id for organization_id in ready if retry.run(organization_id)]


def provision_pending(keys, world_id, on_ready=None):
    """One pass: ready each pending company of this world (an extension's key provisioning runs first).
    Returns the organization identifiers made ready."""
    from django.db import close_old_connections, transaction
    from django.utils import timezone
    from publication.statement import publish_platform_statement
    from tenancy.models import WorldAssignment
    from tenancy.operator_actions import operator_history
    close_old_connections()
    history = operator_history()
    ready = []
    pending = list(WorldAssignment.objects.filter(world_id=world_id, state=WorldAssignment.State.PENDING)
                   .order_by('updated_at').values_list('organization_id', flat=True)[:PER_PASS])
    for organization_id in pending:
        try:
            keys.provision_tenant(organization_id)
        except Exception as exc:  # noqa: BLE001 - one company's failure never stops the pass
            log.warning('Key provisioning failed for one company: %s', type(exc).__name__)
            # The pass reads the oldest rows first; a failed one moves to the
            # back so persistent failures never hold newer companies out.
            WorldAssignment.objects.filter(
                organization_id=organization_id, world_id=world_id,
                state=WorldAssignment.State.PENDING).update(updated_at=timezone.now())
            continue
        with transaction.atomic():
            row = WorldAssignment.objects.select_for_update().filter(
                organization_id=organization_id, world_id=world_id, state=WorldAssignment.State.PENDING).first()
            if row is None:
                continue
            row.state = WorldAssignment.State.READY
            row.save(update_fields=['state', 'updated_at'])
            history(action='world.ready', organization=None, organization_id=organization_id,
                    operator='world-provisioner', reason='Company key provisioned',
                    detail={'previous': 'pending', 'world': world_id})
            # ADR 0107 amendment of 2026-11-12: ready and its platform default commit together.
            publish_platform_statement(organization_id, actor='world-provisioner')
        ready.append(organization_id)
        if on_ready is not None:
            try:
                on_ready(organization_id)
            except Exception as exc:  # noqa: BLE001 - one company's failure never stops the pass
                log.warning('Company ready callback failed: company=%s reason=%s', str(organization_id)[:8],
                            type(exc).__name__)
    return ready


def start(keys, world_id, stop=None, on_ready=None, retry=None):
    """Run passes on a daemon thread until ``stop`` is set; each pass also retries failed attaches."""
    stop = stop or threading.Event()

    def loop():
        from django.db import connections
        while not stop.wait(PASS_SECONDS):
            try:
                provision_pending(keys, world_id, on_ready)
                if retry is not None:
                    retry.retry_due()
            except Exception as exc:  # noqa: BLE001 - the loop must outlive a database hiccup
                log.warning('World provisioning pass failed: %s', type(exc).__name__)
            # Close this thread's handles after each pass. An exited thread
            # otherwise keeps an idle backend until garbage collection, and a
            # stopped source then fails its quietness check.
            try:
                connections.close_all()
            except Exception as exc:  # noqa: BLE001 - the next pass opens a new handle
                log.warning('World provisioning connection close failed: %s', type(exc).__name__)

    thread = threading.Thread(target=loop, name='world-provisioner', daemon=True)
    thread.start()
    return stop, thread
