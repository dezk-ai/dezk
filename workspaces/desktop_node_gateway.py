"""Desktop renewal directly against the shared node and existing guardian.

No browser heartbeat creates authority and no per-consumer publication is used.
"""
import asyncio
import math
import time
from copy import deepcopy

from aiohttp import web

from .desktop_gateway import Gateway, invoke
from .desktop_renewal import RenewableAttachment
from .errors import ProviderDenied


def renewal_due(attachment, now):
    """Whether the monitor renews a viewer lease now.

    A renewal cannot pass the node lease of the login (about 30 seconds), so while that
    lease keeps the expiry under 20 seconds, a renewal at each 0.25-second tick only
    repeats itself; each renewal also gives one outcome to the audit sink (445
    in 4 minutes from one desktop). Renew once in 10 seconds then, or at once when 5
    seconds remain."""
    if attachment.sequence == 0:
        return True
    left = attachment.expires - now
    if left >= 20:
        return False
    return left < 5 or now - getattr(attachment, 'renewed_at', -math.inf) >= 10


class NodeDesktopGateway(Gateway):
    def new_attachment(self, binding):
        return RenewableAttachment(binding)

    def input_received(self, attachment):
        attachment.last_input = time.monotonic()

    def placement_ready(self, attachment):
        # Preparation has its own finite reservation. A confirmed first window
        # starts its presentation cap, still bounded by its real host grant.
        if attachment.closed or time.monotonic() >= attachment.expires:
            raise ProviderDenied('Desktop preparation expired before placement.')
        attachment.expires = time.monotonic() + 30
        attachment.renewal_binding = {
            'owner': deepcopy(attachment.binding['owner']),
            'generation': attachment.placement['generation'],
            'window': attachment.placement['window'],
            'attachment': attachment.identifier,
        }

    async def valid(self, attachment):
        if attachment.closed:
            return False
        now = time.monotonic()
        if now >= attachment.started + 1800:
            attachment.end_reason = 'session-limit'
            return False
        if now >= attachment.last_input + 300:
            attachment.end_reason = 'idle'
            return False
        if attachment.placement is None:
            # There is no viewer lease to renew yet. Only current trusted node
            # authority for the exact same login may keep bounded preparation live.
            if now >= attachment.expires:
                attachment.end_reason = 'expired'
                return False
            current = await self.registry_call('session', attachment.binding['session_digest'])
            if (not self.binding_matches(attachment.binding, current)
                    or type(current.get('deadline')) not in (int, float)
                    or not math.isfinite(current['deadline'])
                    or time.time() >= current['deadline']):
                attachment.end_reason = 'authority-unavailable'
                return False
            if attachment.closed or time.monotonic() >= attachment.expires:
                return False
            attachment.binding.update(current)
            return True
        current = await super().valid(attachment)
        if not current and not attachment.closed:
            attachment.end_reason = 'authority-unavailable'
        return current

    async def renew(self, attachment):
        if not await self.valid(attachment):
            raise ProviderDenied('Desktop authority expired before renewal.')
        async with attachment.backend_lock:
            if attachment.closed or time.monotonic() >= attachment.expires:
                raise ProviderDenied('Desktop is closing.')
            current = await asyncio.to_thread(self.registry.checked, attachment.binding)
            payload = {**attachment.renewal_binding,
                'binding': current, 'slot': attachment.admission_claim['slot'],
                'sequence': attachment.sequence + 1,
                'session_limit': attachment.started_wall + 1800,
                'idle_deadline': time.time() + max(0, attachment.last_input + 300 - time.monotonic())}
            result = await invoke(self.backend, 'renew_node_desktop', attachment.placement, payload)
            # The guardian has independently checked current node authority and
            # recorded the exact installed channel deadline before replying.
            if (attachment.closed or time.monotonic() >= attachment.expires
                    or result.get('sequence') != payload['sequence']
                    or result.get('deadline', 0) <= time.monotonic()):
                raise ProviderDenied('Desktop renewal was not confirmed.')
            await asyncio.to_thread(self.registry.checked, current)
            attachment.binding = current
            attachment.placement['deadline'] = result['deadline']
            attachment.expires = min(result['deadline'], time.monotonic() + current['deadline'] - time.time())
            attachment.sequence = result['sequence']
            attachment.renewed_at = time.monotonic()

    def binding_matches(self, first, second):
        # Freshness and its evidence revision can advance without replacing the
        # authenticated login that owns this attachment and its cleanup.
        fields = ('owner', 'session_digest', 'epoch', 'policy_revisions', 'csrf', '_revision')
        return all(key in first and key in second and first[key] == second[key] for key in fields)

    async def retirement_scope(self, attachment):
        # An explicit release keeps the current resource shutdown policy.
        # Viewer expiry alone must not destroy independently eligible compute.
        # Before the first renewal the guardian has no slot-bound viewer receipt.
        # Use the ordinary sibling-aware fence path if that initial window expires.
        if attachment.placement is not None and attachment.sequence == 0:
            return await super().retirement_scope(attachment)
        if attachment.end_reason is not None and attachment.admission_claim is not None:
            from .node_authority import unsupported_destinations
            from .node_authority_runtime import current_company_binding, read_node_owner
            try:
                reader = self.registry
                owner = attachment.binding['owner']
                binding = await asyncio.to_thread(
                    current_company_binding, reader.path, launch=reader.binding,
                    server_uid=reader.server_uid, tenant=owner['tenant'],
                    refusal='Node desktop owner unavailable.')
                value = await asyncio.to_thread(read_node_owner, reader.path,
                    binding=binding, server_uid=reader.server_uid, owner=owner)
                policy = value['policy']
                if (not unsupported_destinations(policy['destinations']) and not policy['obligations'] and not policy['resource_ceilings']
                        and {'bot:dispatch', 'desktop:window'}.intersection(policy['operations'])):
                    return 'channel'
            except ProviderDenied as exc:
                if getattr(exc, 'retryable', False) is True:
                    return 'channel'  # Closure grants nothing; the guardian retains its original cap.
        return await super().retirement_scope(attachment)

    async def monitor(self):
        while True:
            await asyncio.sleep(.25)
            for item in list(self.attachments.values()):
                try:
                    valid = await self.valid(item)
                    if valid and item.consumed and item.placement is not None:
                        if renewal_due(item, time.monotonic()):
                            await self.renew(item)
                except Exception as exc:
                    if getattr(exc, 'retryable', False) is True and time.monotonic() < item.expires:
                        continue  # No extension; input checks still require a current node read.
                    item.end_reason = item.end_reason or 'renewal-uncertain'
                    valid = False
                if not valid:
                    await self.close(item)

    # Keep the existing UI status vocabulary and its deadline calculations.
    async def status(self, request):
        binding = await self.authenticate(request, csrf=request.method == 'POST')
        if request.method == 'POST':
            await self.body(request)
        item = self.attachments.get(binding['session_digest'])
        if item is None:
            return web.json_response({'state': 'idle', 'renewable': True})
        if not await self.valid(item):
            await self.close(item)
            return web.json_response({'state': item.end_reason or 'expired', 'renewable': True})
        return web.json_response({'state': 'attached' if item.consumed else 'ready', 'renewable': True,
                                 'expires_in': max(0, item.expires - time.monotonic()),
                                 'idle_in': max(0, item.last_input + 300 - time.monotonic()),
                                 'session_in': max(0, item.started + 1800 - time.monotonic()),
                                 'renewal_sequence': item.sequence})
