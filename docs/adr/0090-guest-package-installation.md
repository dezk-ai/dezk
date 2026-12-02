# ADR 0090: Guest Package Installation

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-09-22
- Decision owners: Runtime and security maintainers

## Status review — 2026-10-24

The product owner accepted this record because the image environment, the persistent install target, the lazy installer, and the pinned uv are built.
The "later record" text for uv is out of date, because the 2026-09-22 resolver section ships uv.
ADR 0157 (not in this repository) adds a company `package_installs` switch that this record does not name.

## Scope

This record lets a workspace install Python packages inside its own guest.
It covers where those packages are written, which interpreter installs them, and how long they last.
It does not make installed packages trusted.
It does not scan them, review them, or record them as audited effects.
It does not change guest egress policy or add a network boundary.
It does not give the guest a host credential.

## Context

ADR 0024 (not in this repository) pins the guest's tool surface and its runtime.
[ADR 0088](0088-governed-skill-distribution-and-promotion.md) lets a workspace install a skill from the Hermes hub.
An installed skill often expects Python packages that the pinned runtime does not carry.
The canonical PDF skill opens with `from pypdf import PdfReader`, and the image has no PDF library.

Hermes installs such packages itself through `tools/lazy_deps.py`.
The guest launcher sets `HERMES_DISABLE_LAZY_INSTALLS=1`, which blocks that path only while no durable target is set.
With `HERMES_LAZY_INSTALL_TARGET` set, Hermes installs with `pip --target` into that directory and puts it on `sys.path` at startup.
The guest image carries `python3-venv` and the bundled pip wheel, so a virtual environment has pip without any network.
The system interpreter has no pip and its `ensurepip` fails, so the installer ladder needs a virtual environment's interpreter.

## Decision

The guest worker runs from a virtual environment built into the image at `/opt/hermes-venv`.
The environment is created offline from the image's own bundled wheels and keeps the system packages visible.
The pinned runtime stays on `PYTHONPATH`, so the pinned tool surface and pinned library versions are unchanged.

The launcher sets `HERMES_LAZY_INSTALL_TARGET` to `hermes/site-packages` inside the workspace's persistent storage.
Installed packages are written there, not into the image and not into the pinned runtime.
The guest bootstrap puts that directory at the end of `sys.path`, so a package installed by an earlier turn imports on a later one and never shadows a pinned package.
Hermes's own constraints file pins every core package during a durable install, so a conflicting requirement fails instead of installing a shadowed copy.

The environment's bin directory leads `PATH`, and `PIP_TARGET` names the same store.
An unqualified `pip install` by the agent therefore reaches the store as well, and a later turn imports it.
Without this the agent found no pip at all and reported that the workspace could not install anything.

A package is fetched over the guest's own network, through the host-enforced user egress policy that already governs the guest.
No host credential takes part, and the host executes nothing on the guest's behalf.

The frozen Hermes configuration permits its allowlisted lazy dependency installer.
Hermes defaults this setting on, and this profile pins it on rather than overriding it off.
The bootstrap keeps the setting off while Hermes discovers and validates the pinned tool surface.
The bootstrap turns the setting on only after agent construction and the exact surface check finish.
This prevents an optional dependency probe from installing packages or waiting on the network during guest startup.
An actual tool invocation sees the enabled setting and may install its allowlisted dependency.
The sealed-environment flag remains set so an image without the durable target still refuses runtime installation.
With the durable target present, lazy dependencies use the same persistent store as an explicit guest `pip install`.
This convenience does not bypass package-name validation, pinned-runtime collision protection, guest egress policy, or workspace resource limits.

## What this concedes

Code from a public index now enters the workspace per turn rather than per image.
Nothing scans it: ADR 0088's quarantine, scanner and provenance lock cover a skill bundle, not the packages that bundle asks for.
It persists: a package installed once stays until the workspace's storage is removed, and later turns import it.
Bots sharing one workspace share it, as they already share the workspace's other storage.

The installed package runs with the guest user's authority inside the guest.
That is the authority the guest's own terminal already has, and the same code could be fetched and run with the terminal today.
This record does not widen the guest's authority; it makes an existing capability usable by the pinned agent, and durable.

## The resolver, 2026-09-22

Hermes installs through uv when it can find one and falls back to pip (`tools/lazy_deps`).
Only uv bounds a candidate by its upload date, which Hermes pins for its own dependencies as a fourteen-day window.
The image had no uv, so every install resolved whatever the index served at that moment.

The image now carries the pinned uv binary in the environment's bin directory, and the launcher sets the same fourteen-day window.
A release published inside that window cannot be resolved, so a package compromised today does not reach a workspace today.
The same resolver and the same window reach a shell the person opens on the desktop.
That shell is interactive and not a login shell, so it reads neither the worker's environment nor the profile entry: the window travels with the resolver itself, through a wrapper on the ordinary path.
A workspace with a resolver in one terminal and none in another would resolve differently depending on which shell ran the install.

This is a resolution bound, not a scan: it delays exposure and makes a resolution reproducible within the window.
It is not a supply-chain control, and the index itself remains whatever guest egress policy admits.

## Non-goals and claims

The install path is an application convenience, not a security boundary.
A durable target is not a review: no approval, no audit record, no provenance lock.
Do not describe the constraints file or the ABI stamp as supply-chain controls; they prevent shadowing and stale binaries, nothing more.
An egress policy that restricts the package index remains the only control over what may be fetched.

## Alternatives considered

Vendoring each package into the image keeps the workspace offline and reproducible, and was rejected as the general answer because it makes the platform the curator of every skill's dependencies.
It remains the right answer for a package the platform itself depends on.

Shipping `uv` would give Hermes its preferred installer and its `exclude-newer` policy.
It adds a binary to the image and is not needed for the pip ladder to work, so it is left for a later record.

Letting the agent build its own environment with the terminal needs no change at all, but nothing persists between turns and each turn pays the installation again.

## Consequences

A workspace can run a hub skill that depends on packages the image does not carry.
The image gains a virtual environment and the launcher two environment variables.
A restricted egress mode that excludes the package index disables installation, and a skill needing one then fails in the guest with an import error rather than silently.

## Amendment 2026-11-12: the agent's pip uses a prefix

The launcher sets `PIP_PREFIX` to `hermes/packages-<version>` for the agent's own `pip install`, in place of `PIP_TARGET`.
With `PIP_TARGET`, pip did not add the commands of a later package to the existing `bin` folder, so a command such as `fastmcp` was not found.
`HERMES_LAZY_INSTALL_TARGET` and the earlier target folder do not change, and the target folder stays importable.
The prefix folder comes after the sealed runtime on the import path, as the target folder does, and its `bin` folder is last in `PATH`.
A process that starts with no `PYTHONPATH`, such as a stdio MCP server, imports both folders from a path file in `/opt/hermes-venv`, after the image's own packages.
The start script writes that file only with packages on and removes it otherwise.
This amendment does not change the egress policy.

## Amendment 2026-11-12: npm through the image's corepack

The image has node and corepack, but no npm, so a skill that needs npm packages could not install them.
With packages on, the start script writes `npm` and `npx` commands that run the image's corepack.
They are in a folder on the guest's `/run` tmpfs, so a boot with packages off has no npm.
Corepack fetches the npm version that it pins by a hash, and keeps it in `hermes/corepack`.
`npm install -g` uses the prefix `hermes/npm`, and its `bin` folder is last in `PATH`.
This amendment does not change the egress policy.
Host egress still decides what npm can fetch, and the commands are a convenience, not a control.
