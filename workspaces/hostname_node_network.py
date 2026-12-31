"""Node-owned hostname application using the existing generation egress stack.

Use a dedicated root with no legacy network guardian. Retired generations never
reopen. Packet and gateway deadlines remain independent of this controller.
`NodeNetworkRestrictions` is the conservative host network restriction path;
it never grants or reapplies authority.
"""

import os
import time
from typing import NamedTuple
from uuid import uuid4

from . import browser_network
from .admission_owner import owner_checked
from .errors import ProviderDenied
from .hostname_egress_generation_policy import GenerationPolicyLifecycle
from .hostname_egress_runtime import generation_context, receipt
from .hostname_policy import HostnamePolicyError, delta, widens
from .node_authority import NodeAuthorityDocument, checked_hostname_policy, _integer
from .node_authority_runtime import DurableNodeAuthority

# The node authorities whose barrier and rollback floor are durable: the PostgreSQL journal of this host.
# A lifecycle's class can trust another node authority with its own stores (`GenerationPolicyLifecycle.node_authorities`).
TRUSTED_NODE_AUTHORITIES = (DurableNodeAuthority,)


def trusted_node_authorities(lifecycle):
    """:data:`TRUSTED_NODE_AUTHORITIES` and the node authorities that the class of `lifecycle` trusts."""
    return (*TRUSTED_NODE_AUTHORITIES, *type(lifecycle).node_authorities)


# ADR 0120 observe mode: the compiled candidate a generation's services
# evaluate beside the enforced policy. The file sits in the generation's
# transport state root; the services read it (S10) and never admit by it.
OBSERVED_POLICY_FILE = 'observed-policy.json'
MAX_OBSERVED_BYTES = 256 * 1024


# ADR 0121: the fields a pure widening leaves byte-identical. Address rules
# and the platform's own denials and mediation are outside the in-place path;
# any change to them fences as before.
UNCHANGED_IN_WIDENING = ('mode', 'platform_revision', 'public_suffix_digest', 'platform_denials',
                         'mandatory_mediation', 'address_allows', 'address_restrictions',
                         'address_locks', 'address_platform_denials', 'mandatory_address_mediation')
MAX_WIDENING_INSTANTS = 32


def _rule_boundaries(policy):
    for field in ('allows', 'restrictions', 'locks', 'platform_denials', 'mandatory_mediation',
                  'address_allows', 'address_restrictions', 'address_locks',
                  'address_platform_denials', 'mandatory_address_mediation'):
        for rule in policy[field]:
            for value in (rule['starts_at'], rule['expires_at']):
                if value is not None:
                    yield value


def pure_widening(installed, candidate, *, at):
    """Whether ``candidate`` admits everything ``installed`` admits, for as
    long as ``installed`` can be enforced, and adds at least one hostname.

    ADR 0121: the Django-free ADR 0120 delta compares the two compiled
    documents at ``at`` and at every rule boundary before the installed
    document expires. Any restriction, refusal, other finding class, mode or
    address or platform change, shorter expiry, or invalid comparison is not a
    pure widening, and the caller fences as before. An application guard.
    """
    try:
        if installed == candidate or candidate['expires_at'] < installed['expires_at']:
            return False
        if any(installed[field] != candidate[field] for field in UNCHANGED_IN_WIDENING):
            return False
        if installed['mode'] == 'none':
            return False
        end = min(installed['expires_at'], candidate['expires_at'])
        instants = {at} | {value for policy in (installed, candidate)
                           for value in _rule_boundaries(policy) if at < value < end}
        if len(instants) > MAX_WIDENING_INSTANTS:
            return False
        added = False
        for instant in sorted(instants):
            result = delta({'subject': installed}, {'subject': candidate}, at=instant)
            counts = result['counts']
            if (result['refused'] or result['truncated']
                    or any(value for name, value in counts.items() if name != 'new-hostname')):
                return False
            added = added or counts['new-hostname'] > 0
        return added
    except (HostnamePolicyError, KeyError, TypeError, ValueError):
        return False


def _open_dns(state, milliseconds):
    browser_network.nft(state, 'flush set inet browser dns\nflush set ip hostname_dns clients\n'
                        'flush set inet browser hostname_clients\n'
                        + browser_network.dns_interception_rules(milliseconds), timeout=1)


def _open_address(state, milliseconds):
    browser_network.nft(
        state,
        'flush set inet browser address_clients\n'
        + browser_network.address_interception_rules(milliseconds),
        timeout=1,
    )


class _StartPlan(NamedTuple):
    key: tuple
    subject: str
    context: dict
    applied: object
    policy: dict
    all_fences: int
    subject_change: int


