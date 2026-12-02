# ADR 0121: Pure Hostname Widening Without a Generation Fence

- Status: Accepted
- Date: 2026-10-01
- Decision owners: Product, runtime, security, and network policy maintainers
- Acceptance: the product owner decided on 2026-10-01 that a pure widening of a subject's hostname policy no longer fences that subject's running egress generation; this record states that decision and the mechanism chosen for it.
- Amends: ADR 0067 (not in this repository), [ADR 0026](0026-hostname-bound-workspace-egress.md), ADR 0120 (not in this repository)
- Results: widening without a fence (not in this repository)

## Hostname window archive amendment, 2026-10-16

Dezk Enterprise covers this part; it is not in this repository.

## Scope

This record decides what happens to a running workspace generation when its subject's compiled hostname policy widens.
It defines a pure widening, the point at which the generation adopts it, and the host state that records the change.
It amends the accepted rule that any changed hostname policy closes the generation's network before acknowledgement.
It does not change restrictions, expiry, revocation, suspension, node authority loss, or tenant restriction barriers.
It does not change the ADR 0026 modes, the address and port rules of ADR 0089, or the platform denials and mandatory mediation.
It does not apply a mode change, an address rule change, or a platform change in place.
It does not apply a widening to an offline generation.
It does not decide when a desktop viewer without a bot dispatch adopts a widening.
It does not change the security claim, authorize a deployment, or claim microVM qualification.

## Context

`NodeHostnameNetwork.apply` fences every generation of a subject whose compiled hostname policy bytes change.
That follows ADR 0067: a changed hostname policy closes existing generation networks before acknowledgement.
Since an internal change the chat host then ends the held bot session and boots a fresh workspace generation on the next turn, with the reason `network-fenced`.
In one test, that path cost 9.9 s of preparation for the next turn, of which the fence wait was 6.3 s and the boot 3.5 s.
The observed cost per approval is a fresh workspace boot of about 10 to 15 s, and the held guest loses its open connections and its in-memory state.
An approved egress request is a pure widening by construction: it adds one hostname grant on port 443 and removes nothing.

The generation stack binds one compiled policy to each generation.
`GenerationHostnamePolicyStore` pins one policy row per generation, and the services read it for every DNS question and every direct-address connection.
`HostnamePolicyBindingStore` binds one access window to one policy digest.
Every DNS mapping, connection record, and gateway audit record carries the window and the policy digest that admitted it.
`binding_covers` requires the same policy digest, so a window cannot change its policy without invalidating what it admitted.
The pass-through gateway cached the policy it read when the services started.
The synthetic address allocator gives each hostname, generation, and window its own address pair, so a new window issues new synthetic addresses.

An in-place replacement of the pinned policy under the same window is therefore unsafe.
It would orphan every mapping and open connection, or their evidence would name a policy that did not admit them.
A successor window in the same generation is feasible.
The binding store already keeps a per-generation window history, and every admission path takes its policy and window as explicit arguments.

ADR 0067 also says that a widening does not expand an already admitted run.
A node network has no run boundary of its own; its generation serves bot dispatches, idle periods, and a desktop viewer.
The bot dispatch path has a boundary: `ChatHost.prepare` runs before each turn's dispatch.

## Decision

### Pure widening

A candidate compiled policy is a pure widening of a generation's installed policy when every condition below holds.

- The two documents differ.
- The mode is the same, and it is not `none`.
- The platform revision, public suffix digest, platform denials, and mandatory mediation are byte-identical.
- The address allows, address restrictions, address locks, address platform denials, and mandatory address mediation are byte-identical.
- The candidate's expiry is not earlier than the installed policy's expiry.
- The ADR 0120 delta, `workspaces.hostname_policy.delta({s: installed}, {s: candidate}, at=t)`, is evaluated at the current time and at every rule boundary of either document before the earlier expiry, at most 32 instants.
- At every instant the result is not refused and not truncated, and every finding class other than `new-hostname` counts zero.
- At least one instant reports a `new-hostname` finding.

Any `restriction` finding, any other finding class, any comparison error, and any unknown or invalid input make the candidate not a pure widening.
A change that adds one hostname and removes another is therefore not a pure widening.
A change with no finding at all, such as a revision or validity refresh, is not a pure widening and fences as before.
The comparison is made against the policy the generation enforces, not against the previous node document.
The check is `pure_widening` in `workspaces/hostname_node_network.py`.
Its result for one pair of digests is cached, because it covers the installed document's whole remaining validity.

### What happens at acknowledgement

A node document that purely widens a subject's policy no longer fences that subject's running generations.
The node acknowledges the document after its other enforcement, as before.
Each running generation keeps enforcing the policy it was admitted under.
`renew` continues that generation's current window under its installed policy while the node policy remains a pure widening of it.
Its renewal deadline is the earlier of the node document deadline and the installed policy's expiry.
A later document is again compared with the installed policy, and anything that is not a pure widening of it fences before acknowledgement.

