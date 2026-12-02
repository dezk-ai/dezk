"""Connect desktop tickets to ADR 0021's durable exclusive admission slot.

Registry checks are application guards. Retirement comes from the trusted host
adapter; a timeout or later generation alone cannot release the durable slot.
Each operation opens its own SQLite connection for gateway worker threads.
"""
from .dispatch_queue import WorkspaceAdmission
from .admission_owner import owner_checked
from .controller_selection import admission_records
from .firecracker import ProviderDenied


class DesktopAdmission:
    def __init__(self, path, registry, generation, fenced, *, prepare=None, abort=None,
                 previous_fenced=None, recover=None, window_policy=None, coexisting=None,
                 guard=None, first_boot=None, prepare_bound=None, controller=None):
        self.controller = controller
        self.path, self.registry = path, registry
        self.generation, self.fenced = generation, fenced
        if prepare is not None and prepare_bound is not None:
            raise ValueError('Choose one desktop preparation adapter.')
        if (prepare is None and prepare_bound is None) != (abort is None):
            raise ValueError('Desktop preparation requires a matching cleanup adapter.')
        self.prepare_host, self.abort_host = prepare, abort
        self.prepare_bound = prepare_bound
        self.previous_fenced = previous_fenced
        self.recover_host = recover
        self.window_policy = window_policy
        self.coexisting = coexisting or (lambda claim: False)
        self.first_boot = first_boot
        if guard is not None and not callable(guard):
            raise ProviderDenied('Desktop admission guard is invalid.')
        # A launch service's guard of the owner (``guard(owner)``), or None: a refusal stops the desktop before its slot.
        self.guard = guard

    def admit_desktop(self, binding):
        """Apply the launch service's guard, if any, before allocating a desktop slot."""
        if self.guard is None:
            return None
        owner = binding.get('owner')
        owner_checked(owner)
        return self.guard(owner)

    def policy(self):
        from .desktop_window_policy import DesktopWindowPolicyBroker
        if not callable(self.window_policy):
            raise ProviderDenied('Trusted desktop window policy is unavailable.')
        broker = self.window_policy()
        if not isinstance(broker, DesktopWindowPolicyBroker):
            raise ProviderDenied('Trusted desktop window policy is unavailable.')
        return broker

    def queue(self, binding=None):
        return WorkspaceAdmission(self.path, records=admission_records(self.controller, self.path),
            eligible=lambda owner, action, context: (
                binding is not None and owner == binding['owner']
                and action == 'acquire-desktop' and self.registry.current(binding)),
            generation=self.generation, fenced=self.fenced,
            coexisting=self.coexisting)

    def retirement_scope(self, claim):
        """Choose channel retirement only while the sibling bot remains admitted."""
        queue = self.queue()
        try:
            current = queue.channel(claim['owner'], 'desktop')
            if current is None or any(current[key] != claim.get(key)
                    for key in ('owner', 'generation', 'slot', 'kind')):
                raise ProviderDenied('Desktop admission changed before retirement.')
            return 'channel' if queue.channel(claim['owner'], 'bot') is not None else 'generation'
        finally:
            queue.close()

    def acquire(self, binding):
        self.admit_desktop(binding)
        if self.first_boot is not None and self.generation(binding['owner']) == 0:
            if not self.registry.current(binding):
                raise ProviderDenied('Desktop authority is stale.')
            self.first_boot(binding)
        queue = self.queue(binding)
        try:
            previous = queue.workspace(binding['owner'])
            if previous is not None and previous['slot'] is not None and previous['kind'] == 'desktop':
                # Recovery may retire only a proven fenced desktop placement.
                # An active or uncertain bot admission is never reclaimed here.
                sibling = queue.channel(binding['owner'], 'bot')
                proof = {'owner': binding['owner'], 'slot': previous['slot'],
                         'kind': 'desktop', 'generation': previous['generation']}
                expected = {**proof, 'scope': 'channel', 'fenced': True}
                # A channel the guardian already proved closed needs no host recovery;
                # recovery refuses while the guest runs, which is the normal state
                # after a viewer closes (ADR 0041).
                proven = self.fenced(proof) == expected
                if self.recover_host is not None and sibling is None and not proven:
                    with queue.workspace_lock(binding['owner']):
                        with queue.transaction():
                            self._check_recovery(queue, proof)
                        self.recover_host(dict(proof))
                        with queue.transaction():
                            self._check_recovery(queue, proof)
                fence = self.fenced(proof)
                if fence is not True and fence != expected:
                    raise ProviderDenied('Workspace retirement unconfirmed.')
                broker = self.policy()
                try:
                    broker.recover(proof)
                finally:
                    broker.store.close()
                queue.retire(binding['owner'], previous['slot'])
            return queue.acquire(binding['owner'], 'desktop')
        finally:
            queue.close()

    @staticmethod
    def _check_recovery(queue, proof, *, provider_generation=False):
        current = queue.channel(proof['owner'], 'desktop')
        if (current is None or any(current[key] != proof[key] for key in proof)
                or queue.channel(proof['owner'], 'bot') is not None
                or provider_generation and queue.current_generation(proof['owner']) != proof['generation']):
            raise ProviderDenied('Desktop recovery admission changed.')

    def recover_unplaced(self, claim):
        """Reconcile an uncertain open only after the exact host is fenced."""
        from .conversations import identifier
        owner_checked(claim.get('owner'))
        if (claim.get('kind') != 'desktop' or type(claim.get('generation')) is not int
                or claim['generation'] < 1):
            raise ProviderDenied('Exact desktop recovery claim required.')
        identifier(claim.get('slot'))
        proof = {key: claim[key] for key in ('owner', 'generation', 'slot', 'kind')}
        expected = {**proof, 'scope': 'channel', 'fenced': True}
        queue = self.queue()
        try:
            with queue.workspace_lock(claim['owner']):
                with queue.transaction():
                    self._check_recovery(queue, proof, provider_generation=True)
                fence = self.fenced(proof)
                if fence is not True and fence != expected:
                    if self.recover_host is None:
                        return False
                    # Existing recovery refuses a live or conflicting generation.
                    self.recover_host(proof)
                    fence = self.fenced(proof)
                if fence is not True and fence != expected:
                    return False
                with queue.transaction():
                    self._check_recovery(queue, proof, provider_generation=True)
                broker = self.policy()
                try:
                    broker.recover(proof)
                finally:
                    broker.store.close()
                return True
        finally:
            queue.close()

    def retire(self, claim, receipt=None):
        fence = self.fenced
        if receipt is not None:
            proof_claim = {key: claim[key] for key in ('owner', 'generation', 'slot', 'kind')}
            expected = {**proof_claim, 'scope': 'channel', 'fenced': True}
            fence = lambda proof: receipt if proof == proof_claim and receipt == expected else False
        queue = WorkspaceAdmission(self.path, records=admission_records(self.controller, self.path), eligible=lambda *args: False,
            generation=self.generation, fenced=fence, coexisting=self.coexisting)
        try:
            queue.retire(claim['owner'], claim['slot'])
            return True
        finally:
            queue.close()

    def retire_generation(self, owner, generation):
        """Retire every channel only after the whole generation is fenced."""
        queue = self.queue()
        try:
            return queue.retire_generation(owner, generation)
        finally:
            queue.close()

    def prepare(self, binding, claim):
        if self.prepare_host is None and self.prepare_bound is None:
            return claim
        queue = self.queue(binding)
        try:
            prepare = self.prepare_host
            if self.prepare_bound is not None:
                prepare = lambda current: self.prepare_bound(binding, current)
            return queue.prepare(claim, prepare, previous_fenced=self.previous_fenced)
        finally:
            queue.close()

    async def activate(self, binding, claim, effect):
        from .desktop_activation import activate
        return await activate(self, binding, claim, effect)

    def admit_window(self, binding, claim):
        """Admit one slot-bound window before preparation or RFB authority."""
        queue = self.queue(binding)
        try:
            row = queue.workspace(claim['owner'])
            if (row is None or row['slot'] != claim['slot']
                    or row['generation'] != claim['generation']
                    or row['kind'] != 'desktop' or claim['kind'] != 'desktop'
                    or binding.get('owner') != claim['owner']
                    or queue.current_generation(claim['owner']) != claim['generation']
                    or not self.registry.current(binding)):
                raise ProviderDenied('Desktop window no longer admitted.')
            broker = self.policy()
            try:
                return broker.admit(binding, claim)
            finally:
                broker.store.close()
        finally:
            queue.close()

    def finish_window(self, claim, admission, outcome, placement=None):
        """Record the exact terminal result without interpreting RFB actions."""
        if (not isinstance(admission, dict)
                or set(admission) != {'request', 'input', 'policy_input_digest',
                                      'policy_result_digest'}):
            raise ProviderDenied('Desktop window policy admission is unavailable.')
        request = admission['request']
        if request != self.policy_request(claim):
            raise ProviderDenied('Desktop window policy admission conflicts.')
        if outcome == 'confirmed':
            if (not isinstance(placement, dict) or placement.get('owner') != claim['owner']
                    or placement.get('generation') != claim['generation']):
                raise ProviderDenied('Desktop window outcome conflicts.')
            result = {name: placement[name] for name in ('owner', 'generation', 'window')}
        elif outcome in {'canceled', 'unknown'} and placement is None:
            result = None
        else:
            raise ProviderDenied('Invalid desktop window outcome.')
        broker = self.policy()
        try:
            record = broker.store.inspect(request)
            if (record['policy_input_digest'] != admission['policy_input_digest']
                    or record['decision']['result_digest'] != admission['policy_result_digest']):
                raise ProviderDenied('Desktop window policy admission conflicts.')
            return broker.finish(request, admission['input'], outcome, result, {
                'request': request, 'reason': 'desktop-window-' + outcome,
            })
        finally:
            broker.store.close()

    @staticmethod
    def policy_request(claim):
        from .desktop_window_policy import DesktopWindowPolicyBroker
        return DesktopWindowPolicyBroker.request(claim)

    def abort(self, claim):
        if self.abort_host is None:
            return
        queue = self.queue()
        try:
            with queue.transaction():
                row = queue.workspace(claim['owner'])
                if row is None or row['slot'] != claim['slot'] or row['kind'] != 'desktop':
                    raise ProviderDenied('Desktop preparation no longer owns admission.')
                self.abort_host(claim)
        finally:
            queue.close()

    @staticmethod
    def placement(claim, placement):
        if (placement['owner'] != claim['owner'] or placement['generation'] != claim['generation']
                or claim['kind'] != 'desktop'):
            raise ProviderDenied('Desktop placement differs from durable admission.')