class NodeHostnameNetwork:
    def __init__(self, node, lifecycle, *, clock=time.time, open_dns=_open_dns,
                 open_address=_open_address):
        if (not isinstance(lifecycle, GenerationPolicyLifecycle) or not isinstance(node, trusted_node_authorities(lifecycle))
                or lifecycle.binding_store is None or lifecycle.window_audit_store is None
                or not callable(clock) or not callable(open_dns)
                or not callable(open_address)):
            raise ProviderDenied('Complete node hostname dependencies required.')
        self.node, self.lifecycle = node, lifecycle
        self.clock, self.open_dns, self.open_address = clock, open_dns, open_address
        self._policies = None
        self._expires = 0
        self._observed = {}
        self._observed_checked = set()
        self._widenings = {}
        self._all_fences = 0
        self._subject_changes = {}
        self._starting = set()

    def _widens(self, installed, candidate, at):
        """Cached pure_widening: the result covers the installed document's
        whole validity, so it holds for every later instant inside it."""
        key = (installed['digest'], candidate['digest'])
        if key not in self._widenings:
            if len(self._widenings) >= 256:
                self._widenings.clear()
            self._widenings[key] = pure_widening(installed, candidate, at=at)
        return self._widenings[key]

    def _keeps(self, context, raw, at):
        """Whether an active generation may keep running under its installed
        policy when the subject's node policy becomes ``raw`` (ADR 0121)."""
        if raw is None or not self._active(context):
            return False
        try:
            installed = self.lifecycle.store.require(context, now=at)
            candidate = checked_hostname_policy(raw)
        except ProviderDenied:
            return False
        if candidate['mode'] != context['mode']:
            return False
        return self._widens(installed, candidate, at)

    def _mode(self, mode):
        return self.lifecycle.for_mode(mode)

    def _fence(self, context):
        try:
            return self._mode(context['mode']).fence(context)
        finally:
            try:
                # Audit cleanup is still attempted when physical cleanup is unconfirmed.
                self.lifecycle.window_audit_store.fence(
                    owner=context['owner'], generation=context['generation'])
            finally:
                # A fenced generation evaluates no candidate. Its row may be
                # pruned next, after which no observation change reaches its
                # root, so the file goes now (iteration 455 left one behind).
                self._remove_observed(context)

    def _observed_checked_against(self, subject, enforced, observed, now):
        """Refuse an observed candidate that admits anything the enforced
        policy denies: observation never admits a flow (ADR 0120 test 16).
        An application guard; the services never read the candidate to admit."""
        if observed is None:
            return
        if enforced is None:
            raise ProviderDenied('Observed candidate requires an enforced policy.')
        if len(observed) > MAX_OBSERVED_BYTES:
            raise ProviderDenied('Observed candidate is too large.')
        key = (enforced, observed)
        if key in self._observed_checked:
            return
        candidate = checked_hostname_policy(observed)
        if not candidate['evaluated_at'] <= now < candidate['expires_at']:
            raise ProviderDenied('Observed candidate expired.')
        try:
            result = delta({subject: checked_hostname_policy(enforced)}, {subject: candidate}, at=now)
        except HostnamePolicyError as exc:
            raise ProviderDenied('Observed candidate is invalid.') from exc
        if widens(result) or result['refused']:
            raise ProviderDenied('Observed candidate widens policy.')
        if len(self._observed_checked) >= 1024:
            self._observed_checked.clear()
        self._observed_checked.add(key)

    def _generation_root(self, context):
        root = self.lifecycle.world_root
        if root is None:
            return None
        return root / 'transport' / context['context_digest'][:32]

    def _remove_observed(self, context):
        """Remove the generation's observed candidate file; a missing file or root is fine."""
        root = self._generation_root(context)
        if root is None:
            return
        try:
            for name in (OBSERVED_POLICY_FILE, OBSERVED_POLICY_FILE + '.tmp'):
                (root / name).unlink(missing_ok=True)
        except NotADirectoryError:
            return
        except OSError as exc:
            raise ProviderDenied('Observed candidate could not be removed.') from exc

    def _active(self, context):
        """True when the stored row for `context` is an active generation."""
        row = self.lifecycle.store.row_state(context['owner']['workspace'], context['generation'])
        return row == (context['context_digest'], 'active')

    def _write_observed(self, context):
        """Write or remove the generation's observed candidate file. Only a
        live generation root (one its services created, whose row is still
        active) gets the file; a fenced generation's root loses it. The bytes
        are the canonical compiled document, which carries its digest."""
        root = self._generation_root(context)
        if root is None or not root.is_dir():
            return
        raw = self._observed.get(context['owner']['subject'])
        if raw is None or not self._active(context):
            self._remove_observed(context)
            return
        target = root / OBSERVED_POLICY_FILE
        try:
            temporary = root / (OBSERVED_POLICY_FILE + '.tmp')
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                os.write(descriptor, raw)
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            os.replace(temporary, target)
        except OSError as exc:
            raise ProviderDenied('Observed candidate could not be written.') from exc

    def apply(self, document):
        """Network component of installation; node.install owns the final read barrier."""
        if type(document) is not NodeAuthorityDocument or document.binding != self.node.binding:
            raise ProviderDenied('Node hostname assignment conflicts.')
        now = int(self.clock() * 1000)
        policies = {policy.subject: policy.hostname_policy for policy in document.policies}
        observed = {policy.subject: policy.observed_policy for policy in document.policies
                    if policy.observed_policy is not None}
        for raw in policies.values():
            if raw is not None:
                policy = checked_hostname_policy(raw)
                if not policy['evaluated_at'] * 1000 <= now < policy['expires_at'] * 1000:
                    raise ProviderDenied('Node hostname policy expired.')
        if now >= document.expires_at_ms:
            raise ProviderDenied('Node hostname authority expired.')
        for subject, raw in observed.items():
            self._observed_checked_against(subject, policies.get(subject), raw, now // 1000)
        store = self.lifecycle.store
        with store.lifecycle_lock():
            pending = store.pending_denial(document.binding.tenant)
            # A subject leaving the published policy set must retire only that
            # subject's network bindings. The tenant-wide denial and a shorter
            # node deadline still require cleanup of every generation.
            all_subjects = (self._policies is None or document.expires_at_ms < self._expires or bool(pending))
            changed_subjects = set()
            if self._policies is not None:
                missing = object()
                changed_subjects = {subject for subject in self._policies.keys() | policies.keys()
                                    if self._policies.get(subject, missing) != policies.get(subject, missing)}
            if all_subjects:
                self._all_fences += 1
            for subject in changed_subjects:
                self._subject_changes[subject] = self._subject_changes.get(subject, 0) + 1
            if all_subjects or changed_subjects:
                errors = []
                for context in store.tenant_contexts(document.binding.tenant):
                    if not all_subjects and context['owner']['subject'] not in changed_subjects:
                        continue
                    # ADR 0121: a pure widening keeps the generation under its
                    # installed policy; the next dispatch adopts the wider one.
                    if not all_subjects and self._keeps(
                            context, policies.get(context['owner']['subject']), now // 1000):
                        continue
                    try:
                        result = self._fence(context)
                        if result != receipt(context, 'absent'):
                            raise ProviderDenied('Node hostname cleanup unconfirmed.')
                    except Exception as exc:
                        errors.append(exc)
                        continue
                    # Absence is confirmed, so the next install need not fence
                    # this generation again; a failed prune only keeps the row.
                    try:
                        store.prune_fenced(context)
                    except ProviderDenied:
                        pass
                if errors:
                    raise ProviderDenied('Node hostname cleanup unconfirmed.') from errors[0]
            store.allow_tenant(document.binding.tenant, document.restriction_high_water)
            # The observed candidate changes nothing a generation enforces, so
            # it fences nothing: the file is replaced in place for every live
            # generation of the tenant, and removed when observation ends.
            if observed != self._observed:
                self._observed = observed
                for context in store.tenant_contexts(document.binding.tenant):
                    self._write_observed(context)
            self._policies, self._expires = policies, document.expires_at_ms
        return True

    def _authority(self, state):
        owner_checked(state['owner'])
        if state['owner']['tenant'] != self.node.binding.tenant:
            raise ProviderDenied('Node hostname owner unavailable.')
        # One local critical section: policy and applied receipt cannot mix revisions.
        with self.node._lock:
            applied = self.node.applied()
            subject = self.node.policy(state['owner']['subject'])
        if subject.hostname_policy is None:
            raise ProviderDenied('No node hostname policy.')
        policy = checked_hostname_policy(subject.hostname_policy)
        now = int(self.clock())
        deadline = min(applied.expires_at_ms // 1000, policy['expires_at'])
        if policy['mode'] == 'none' or not policy['evaluated_at'] <= now < deadline:
            # A test install, 2026-11-17 18:30: the refusal alone did not say which bound failed. The log names
            # it, with each time relative to now; it holds no hostname, session or policy content.
            import logging
            logging.getLogger(__name__).warning(
                'Node hostname policy denial: generation=%s mode=%s evaluated_in=%s document_expires_in=%s '
                'policy_expires_in=%s', state.get('generation'), policy['mode'], policy['evaluated_at'] - now,
                applied.expires_at_ms // 1000 - now, policy['expires_at'] - now)
            raise ProviderDenied('Node hostname policy denies access.')
        return applied, policy, now, deadline

    def _same_start_authority(self, plan, applied, policy):
        same_or_newer = (applied == plan.applied or applied.revision > plan.applied.revision)
        return (same_or_newer
                and applied.binding == plan.applied.binding
                and applied.restriction_high_water == plan.applied.restriction_high_water
                and applied.expires_at_ms >= plan.applied.expires_at_ms
                and policy == plan.policy
                and self._all_fences == plan.all_fences
                and self._subject_changes.get(plan.subject, 0) == plan.subject_change)

    def _prepare_start(self, state):
        from .hostname_policy_binding import HostnamePolicyBindingError
        base = self.lifecycle
        with base.store.lifecycle_lock():
            applied, policy, _now, _deadline = self._authority(state)
            context = generation_context(state, policy['mode'])
            key = (context['owner']['workspace'], context['generation'])
            if key in self._starting:
                raise ProviderDenied('Node hostname generation start is already active.')
            try:
                base.binding_store.require_generation_open(
                    owner=context['owner'], generation=context['generation'])
            except HostnamePolicyBindingError as exc:
                raise ProviderDenied('Node hostname generation is retired.') from exc
            base.store.check_installable(context, policy)
            subject = context['owner']['subject']
            plan = _StartPlan(
                key, subject, context, applied, policy,
                self._all_fences, self._subject_changes.get(subject, 0),
            )
            self._starting.add(key)
            return plan

    def _start_services(self, state, plan):
        self._mode(plan.policy['mode']).runtime.start(state)

    def _abort_start(self, plan):
        with self.lifecycle.store.lifecycle_lock():
            try:
                self._fence(plan.context)
            finally:
                self._starting.discard(plan.key)

    def _finish_start(self, state, plan):
        base = self.lifecycle
        with base.store.lifecycle_lock():
            try:
                applied, policy, now, deadline = self._authority(state)
                if not self._same_start_authority(plan, applied, policy):
                    raise ProviderDenied('Node hostname authority changed during start.')
                context = plan.context
                window = str(uuid4())
                base.store.install_compiled(context, policy)
                self._write_observed(context)
                base.window_audit_store.reserve(policy, owner=state['owner'], generation=state['generation'],
                    window=window, expires_at=deadline, now=now)
                binding = base.binding_store.install(policy, owner=state['owner'], generation=state['generation'],
                    window=window, window_expires_at=deadline, now=now)
                base.window_audit_store.activate(policy, binding)
                if self.node.applied() != applied:
                    raise ProviderDenied('Node hostname authority changed during start.')
                milliseconds = int((deadline - self.clock()) * 1000)
                if milliseconds <= 0:
                    raise ProviderDenied('Node hostname startup expired.')
                self.open_dns(state, milliseconds)
                if any(rule['protocol'] == 'tcp' for rule in policy['address_allows']):
                    self.open_address(state, milliseconds)
                # The read after the effect closes a concurrent restriction before reporting readiness.
                if self.node.applied() != applied:
                    raise ProviderDenied('Node hostname authority changed during start.')
                return receipt(context, 'ready')
            except Exception:
                self._fence(plan.context)
                raise
            finally:
                self._starting.discard(plan.key)

    def start(self, state):
        plan = self._prepare_start(state)
        try:
            self._start_services(state, plan)
        except BaseException:
            self._abort_start(plan)
            raise
        return self._finish_start(state, plan)

    def renew(self, state):
        base = self.lifecycle
        with base.store.lifecycle_lock():
            applied, policy, now, deadline = self._authority(state)
            context = generation_context(state, policy['mode'])
            try:
                installed = base.store.require(context, now=now)
                if installed != policy:
                    # ADR 0121: a generation awaiting its next dispatch keeps
                    # renewing under its installed policy while the node policy
                    # is a pure widening of it; anything else fences.
                    if not self._widens(installed, policy, now):
                        raise ProviderDenied('Node hostname generation policy changed.')
                    policy = installed
                    deadline = min(deadline, installed['expires_at'])
                current = base.binding_store.current(policy, owner=state['owner'],
                    generation=state['generation'], now=now)
                binding = base.binding_store.renew(policy, owner=state['owner'], generation=state['generation'],
                    window=current['window'], window_expires_at=deadline, now=now)
                base.window_audit_store.renew(policy, binding)
                if self.node.applied() != applied:
                    raise ProviderDenied('Node hostname renewal changed.')
                milliseconds = int((deadline - self.clock()) * 1000)
                if milliseconds <= 0:
                    raise ProviderDenied('Node hostname renewal expired.')
                self.open_dns(state, milliseconds)
                if any(rule['protocol'] == 'tcp' for rule in policy['address_allows']):
                    self.open_address(state, milliseconds)
                if self.node.applied() != applied:
                    raise ProviderDenied('Node hostname renewal changed.')
                return receipt(context, 'ready')
            except Exception:
                self._fence(context)
                raise

    def adopt(self, state):
        """Apply a pending pure widening to a running generation at a dispatch
        boundary (ADR 0121), without a fence.

        The generation keeps its namespace, services, packets and open
        connections. Its policy store row takes the wider policy, a successor
        access window is bound and activated under it, and the window store
        gives the succession to the audit sink. The predecessor window stays valid, unrenewed,
        for the connections and mappings it admitted. Returns ``'adopted'`` or
        ``'unchanged'``; any failure, or a node policy that is not a pure
        widening of the installed one, fences the generation and raises.
        """
        base = self.lifecycle
        with base.store.lifecycle_lock():
            applied, policy, now, deadline = self._authority(state)
            context = generation_context(state, policy['mode'])
            try:
                installed = base.store.require(context, now=now)
                if installed == policy:
                    return 'unchanged'
                if not self._widens(installed, policy, now):
                    raise ProviderDenied('Node hostname generation policy changed.')
                owner, generation = state['owner'], state['generation']
                current = base.binding_store.current(installed, owner=owner, generation=generation, now=now)
                successor = str(uuid4())
                base.window_audit_store.reserve(policy, owner=owner, generation=generation,
                    window=successor, expires_at=deadline, now=now)
                base.store.succeed(context, installed['digest'], policy)
                binding = base.binding_store.succeed(installed, policy, owner=owner, generation=generation,
                    window=current['window'], successor=successor, window_expires_at=deadline, now=now)
                base.window_audit_store.activate(policy, binding)
                base.window_audit_store.succeed(installed, policy, owner=owner, generation=generation,
                    predecessor=current['window'], successor=successor, now=now)
                if self.node.applied() != applied:
                    raise ProviderDenied('Node hostname authority changed during adoption.')
                return 'adopted'
            except Exception:
                self._fence(context)
                raise

    def fence(self, state):
        """Retire using retained host context, even when current node authority expired."""
        owner_checked(state['owner'])
        if state['owner']['tenant'] != self.node.binding.tenant:
            raise ProviderDenied('Node hostname owner unavailable.')
        with self.lifecycle.store.lifecycle_lock():
            # One keyed row, not a decode of every generation of the node.
            context = self.lifecycle.store.generation_context(
                state['owner']['workspace'], state['generation'])
            if context is None or context['owner'] != state['owner']:
                raise ProviderDenied('Node hostname generation unavailable.')
            return self._fence(context)


class NodeNetworkRestrictions:
    def __init__(self, node, lifecycle):
        if not isinstance(lifecycle, GenerationPolicyLifecycle) or not isinstance(node, trusted_node_authorities(lifecycle)):
            raise ProviderDenied('Trusted node and generation network lifecycle required.')
        self.node, self.lifecycle = node, lifecycle

    def require_revision(self, revision):
        _integer(revision, 1)
        errors = []
        try:
            self.node.require_revision(revision)
        except Exception as exc:
            # A failed node journal must not skip physical network withdrawal.
            errors.append(exc)
        store = self.lifecycle.store
        with store.lifecycle_lock():
            try:
                store.deny_tenant(self.node.binding.tenant, revision)
            except Exception as exc:
                errors.append(exc)
            contexts = store.tenant_contexts(self.node.binding.tenant)
            for context in contexts:
                try:
                    result = self.lifecycle.for_mode(context['mode']).fence({
                        'owner': context['owner'], 'generation': context['generation']})
                    if result != receipt(context, 'absent'):
                        raise ProviderDenied('Generation network absence unconfirmed.')
                except Exception as exc:
                    errors.append(exc)
                if self.lifecycle.window_audit_store is not None:
                    try:
                        self.lifecycle.window_audit_store.fence(
                            owner=context['owner'], generation=context['generation'])
                    except Exception as exc:
                        errors.append(exc)
        if errors:
            raise ProviderDenied('Node network restriction cleanup is unconfirmed.') from errors[0]
