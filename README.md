# Dezk Community Edition

Dezk runs AI agents for a team.
Each member gets their own computer: a Firecracker microVM with a desktop, a browser and a terminal.
The agent loop runs on the host, outside the member's computer, so an agent keeps answering while that computer is stopped, and it starts the computer only when a tool needs it.

Dezk Community Edition is the open edition of Dezk, under the Apache License 2.0.
A commercial edition adds plugins for compliance, scale and integration with company systems on the same core.

## How a turn runs

```mermaid
flowchart TB
    accTitle: The Dezk agent loop and member computers
    accDescr: The host calls the model and uses the computer of the member who requested the turn when a tool needs it.

    Room["Dezk room"]
    Model["Model endpoint"]

    subgraph Host["Dezk host · Linux and KVM"]
        Loop["Agent loop<br/>Call the model, run tools, send the answer"]
        VMA["Member A · Firecracker microVM<br/>Hermes tools, desktop, browser"]
        VMB["Member B · Firecracker microVM<br/>Hermes tools, desktop, browser"]

        Loop <-->|Member A tool call and result| VMA
        Loop <-->|Member B tool call and result| VMB
    end

    Room <-->|Request and answer| Loop
    Model <-->|Model call and response| Loop

    classDef loop fill:#DDEAFF,stroke:#315B91,color:#132B4B,stroke-width:2px
    classDef vm fill:#DCF2EC,stroke:#327464,color:#133F36
    classDef external fill:#F0F2F5,stroke:#687486,color:#243247
    class Loop loop
    class VMA,VMB vm
    class Room,Model external
    style Host fill:none,stroke:#687486,stroke-width:1px
```

The loop calls the model with each tool result until it has an answer.
The host starts a stopped microVM from its disk when a tool needs that member’s computer.

## What it has

- An agent loop on the host, with model calls outside the member's computer.
- One Firecracker microVM computer for each member, with a desktop and a browser that the member can watch.
- The Hermes agent tools in the computer: terminal, files, browser and code, and the skills that come with Hermes.
- Rooms with several members and agents, routines, published apps, web search through the host, and an Admin assistant.
- One company for each install, with roles, teams and tenant rules that are designed to fail closed.
- Sign-in with a password and an authenticator app.
- Connectors to MCP servers that need no OAuth, through a host route proxy, with approval of each write.
- Host-enforced network rules for each group: hostname and IPv4 rules, access requests from agents, and a report of what a rule would block.
- An idle computer stops, and it starts again from its disk at the next turn.

These are design rules of the edition, not a security guarantee: no external security review has tested them (see `SECURITY.md`).

## What it does not have

These are in the commercial edition, or not built:
single sign-on and SCIM, OAuth connectors (Google Workspace, Microsoft 365, sign-in to MCP servers), audit records and their export, a KMS for the keys of stored conversations and disks (the Community Edition keeps its keys in files on the same host), backup and restore of computers, snapshots and hibernation, computer density (more computers on a host than their declared memory), more than one company in an install, usage and spend limits, the desktop application, VPN access to internal networks, and the AWS fleet.

## Requirements

- One Linux host with Ubuntu 24.04 on x86_64 and KVM (`/dev/kvm`).
- At least 16 GiB of memory, 8 processors and 40 GiB of free disk space.
- A model endpoint of your choice, such as an OpenAI-compatible server. The edition ships no model.

## Install

See [the install guide](docs/community-install.md).
See [the architecture](docs/community-architecture.md) for the parts of an install and the decision records that describe them.
One command installs the database, the computers and the web service from a bundle, and prints a one-time set-up link for the first administrator.
Each dezk release publishes a ready Community bundle, its guest image and its kernel, with their SHA-256 digests, on the Releases page of this repository.
Download the bundle and check its digest as [Get a bundle](docs/community-install.md#get-a-bundle) says.
To build the bundle yourself, see [Build a bundle from source](docs/community-install.md#build-a-bundle-from-source).

## Security

Read [SECURITY.md](SECURITY.md) before you put real data in an install.
It says what each control is, and what the edition does not protect.

## Contribute

Open pull requests in the [Dezk repository on GitHub](https://github.com/dezk-ai/dezk/pulls).
See [CONTRIBUTING.md](CONTRIBUTING.md) for the sign-off and review rules.

## Licence

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
The Dezk name and logo are trademarks; the licence does not grant their use (see [TRADEMARKS.md](TRADEMARKS.md)).