### When the wider policy takes effect

The wider policy takes effect in the same generation at the next dispatch boundary.
`ChatHost.prepare` calls `NodeNetworkWorld.adopt(state)` before it decides whether to join a running generation.
The world calls `NodeHostnameNetwork.adopt(state)` with its own tracked trusted state; the guest, the model, and the request supply nothing.
The adoption re-reads current node authority and the installed policy under the lifecycle lock.
If the node policy is not a pure widening of the installed policy, the adoption fences the generation, and the turn re-prepares through the path.
The adoption does not run during a dispatch, so an admitted run is never widened.
This keeps the ADR 0067 rule that a widening does not expand an already admitted run.

### How a generation adopts a widening

The adoption keeps the generation's namespace, closed services, packet rules, DNS authority, and open connections.
It runs these steps in order under the lifecycle lock.

1. It reserves capacity in the window store for a new successor window under the wider policy.
2. It replaces the generation's policy row with the wider policy and keeps the predecessor in `superseded_policies`.
3. It binds the successor window as the generation's current window and keeps the predecessor binding in `superseded_windows`.
4. It activates the successor window in the window store.
5. It records the succession in the window store.
6. It confirms that the applied node authority did not change during the adoption.

Any failure fences the generation and raises.
The world then stops tracking the generation, and the chat host boots a fresh one.

From the successor window onward, DNS questions are answered under the wider policy and issue mappings in the successor window.
The pass-through gateway reads the policy and window for each connection rather than once at service start.
A connection to a synthetic address mapped by the predecessor window is admitted under the predecessor window and the predecessor policy.
A connection admitted before the adoption keeps relaying under its own window and policy until its own deadline.
The predecessor window is never renewed, so it lapses at its own expiry, which bounds each mapping and connection it admitted.
A fence of the generation retires the workspace binding and ends both windows together.

A DNS question or connection that reads the stores between steps 2 and 4 sees a mismatched policy and window.
It is retried for up to 10 ms and otherwise refused; it never combines one window with another window's policy.

### Record shapes

Every connection record and gateway audit record keeps naming the window and policy digest that admitted it, with an unchanged shape.
Flows admitted by the successor window name the wider policy's digest.
Flows admitted through a predecessor mapping name the predecessor digest.
The window audit store with its `windows` and `successions` rows: Dezk Enterprise covers this part; it is not in this repository.
In the open edition the window store keeps these checks in memory, sends each window event to the audit sink and keeps no window record ([docs/editions.md](../editions.md), decision 5).

The binding store adds `superseded_windows` with the window, workspace, generation, and the predecessor's last binding.
The generation policy store adds `superseded_policies` with the workspace, generation, policy digest, and the predecessor's canonical policy.
A pruned generation loses its superseded policies with its row.

### What still fences

A restriction, a mixed change, a mode change, an address or platform change, a shorter expiry, and an invalid comparison fence the generation before acknowledgement, as before.
Expiry, revocation, suspension, node authority loss, a tenant restriction barrier, and a restart fence as before.
A restart has no installed comparison in memory and fences every generation, as before.
A fenced generation never reopens; a wider policy does not revive it or any of its connections.
An offline generation stays offline; a later widening still requires a fresh generation.

### Amended rules

ADR 0067, "Complete hostname policy application": "A changed hostname policy closes existing generation networks through confirmed packet and process cleanup before acknowledgement."
Amended: a pure widening as defined above does not close existing generation networks; every other changed hostname policy still does.

ADR 0067, "One compiled policy per tenant on each assigned node": "A widening does not expand an already admitted run."
Retained: an admitted run is not widened, because a generation adopts a pure widening only at the next dispatch boundary.
The rule is now read as permitting that adoption between dispatches in the same generation.

ADR 0067, "Model broker reader migration": "It intersects the admitted operation ceiling with current operations; a widening never expands the admitted run."
Not amended: it governs model broker operations, and this record changes no operation ceiling.

ADR 0067, "World-owned network refresh": "An offline generation does not gain network access on a later widening; the initial migration requires a fresh generation."
Not amended: an offline generation has mode `none` or no policy, and any change from it is not a pure widening.

ADR 0026, "Product modes": "Changing to a wider mode requires a complete current policy installation and does not widen an already admitted dispatch ceiling."
Not amended for modes: a mode change is not a pure widening and fences as before.
Clarified for hostnames within one mode: a pure widening widens no existing access window and no admitted dispatch; it binds a successor window at the next dispatch boundary.

