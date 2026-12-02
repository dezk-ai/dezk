# ADR 0091: Conversation-Attached Skills and the Host Skill Hub

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-09-23
- Decision owners: Product, runtime, control plane, and security maintainers

## Status review — 2026-10-24

The product owner accepted this record because attach, list, view, and detach are built, with 16 skills per conversation and a bounded hub process.
The two host tools also serve personal, bot-selected, and curated library skills ([ADR 0122](0122-bot-selected-skills.md), [ADR 0124](0124-verified-skill-libraries-and-bot-selection.md), [ADR 0202](0202-chat-commands-and-personal-skills.md)).
ADR 0157 (not in this repository) can turn hub attachments off.
An internal change moves `skill_store.py`.

## Scope

This record adds skills that a person attaches to one conversation from the web page.
The host fetches and scans the skill itself and serves it to the guest as a tool result.
It adds the host's own bounded access to the pinned Hermes skill hub.
It does not change the guest's local skill tools of ADR 0024 or the guest hub adapter of ADR 0088.
It does not promote skill text into a bot version or the host prompt; that remains ADR 0088's later contract.
It does not decide company-shared skills, which a later record covers.

## Context

ADR 0088 lets a bot install a hub skill into its own workspace when the user asks within a turn.
A person on the web page has no way to give a conversation a skill without asking the bot to do it.
The host cannot write into a guest and cannot run a guest tool without a model turn.
The pinned Hermes hub code runs on the host under Python 3.13 with three third-party packages beside the pinned source.
The host already serves conversation-scoped records to a run through the content broker: schedules and retained history.

## Decision

A conversation may hold up to sixteen attached skills, recorded next to its schedules in the content service.
Attaching happens at the person's click on the web page.
The chat service runs the pinned Hermes hub in a separate bounded process that carries the pinned source and its dependencies.
That process searches the hub, resolves an exact identifier, quarantines the bundle, scans it with the pinned scanner, and returns only text files within the platform's bounds.
A bundle the scanner does not allow without force is refused.
The content service checks the bundle's closed shape again, stores it by digest, and records the attachment under the owner, tenant, and conversation.
A foreign or missing conversation is refused as history refuses it.
A skill already attached is a refusal the page shows; the page then offers a reminder instead of a second copy.
A reminder is an ordinary turn of the owner's with host-composed text naming the skill and its read tool.
The run declares two guest-called host tools, `attached_skills.list` and `attached_skills.view`, served from the store for the run's own conversation.
Their results carry an `untrusted` marker and enter the bounded guest segment only.
A long file reads in parts of at most twelve KiB.
Detaching ends the run's access from the next turn; the bundle stays stored by digest for the record.
The hub process, the scanner, and the bundle checks are application guards.
The hub process reaches the network from the host at authoring time under the host's own egress; a run reads only stored content.
When the chat edge runs as root, the hub process drops to a configured unprivileged user that owns only the hub's home; a missing user refuses the operation rather than running the hub as root.

## Consequences

A person attaches a skill with one click and the bot can read it on its next turn.
The same skill may also be installed in the guest by the bot; the two copies are independent and the host copy is the one the page shows.
Bots sharing the workspace do not see a conversation's attachments unless their own conversation has them.
A deployment without a configured hub shows the attached list and reports that the hub is unavailable.

## Rejected defaults

- Do not run the hub inside the Django or chat service interpreter.
- Do not attach by sending the bot a turn that asks it to install the skill.
- Do not write attached skills into the guest filesystem.
- Do not place attached skill text in the host prompt or a bot version.
- Do not accept a bundle without a scanned `SKILL.md` within bounds.
- Do not keep a failed request's body on the page; refusals are ordinary replies with a reason.

## Open implementation decisions

- Company-shared skills: a tenant library with an audience, served to every matching run.
- Whether an attached skill's scripts should be materialised into the guest on request.
- Skill-declared secrets, which remain ADR 0088's later slice.
- A guest image change that folds attached skills into the guest's own `skills_list`.

## Required behavioral tests

1. Attach, list, view, and detach are bound to the owner and the conversation; a foreign conversation is refused.
2. A second copy is refused with a reason the page shows, and the reminder submits an ordinary turn naming the skill.
3. The hub worker answers search and fetch in the closed shapes, refuses a scanner denial, and removes its quarantine.
4. The two host tools are guest-called programmatic reads whose arguments fail closed.
5. Without a configured hub the search and attach actions do not exist and the attached list still answers.
6. A run reads only its own conversation's attachments through the content broker.
