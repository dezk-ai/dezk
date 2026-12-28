# Architecture of Dezk Community Edition

This document gives the parts of Dezk Community Edition and how they work together.
It also tells which decision records of this repository describe each part.
It is for a person who runs an install or who changes the code.

This document does not cover the install steps; see [the install guide](community-install.md).
It does not cover the security statement; see `SECURITY.md` at the top of the repository.
It does not cover the commercial edition or its plugins.
It is not a security guarantee: no external review of the edition has occurred.

## The parts of an install

An install runs on one Linux host with KVM.
It has these parts:

| Part | Where it runs | What it does |
| --- | --- | --- |
| Web service | Host, as the service user | The pages, the sign-in, the company settings, and the routes of the clients. |
| Control plane | Host, in the web service and its database | Companies, members, roles, teams, policy authoring, and tenant lifecycle. |
| Publication | Host | Compiles the policy of each company and publishes it to the data plane, with an expiry. |
| Agent loop | Host, in the turn workers | Runs each agent turn: the model calls, the tool choice, and the approvals. |
| Member computer | A Firecracker microVM for each member | A desktop, a browser, a terminal, files, and the Hermes tools of the agent. |
| Network gateway | Host, outside each computer | Applies the hostname and IPv4 rules of the company to the traffic of each computer. |
| Content service | Host | Keeps conversations, attached files, and their history. |
| Database | Host, PostgreSQL | The tables of the control plane and of the services. |

By design, the control plane is not in the data path of a run.
By design, a computer never names its tenant: the host knows the tenant of each channel.

## The three planes

The control plane holds the desired state and the policy.
The data plane runs the computers, the agent turns, and the tool calls.
Publication moves a compiled policy, with its digest and its expiry, from the control plane to each node of the data plane.
A run continues with the policy that it has until that policy expires; a run does not ask the control plane for each call.

Read these records:

- [ADR 0001](adr/0001-three-plane-architecture.md): the three planes.
- [ADR 0003](adr/0003-broker-rpc-contract.md): the broker calls and the identity of a channel.
- [ADR 0011](adr/0011-policy-publication-and-revocation.md) and [ADR 0012](adr/0012-policy-resolution-algebra.md): publication, revocation, and how rules combine.
- [ADR 0162](adr/0162-change-driven-publication.md): publication when a rule changes.

## Agents and turns

The agent loop runs on the host, outside the member's computer.
So an agent can answer while its computer is stopped.
The host starts the computer only when a tool needs it.
The model endpoint is the one that the company registers.
The edition ships no model.

Each step of a turn checks that the run is still permitted.
A service of the host keeps the result of such a check only while the change feed of the node shows no change for that run or for the node.
So a sign-out, a policy change or a stopped run normally ends a kept result in about 30 ms.
When the feed is silent for 100 ms, or fails, each check reads again.
This check is an application guard, not a security boundary.

Read these records:

- [ADR 0243](adr/0243-agentic-loop-on-the-host.md): the agent loop on the host.
- [ADR 0262](adr/0262-async-turn-workers.md): the turn workers.
- [ADR 0041](adr/0041-persistent-bot-generation.md) and [ADR 0052](adr/0052-multiple-bots-per-owner.md): agents that last longer than one turn, and several agents for one member.
- [ADR 0042](adr/0042-scheduled-turns.md) and [ADR 0053](adr/0053-standing-schedule-authority.md): routines.
- [ADR 0111](adr/0111-one-host-owned-multi-model-tool-harness.md): one tool harness for many models.
- [ADR 0259](adr/0259-host-runs-web-tools.md): web search through the host.

Older records and the code say bot; it means agent.

## Computers

Each member has one computer: a Firecracker microVM with a desktop and a browser that the member can watch.
An idle computer stops, and it starts again from its disk at the next turn.
The microVM is the operating-system boundary between a member's computer and the host.
No external review has tested this boundary.
Agents that share one member's computer are not isolated from one another.

