<p>
  <a href="https://dezk.ai"><img src="tenancy/static/tenancy/favicon.svg" alt="Dezk" width="64" height="64"></a>
</p>

# Dezk Community Edition

[![License](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Latest Release](https://img.shields.io/github/v/release/dezk-ai/dezk)](https://github.com/dezk-ai/dezk/releases/latest)
[![Community CI](https://github.com/dezk-ai/dezk/actions/workflows/community.yml/badge.svg?branch=main)](https://github.com/dezk-ai/dezk/actions/workflows/community.yml)

Dezk runs AI agents for a team.
Each member gets their own computer: a Firecracker microVM with a desktop, a browser and a terminal.
The agent loop runs on the host, outside the member's computer, so an agent keeps answering while that computer is stopped, and it starts the computer only when a tool needs it.

Dezk Community Edition is the open edition of Dezk, under the Apache License 2.0.
A commercial edition adds plugins for compliance, scale and integration with company systems on the same core.

![Dezk Community workspace with agents, tool calls, and a member microVM computer](docs/assets/dezk-workspace.png)

<a id="install"></a>
<a id="requirements"></a>

## Quick install

Use a fresh x86-64 Ubuntu 24.04 or 26.04 LTS host with KVM, cgroup v2, 8 processors, 16 GiB of memory and 40 GiB of free disk space.
The guided install downloads the latest published release by default.
The latest published release (`v2026.12.25`) supports both Ubuntu 24.04 LTS and Ubuntu 26.04 LTS.
Allow more memory and disk space if the host also runs your model.
Have a tool-capable model ready in Ollama or on a model server the host can reach.
For a hosted API, have the model ID and API key ready.

Run this command in a terminal on the host:

```sh
curl -fsSL --proto '=https' --proto-redir '=https' \
  https://dezk.ai/community/quick-setup/install.sh -o dezk-community-setup.sh &&
  bash dezk-community-setup.sh
```

To use a specific published release, pass its tag to `bash dezk-community-setup.sh RELEASE_TAG`.
Choose a tag for a release whose installer supports your Ubuntu version.
Choose your model and enter your administrator email.
Setup checks the model catalog, downloads the release, verifies its files and runs the installer with sudo.
The setup script is [`scripts/dezk_quick_setup.sh`](scripts/dezk_quick_setup.sh); [Quick setup checks](docs/community-install.md#quick-setup-checks) says what it verifies.
Open the one-time link it prints to set your password and enroll your authenticator.
The [quick setup guide](https://dezk.ai/community/quick-setup/) shows how to connect from another computer and try your first agent.
If you need a model, start with [Choose a model](https://dezk.ai/community/quick-setup/#choose-model).

## Full install

Use the [full install guide](docs/community-install.md) to prepare and verify a bundle yourself, supply credentials from a protected file, or change host settings.
It also covers building from source and upgrading an existing install.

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

### Agents and their work

- An agent loop on the host, with model calls outside the member's computer.
- One Firecracker microVM computer for each member, with a desktop and a browser that the member can watch.
- The [Hermes Agent](https://github.com/NousResearch/hermes-agent) tools in the computer: terminal, files, browser and code, and the skills that come with Hermes.
- Background jobs: an agent runs long work in the background and reports when it ends. You can see, steer and stop each job, and set a spend limit and a model for the jobs of an agent.
- Goals: an agent proposes a goal, you start it, and the agent works on it over several runs until it is done or its budget ends.
- Steering: send a note while an agent works, and it uses the note in the same turn.
- Recovery: a turn that a crash or a restart stopped continues from its last recorded step.
- Memory with dated entries, and a work log that the agent can search.
- Rooms with several members and agents, routines, published apps, web search through the host, and an Admin assistant.
- Voice: dictation, read-aloud, and hands-free talk with a "Hey Dezk" wake word or your own wake phrase. Dictation needs a speech service that an administrator sets.

### Models

- Ollama, a model server that the host can reach, or a hosted API, with templates for common providers.
- Amazon Bedrock and Dezk Managed AI.
- Model settings that an administrator can tune in Admin.

### Company and control

- One company for each install, with roles, teams and tenant rules that are designed to fail closed.
- Sign-in with a password and an authenticator app.
- Connectors to MCP servers that need no OAuth, through a host route proxy, with approval of each write.
- Host-enforced network rules for each group: hostname and IPv4 rules, access requests from agents, and a report of what a rule would block.
- An idle computer stops, and it starts again from its disk at the next turn.

The [changelog](CHANGELOG.md) lists what is new in each release.

These are design rules of the edition, not a security guarantee: no external security review has tested them (see `SECURITY.md`).

<a id="what-it-does-not-have"></a>

## Community vs. Enterprise

These capabilities are in the commercial edition, or not built:

| Capability | Community | Enterprise |
| --- | --- | --- |
| Agent loop, Firecracker microVMs, Hermes tools, rooms & voice wake words | Included | Included |
| Password + authenticator sign-in & non-OAuth MCP connectors | Included | Included |
| Single sign-on (SSO) & SCIM | — | Commercial |
| OAuth connectors (Google Workspace, Microsoft 365, OAuth MCP sign-in) | — | Commercial |
| Audit records and audit export | — | Commercial |
| KMS for stored conversation and disk keys | Same-host key files | Commercial |
| Computer backups, snapshots, hibernation & memory overcommit density | — | Commercial |
| Multi-company tenancy | One company per install | Commercial |
| Spend limits for background jobs and budgets for goals | Included | Included |
| Usage page, company spend caps & billing | — | Commercial |
| Desktop client application & internal VPN access | — | Commercial |
| Managed AWS fleet | — | Commercial |

## Security

Read [SECURITY.md](SECURITY.md) before you put real data in an install.
It says what each control is, and what the edition does not protect.

## Contribute

Open pull requests in the [Dezk repository on GitHub](https://github.com/dezk-ai/dezk/pulls).
See [CONTRIBUTING.md](CONTRIBUTING.md) for the sign-off and review rules, and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) for community expectations.

## Licence

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
The Dezk name and logo are trademarks; the licence does not grant their use (see [TRADEMARKS.md](TRADEMARKS.md)).
