# Changelog

Each section describes one Dezk Community release, newest first.
Releases before `v2026.12.25` have their notes only on the [GitHub releases page](https://github.com/dezk-ai/dezk/releases).

## v2026.12.25

This release has the changes of three weeks since `v2026.12.4.2`.
It supports Ubuntu 24.04 LTS and Ubuntu 26.04 LTS on x86-64 hosts with KVM.

### Install and upgrade

- Use `--upgrade` with the new bundle, as [Upgrade an install](docs/community-install.md#upgrade-an-install) tells.
  The upgrade keeps your members, conversations and models.
- Before the upgrade, rename any `AGENT_PLATFORM_*` setting that you added yourself to its `DEZK_*` name.
  For example, `AGENT_PLATFORM_PUBLIC_PAGES` is now only `DEZK_PUBLIC_PAGES`.
  The install no longer reads the former names.
- The installer removes the unfinished files of an interrupted earlier run and continues.
- The database server certificate now renews itself.
- The guided quick setup script is part of this repository, and the install guide lists what it checks.

### New

- **Voice.** Dictate a message, have replies read aloud, or talk with an agent hands-free with a "Hey Dezk" wake word.
  Dictation needs a speech service that an administrator sets in Admin.
- **Background jobs.** An agent can run long work in the background and report when it ends.
  You can see, steer and stop each job, and set a spend limit and a model for the jobs of an agent.
- **Goals.** An agent can propose a goal that you start, and it then works on the goal over several runs until it is done or its budget ends.
- **Steering.** Send a note while an agent works, and it uses the note in the same turn.
- **Recovery.** A turn that a crash or a restart stopped continues from its last recorded step.
- **Model setup.** Load the models of a server, use templates for more providers, tune a model from Admin, and connect Amazon Bedrock or Dezk Managed AI.
- **Interface.** Agent settings, room settings and account settings open in windows, agents and rooms open faster, and there are new Dark and Light themes.
- **Agents.** Agents run read-only tools at the same time, can ask multiple-choice questions, keep dated memory entries and keep a work log that they can search.

### Fixes

- A sign-in no longer appears to end when it did not.
- Long tool results are kept in a workspace file instead of being cut.
- A routine that fails says so, and one with nothing to report can end without a message.
- Connections to tool servers handle more reply formats, and their errors say what to do.

### Security

- New desktop image with Chromium 156.0.8078.159 and the Ubuntu packages of 2026-12-23.
- Updated `dompurify` (GHSA-hrxw-jjj6-2g2j), `pypdf` (CVE-2026-150312) and `es-toolkit` (GHSA-mc5p-3gj7-h877).
- Each sign-in gets a new session key, and sign-in attempts are limited for each address.
- A new password needs at least 12 characters; a password that is already set keeps working.
- A change of roles or ownership asks for a sign-in in the last 10 minutes.
- A new tool of a connected tool server starts as a write tool that needs approval, also when the server says that it only reads.
- A tool result from a connector reaches the model marked as untrusted content.

### Extension points

These changes matter only to a person who maintains an extension.
`INTERFACE` stays at 2, but the first three changes are not compatible with an extension for `v2026.12.4.2`.

- An Admin assistant entry must give `released_reads` beside `held_reads`, and together they name each read kind that it adds.
- `guest_overlays` no longer accepts `patch`; give whole files with `files`.
- The former extension point name `capacity` is removed; use `hosts`.
- Compatible: an extension can wrap the web search transports.
