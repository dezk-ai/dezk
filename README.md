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

![A conversation with an agent about vendor renewals, beside the live desktop of the member's own computer](docs/assets/dezk-workspace.png)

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

### Why the agent loop runs outside the VM

- **No VM boot for host-only turns**: text replies, memory lookups, web search and remote MCP calls finish without starting the member's microVM. Idle computers stay stopped, saving host memory and avoiding cold-start delay until a turn needs the terminal, files, code or browser.
- **Model keys and connector tokens stay outside the VM**: model API keys, system prompts and MCP server tokens stay on the host rather than in the guest filesystem or environment, so shell commands or browser code inside the microVM cannot read them directly.
- **Host-side controls and approvals**: MCP write approvals, per-step permission checks, mid-turn steering and `/stop` run on the host outside the guest environment, not inside the same sandbox as the agent's tools.
- **Crash recovery across guest restarts**: because turn state is recorded on the host, a turn, background job or goal resumes from its last recorded step after a restart or a guest failure.
- **One tool harness for every model**: the host runs the same loop, parallel read-only tool calls and tool-catalog checks across Ollama, vLLM, Anthropic, OpenAI, Gemini, Amazon Bedrock and other providers, keeping the microVM a small tool runner with no model client inside.

## Features

The [changelog](CHANGELOG.md) lists what is new in each release.

### Agents, workspace and tools

- **Host-driven agent loop**: the agent loop runs on the host outside the member's computer, so an agent keeps answering while the computer is stopped and starts it only when a tool needs it. Read-only tools run in parallel.
- **Firecracker microVM computers**: each member gets an isolated Linux microVM (KVM) with a persistent disk, desktop, terminal and browser. An idle computer stops and starts again from its disk at the next turn.
- **Live desktop and browser watching**: watch an agent work in its desktop and browser, take control when needed, or give an agent its own separate browser.
- **Hermes Agent tools**: terminal, file, code and browser tools inside the computer from [Hermes Agent](https://github.com/NousResearch/hermes-agent), along with the skills that come with Hermes.
- **Artifacts, documents and diagrams**: interactive artifacts (`.page.json` pages in a browser sandbox), Markdown documents, Office files (`docx`, `xlsx`, `pptx`, PDF), code previews and diagrams (Mermaid flowcharts, timelines and SVG export) open in a side-by-side pane with version history and `/artifact`.
- **Published apps and share links**: build and publish live interactive web apps, pages and files to colleagues, teams or 7-day public share links, with pause, resume and update controls.
- **Files and previews**: browse, upload, manage, preview and download files on the member's computer and in chat attachments (`/files`, `/attach`), with large tool results saved to workspace files instead of truncated.
- **Skills and Skills Hub**: enable Platform, Company and personal skills, browse and install verified skills from the Skills Hub, invoke a skill with `/<skill-name>`, load skills automatically by keywords, or draft personal skills with `/learn`. Built-in skills cover web research, document creation, dashboards, interactive charts, diagrams, project plans (Gantt charts), data analysis, CRM rooms, contract review, vendor renewals, meeting prep and migrating from Grok.
- **Voice, dictation and wake words**: voice dictation (speech-to-text through a speech service set by an administrator, such as OpenAI, Groq, Deepgram or Dezk Managed AI), read-aloud (text-to-speech), and hands-free talk with a "Hey Dezk" wake word or custom wake phrase.
- **Background jobs**: run long tasks in the background and report when they end, with live progress, steering, stop controls, per-agent model selection and per-agent job spend limits.
- **Goals**: an agent proposes a multi-run goal that you start, then works across runs until it is done or its budget ends, with resume and clear controls.
- **Routines (scheduled tasks)**: schedule one-time or recurring agent runs in plain language or with `/routine`, with time zones, approval for room-posting routines and silent runs when there is nothing new to report.
- **Rooms (multi-agent collaboration)**: team chat rooms with several members and agents (`@` mentions, up to four agents per post and agent-to-agent follow-ups), a shared room folder, live record views and owner review before connector-backed answers post.
- **Steering, clarifying questions and crash recovery**: send steering notes while an agent works so it adjusts in the same turn, answer structured multiple-choice questions inline, and resume a turn from its last recorded step after a crash or restart.
- **Memory, notes and work log**: dated memory entries (`/remember`), optional automatic fact capture with undo, agent-to-agent messages, to-do lists and a searchable work log.
- **Conversations and slash commands**: multiple personal agents per member, agent templates, conversation search (`/search`), conversation history and resume (`/resume`), context compaction (`/compact`) and slash commands (`/help`, `/model`, `/skills`, `/files`, `/artifact`, `/routine`, `/room`, `/stop`).
- **Web search**: host-side web search and page fetching through the host network.
- **Alerts and Web Push**: member notifications and Web Push alerts for finished runs, pending approvals and room activity.
- **Interface and themes**: Full and Simple layouts, Dark and Light themes, and windowed settings for agents, rooms and accounts.

### Models and providers

- **Local and self-hosted models**: Ollama, vLLM, `llama.cpp` (`llama-server`) or any OpenAI-compatible model server the host can reach.
- **Hosted APIs and provider templates**: Anthropic, OpenAI, Gemini, Groq, xAI (Grok), Mistral, Together AI, Amazon Bedrock and Dezk Managed AI, with model catalog loading from the server.
- **Per-agent model and reasoning effort**: choose allowed models per agent, set reasoning effort levels, see cost tiers from company rates and tune model settings in Admin.

### Company, connectors and controls

- **Company, roles and teams**: one company per install with composable roles (Company owner, Company administrator, Security administrator, Activity viewer and Member), groups, teams and tenant rules designed to fail closed.
- **Sign-in and two-factor authentication (2FA)**: password sign-in (at least 12 characters for new passwords) with authenticator app (TOTP) enrollment, per-address rate limiting, fresh session keys and recent-sign-in checks for role and ownership changes.
- **MCP connectors and write approvals**: connect remote Model Context Protocol (MCP) servers (without OAuth) through a host route proxy, keeping server tokens in a host secret store outside the member's computer, with untrusted-content marking and explicit Allow once, Always allow or Deny write approvals.
- **Host-enforced network rules (egress policy)**: per-group hostname and IPv4 allow and deny rules enforced outside each microVM, access requests from agents and a report of what a rule would block.
- **Computer sizing and reset**: per-member and company-default computer sizes (processors, memory and disk) applied on cold start, plus administrator computer reset.
- **Admin assistant**: a built-in assistant that reads live company settings, guides company setup and helps configure MCP servers and policies.
- **Data retention**: automatic deletion of conversation records after a configured number of days.
- **Company plugins and extensions**: install company plugins and extend the core through documented extension registries (`workspaces/extensions.py`).

These are design rules of the edition, not a security guarantee: no external security review has tested them (see [SECURITY.md](SECURITY.md)).

## Coming from Grok Bot?

Dezk Community Edition covers the same core workflow—dedicated computers, multi-agent rooms, interactive artifacts, published apps, skills, routines and voice—in an open-source, self-hosted package where you choose the models.

| Area | Dezk Community Edition | Grok Bot |
| --- | --- | --- |
| Licence and hosting | Open source (Apache 2.0), self-hosted on your Linux KVM host | Proprietary hosted service |
| Models | Any model: Ollama, vLLM, `llama.cpp`, Anthropic, OpenAI, Gemini, xAI (Grok), Mistral, Together AI, Amazon Bedrock or Dezk Managed AI | xAI Grok models |
| Agent loop and secrets | Host-driven agent loop; connector tokens stay in a host secret store outside the member's microVM | Managed in xAI's hosted environment |
| Network and write controls | Host-enforced per-group egress rules and MCP write approvals outside the microVM | Managed by xAI's hosted environment |
| Member computers | One Firecracker microVM per member with persistent disk, live watchable desktop, browser and terminal | Hosted computer per member |
| Collaboration and outputs | Multi-agent rooms, interactive artifacts, published apps, skills (`/learn`, Skills Hub), routines, goals, background jobs and hands-free voice wake words | Multi-agent rooms, Grok Studio artifacts, apps, skills, routines and voice |
| Migration | Built-in `migrate-from-grok` skill imports agents, memory, skills, routines and artifacts from a Grok Bot export | Export from Grok Bot chat or account archive |

## Security

Read [SECURITY.md](SECURITY.md) before you put real data in an install.
It says what each control is, and what the edition does not protect.

## Contribute

Open pull requests in the [Dezk repository on GitHub](https://github.com/dezk-ai/dezk/pulls).
See [CONTRIBUTING.md](CONTRIBUTING.md) for the sign-off and review rules, and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) for community expectations.

## Licence

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
The Dezk name and logo are trademarks; the licence does not grant their use (see [TRADEMARKS.md](TRADEMARKS.md)).