ADR 0120, required test 9: "Approval while a run is active does not widen that run's admitted ceiling, and the next dispatch receives the wider policy."
Retained as written.
Its implementation note says: "A widening fences a running generation: `NodeHostnameNetwork.apply` fences the subject's live generation on any compiled-byte change, and the next dispatch starts under the wider policy (test 9), so an approval never widens an admitted run's ceiling in place."
That note is amended: the next dispatch adopts the wider policy in the same generation, and only a change that is not a pure widening fences.

Each amended record carries a dated pointer to this record in its applicability section or implementation note.
Their decision text is unchanged.

### Boundary classes

`pure_widening`, the adoption decision, `ChatHost.adopt_network`, and the succession records are application guards.
The binding, policy, window, mapping, and connection stores and the generation DNS authority and gateway are trusted host application guards, as ADR 0026 classifies them.
The generation's network namespace, nftables rules, and timed packet grants are operating-system boundaries and are unchanged by this record.
No external review has tested them.
The fake workspace provider in the tests is a test double, not an isolation boundary.
This record claims no security guarantee.

## Consequences

An approved egress request reaches the guest on the next turn without a workspace boot.
The held guest keeps its open connections, its processes, and its in-memory state across the approval.
The adoption itself took 1 to 2 ms on the namespace qualification.
Between an approval and the next dispatch the guest still has only its admitted hostnames.
A desktop viewer with no bot dispatch keeps the admitted policy until a dispatch adopts the wider one or its generation is replaced.
Before this record, that viewer lost egress until its generation was replaced.
A generation can hold several windows, and each adoption records one succession.
Each adoption reserves a new window's capacity in the window store, so the per-window DNS and connection slot bounds apply per window, not per generation.
A predecessor window's mappings remain usable for at most their own TTL, and its connections until their own deadline.
The two-store write order leaves a few milliseconds in which a question or connection is refused.
The publisher's no-finding recompiles still fence; this record does not reduce that cost.

## Rejected defaults

- Keep fencing every changed policy and booting a fresh generation: this is the observed per-approval cost that the product owner rejected.
- Replace the pinned policy under the same window: every mapping, connection, and audit record names the window and digest that admitted it, so `binding_covers` would invalidate them or their evidence would name a policy that did not admit them.
- Apply the widening at acknowledgement, during a dispatch: it is simpler, but it widens an admitted run and would amend the ADR 0067 run rule instead of keeping it.
- Leave the generation on the old policy and re-prepare only when the guest asks for a destination it lacks: the first request for the approved hostname would fail, and the boot cost would only move to a later turn.
- Move the predecessor's mappings into the successor window: it rewrites the DNS service's state from the node controller and gives evidence a policy that did not admit those mappings.
- Treat a change with no delta finding as a widening: it would also skip the fence for validity refreshes, which this record does not decide.
- Apply address rule, platform, or mode widenings in place: they change packet grants or the generation context, and the approved request path does not produce them.

## Open implementation decisions

- Whether a desktop viewer or an idle generation adopts a pending widening without a bot dispatch, for example from the node refresh loop when no turn is admitted.
- Whether a validity-only recompile, which reports no delta finding, should renew a generation in place.
- Whether address rule widenings under ADR 0089 should adopt in place, which needs the address proxy's packet grant to open in the same step.
- Whether the window store should record a distinct terminal outcome for a predecessor window when it lapses, rather than when the generation is fenced.

## Required behavioral tests

1. A node document that adds one hostname to a subject's policy acknowledges without stopping the running generation's services, packets, or window.
2. Until the next dispatch boundary, that generation's DNS refuses the added hostname, and its renewal keeps the admitted policy.
3. At the next dispatch boundary the generation adopts the wider policy without a fresh workspace generation, and the chat host logs the adoption rather than `network-fenced`.
4. After the adoption, the guest resolves and reaches the added hostname in the same generation.
5. A TLS connection held across the approval and the adoption keeps relaying in both directions.
6. A guest's cached answer for an admitted hostname from before the adoption still connects, and a fresh answer for it comes from the successor window.
7. Each flow record after the adoption names the window and digest that admitted it: the successor and wider digest for new answers, the predecessor and its digest for the cached answer.
8. The window store shows two windows of the generation with their own digests and one succession naming both windows and both digests.
9. A change that adds one hostname and removes another fences the generation before acknowledgement, and the next turn boots a fresh generation with the reason `network-fenced`.
10. A restriction of the installed policy fences the generation before acknowledgement, including while a widening is pending.
11. A mode change, an address or platform change, a shorter expiry, and an invalid or failing comparison each fence the generation.
12. A failed adoption fences the generation, ends both windows, and the next turn boots a fresh generation.
13. A restriction after an adoption closes the connections of both windows, and the generation's DNS refuses every hostname.
14. A predecessor window's cached answer is refused after that window lapses, while the successor window still answers.
15. Observe mode still writes the candidate beside the enforced policy, fences nothing, and refuses a widening candidate.