Read these records:

- [ADR 0010](adr/0010-workspace-lifecycle-storage-and-browser-control.md): the lifecycle and the storage of a computer.
- [ADR 0020](adr/0020-renewable-desktop-authority.md): the authority of a desktop session.
- [ADR 0025](adr/0025-labwc-guest-desktop.md) and [ADR 0231](adr/0231-guest-ubuntu-2604-python-314.md): the desktop of the guest and its operating system.
- [ADR 0030](adr/0030-host-relayed-browser-tool.md): the browser tool.
- [ADR 0113](adr/0113-member-vm-recovery.md): recovery of a computer.
- [ADR 0294](adr/0294-guest-image-vulnerability-scans.md): the scans of the guest image.

## Network rules

The host enforces the network rules of a company, outside the computer.
No external review has tested this enforcement.
A rule can allow hostnames and IPv4 addresses.
An agent can ask for access, and an administrator can see what a rule would block.

Read these records:

- [ADR 0018](adr/0018-controlled-browser-and-egress-slice.md) and [ADR 0026](adr/0026-hostname-bound-workspace-egress.md): hostname rules.
- [ADR 0089](adr/0089-address-and-port-egress-policy.md): address and port rules.
- [ADR 0121](adr/0121-pure-hostname-widening-without-fence.md): how a hostname rule becomes wider.

## Skills, connectors and tools

An agent uses the Hermes tools in its computer, the skills of the company, and the tools of the host.
A connector to an MCP server goes through a route proxy on the host.
Each write through a connector needs an approval; this is an application check on the host.

Read these records:

- [ADR 0088](adr/0088-governed-skill-distribution-and-promotion.md), [ADR 0124](adr/0124-verified-skill-libraries-and-bot-selection.md) and [ADR 0130](adr/0130-catalog-skill-bundles.md): skills and their libraries.
- [ADR 0122](adr/0122-bot-selected-skills.md) and [ADR 0247](adr/0247-one-skills-hub.md): how an agent selects skills, and the skills hub.
- [ADR 0028](adr/0028-tool-call-provenance-enforcement.md): where a tool call comes from.
- [ADR 0096](adr/0096-company-plugins.md): Hermes plugins of a company.
- [ADR 0119](adr/0119-hybrid-host-tool-catalog.md): the catalog of host tools.

## Files, pages and apps

A member can attach files to a message, preview files in the chat, and see the files of the computer.
An agent can build a page or an app, and a member can publish it.

Read these records:

- [ADR 0141](adr/0141-chat-message-attachments.md) and [ADR 0145](adr/0145-file-previews-in-chat.md): attachments and previews.
- [ADR 0186](adr/0186-member-files-upload.md), [ADR 0188](adr/0188-member-files-manage.md) and [ADR 0190](adr/0190-member-files-tree-live.md): the files of a member.
- [ADR 0201](adr/0201-published-app-panes.md) and [ADR 0224](adr/0224-interactive-bot-pages.md): pages and apps.

## The plugin core

The open edition is the core.
The core declares extension points and registries in `workspaces/extensions.py` and `workspaces/edition.py`.
The open edition gives a default for each extension point, and it loads no extension, so each registry is empty.
A lookup of an entry that is not registered raises `NotOffered`.
Another package can add entries through Python entry points in the groups `dezk.<kind>`.
The core does not import such a package.
`python3 scripts/check_open_imports.py` checks this on each change.

In the open edition, the audit point keeps no record.
So the open edition makes no audit claim.
A record of this repository that tells about an audit record describes what the core gives to that point.

## How to read a decision record

Each record has a status.
An accepted record is the contract, with its amendments.
A superseded record names the record that replaces it.
This repository holds only the records that describe the open edition.
A link to a record that is not in this repository shows as text with "(not in this repository)".

## Contribute

See `CONTRIBUTING.md` at the top of the repository.
[ADR 0217](adr/0217-zero-net-test-growth.md) gives the rule for the number of tests.
