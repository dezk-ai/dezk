# ADR 0039: The Meaning of Trusted Run Attribution

- Status: Accepted on 2026-10-23 by the product owner (status review)
- Date: 2026-09-10
- Decision owners: Product and security maintainers, with runtime review

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Status review — 2026-10-23

The product owner accepted this record as the attribution policy.
History labels host-observed and guest-declared records and marks schedule origin.
The full "Required wording" table is not built.
Compromised-generation relabelling (test 4) is not built.
The consequence that cites the ADR 0038 (not in this repository) external loop no longer applies, because that record is withdrawn.

## Current applicability — 2026-09-16

ADR 0067 (not in this repository) governs this record’s current profile and supersedes conflicting staged requirements below.
Consolidated contract; ADR 0067 replaces conflicting lifecycle or transport details.
Host-issued channel attribution remains distinct from proof of a particular process inside the shared guest.
Earlier requirements for deferred capabilities apply only if those capabilities are explicitly activated and qualified.
This amendment changes design scope, not recorded implementation results.

## Scope

This record defines what the platform asserts, and what it refuses to assert, about who did something when a bot run performs an effect.
It is the last undefined half of M0 deliverable 8; the agent loop, the model transport, the script runtime, and the broker operations are defined in ADR 0021 (not in this repository), ADR 0024 (not in this repository), ADR 0038 (not in this repository), and [ADR 0003](0003-broker-rpc-contract.md).

It governs the wording of history, manager views, approval prompts, and any customer-facing description of a run.
It does not change any admission, policy, or audit rule, and it grants nothing.
It is not a legal opinion about liability or agency.

## Context

Attribution is asserted in fragments today and nowhere defined.
ADR 0008 (not in this repository) says run records identify platform dispatch and observed effects and do not prove tamper-proof bot attribution.
[ADR 0010](0010-workspace-lifecycle-storage-and-browser-control.md) says persistent guests make exact bot attribution impossible after guest compromise and that the product does not describe run attribution as tamper-proof.
[ADR 0028](0028-tool-call-provenance-enforcement.md) separates guest-declared claims from host-observed records.
[ADR 0036](0036-worker-observation-contract.md) adds three evidence classes and says what each establishes.
The identifier and attribution review (not in this repository) records that channel attribution proves which host-issued channel accepted a call and never which guest process originated it.

What none of them says is the sentence a customer reads.
The risk is not that the platform lacks records; it is that a reasonable reading of "your bot sent this email" claims four things at once, of which the platform can support one.

## Decision

### A run has four parties, and they are not the same party

| Party | Who | Established by |
| --- | --- | --- |
| Authorizing subject | The person whose grant the run consumed | Admission and the dispatch ceiling, trusted service evidence |
| Requesting principal | What caused this turn to exist: the subject typing, a schedule firing, an event arriving | The submission record |
| Choosing party | The model, which selected each tool call and its arguments | The host-observed tool call record |
| Performing party | The trusted service that carried the effect out | The broker receipt and audit record for that effect |

The platform routinely conflates these in ordinary speech, and must not in its records or its interface.
The authorizing subject did not choose the call; a model did.
The model did not perform the effect; a trusted host service did.
The requesting principal may be a schedule that the subject configured weeks earlier.

### What the platform asserts

For any recorded effect the platform asserts exactly this, and no more:

- A dispatch was admitted for a named tenant, subject, and workspace generation under a stated capability ceiling.
- A named trusted service performed a named operation, with the arguments recorded, at a recorded time, under an audit reservation taken before the effect.
- The model chose that call in a numbered round of that dispatch.
- Where an approval exists, a named person consented to that exact payload, destination, and audience before the effect.

### What the platform refuses to assert

- That the authorizing subject intended the specific action. A grant is authority, not instruction.
- That a guest-declared record describes what actually ran. It is a claim by software the platform does not trust, of unknown origin after compromise.
- That any record identifies which process inside a guest originated a call. Channel attribution names the channel, never the process.
- That an effect achieved its outcome at a third party. A host observation proves the service answered, never the semantic result.
- That attribution survives guest compromise intact. It does not, and the degradation is defined below.

### Attribution degrades, and says so

After suspected or confirmed guest compromise, attribution for that workspace generation falls back to what the host holds independently: the dispatch, the ceiling, the host-observed effects, and the approvals.
Every guest-declared record in that generation becomes a claim of unknown origin and is presented as such, not removed.
Under [ADR 0036](0036-worker-observation-contract.md) an open collection gap has the same effect on any run it covers: the run is still attributable to its dispatch, and the account of what ran inside the guest is explicitly incomplete rather than silently thin.
Workspace reset, per ADR 0010, is the containment operation; it does not repair the attribution of earlier generations.

### Approval is the one place a person is bound to an action

An approval receipt binds a named person to an exact operation, arguments, destination, audience, lineage, and single-use nonce.
It is the only artefact in the system that supports the sentence "this person authorized this specific action."
The platform may say that only where a receipt exists, and only about the payload the receipt names, and an altered payload is a different action.

### Required wording

Customer-facing text follows from the above.
The interface uses the passive, service-named form because the active, person-named form claims intent the platform cannot support.

| Refused | Required |
| --- | --- |
| Alice sent this email | Sent by the connector service under Alice's grant, chosen by the bot in round 3 |
| Your bot read this document | Read by the connector service under your grant; the citation names the version |
| The bot ran this command | Reported by the guest as run; the host did not observe it |
| Approved by Alice | Alice approved this exact recipient and body on 10 September; a changed payload is a different action |
| No actions recorded | No actions recorded, and observation for this run is incomplete (when a gap is open) |

Every record carries its evidence class under ADR 0036, and the interface never renders a guest observation in a field reserved for trusted service evidence.

## Consequences

- The conversation history, the manager view, and the approval prompt each need a wording pass against the table above; the chat client already labels host-observed and guest-declared records, which is the pattern to extend.
- The external-loop placement of ADR 0038 has strictly better attribution for the work it covers, because a transcript with no guest-declared record contains no claims of unknown origin. That is a point in its favour in the external-loop comparison and was not previously stated as one.
- Manager visibility, decided on 2026-09-10 as activity metadata rather than content, inherits these rules for the metadata it shows.
- A future record that enables bot-initiated external writes must state which of the four parties it binds and how.

## Rejected defaults

- Saying "the user did X" because the user's grant authorized it. That is the conflation this record exists to prevent.
- Dropping guest-declared records after compromise. They remain evidence of what the guest claimed, which is itself informative; they are relabelled, not deleted.
- Asserting outcome from a host observation. The host saw a reply, not a result.
- Treating a schedule's firing as the subject acting at that moment.
- A single "trust score" collapsing the four parties into one number.

## Required behavioral tests

1. History and manager views render every record with its evidence class, and no guest observation appears in a trusted service evidence field.
2. An effect with an approval receipt renders the person-bound sentence; the same effect without one does not.
3. An altered payload under a reused approval is denied and is described as a different action.
4. A generation marked compromised renders its guest-declared records as claims of unknown origin, and its host-observed records unchanged.
5. A run with an open collection gap renders the incomplete-observation wording rather than an unqualified absence of actions.

## Acceptance

Acceptance requires the wording pass across history, manager views, and approval prompts, plus the five tests.
Acceptance makes no claim about legal agency.
