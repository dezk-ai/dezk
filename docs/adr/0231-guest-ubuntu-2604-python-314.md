# ADR 0231: Guest Base on Ubuntu 26.04 with System Python 3.14

- Status: Accepted on 2026-11-02 by the product owner
- Date: 2026-10-30
- Decision owners: Product owner, host and lifecycle lane, model and agent lane

## Scope

This record moves the guest image from Ubuntu 24.04 to Ubuntu 26.04 LTS.
All Python in the guest, including the Hermes runtime, then uses the distribution's Python 3.14.
It defines how an existing workspace moves to the new base, what the member keeps and loses, and how the Hermes runtime and the durable package directory change.
It records the owner's decisions of 2026-10-30.

It does not change the host operating system, which already runs Ubuntu 26.04.
It does not change the microVM monitor, the disk encryption, or writer fencing.
It does not select the Hermes release; re-pins Hermes to 0.22.5 after this record is implemented.
It does not change ADR 0090's resolution window or egress rules for package downloads.
It does not qualify a deployment.

## Context

Every Hermes release after 0.21.5 requires Python 3.14.
In 0.21.6, 0.21.7 and 0.22.5, 45 of 46 core dependencies carry the marker `python_version >= '3.14'`.
The 0.21.6 lock resolves only for Python 3.14 or later.
The guest image installs Ubuntu 24.04 and its CPython 3.12 (`scripts/build_desktop_image.sh`, suites `noble`, `noble-updates` and `noble-security`).
`scripts/hermes_runtime.py` builds the Hermes runtime for `ubuntu-24.04` and `cp312`.
Ubuntu 26.04 LTS ships CPython 3.14; this host runs Ubuntu 26.04.1 with Python 3.14.4.

The owner considered a separate interpreter for Hermes only and chose to move the whole guest instead.
The owner also chose how existing workspaces move: their writable system layer is reset, and their home files are kept.

The guest root is an OverlayFS with an immutable lower image and a writable upper layer on the workspace disk (`guest/desktop/overlay_init.py`).
The upper layer holds packages that a member installed with the system package manager.
Those packages were built for Ubuntu 24.04 and can fail on an Ubuntu 26.04 lower image.
ADR 0068 says that an incompatible storage format requires an explicit migration with recoverable prior state.
ADR 0068 also says that a writable system layer is not silently rebased onto an incompatible filesystem.
ADR 0055 says that every incompatible overlay change uses an explicit offline migration path.

Today a compatible cold boot may change only the lower image digest (`compatible_boot_profile`, `workspaces/storage_profile.py`).
The 26.04 image keeps the storage format `overlayfs-v1`, the architecture, the kernel and the CPU template.
So the current check would accept a 26.04 lower image under a 24.04 upper layer.
This record closes that gap.

Repair system already replaces the writable system layer and keeps verified home data (ADR 0113, ADR 0010).
The provider's `repair` (`workspaces/firecracker.py`) clones the stopped disk into a new disk generation with a new key (`clone_disk_for_repair`, `workspaces/encrypted_disks.py`).
It boots the clone once with `agent_platform.repair=system-v1` (`workspaces/desktop_provider.py`).
In that boot the guest's `prepare_workspace` clears `system/upper` and `system/work` and keeps `home` (`guest/desktop/overlay_init.py`).
The Hermes data directory `/run/workspace/hermes` is on the same disk beside `home` and `system`, and the repair keeps it.
The repair uses the current pinned image (`_pinned_image`), and it retires the predecessor's key only after the successor commits.

The base-image migration coordinator of ADR 0055 (`workspaces/base_image_migration.py`) has an inventory and reinstall phase.
No production code calls it.
This record does not use it, because the owner chose a reset rather than a reinstall.
An internal issue removed that module and its SQLite store on 2026-10-31.

## Decision

### The guest base

The guest image uses Ubuntu 26.04 LTS suites from the Ubuntu archive and security archive, with the archive keyring checked as today.
Every pinned package version in the image build moves to its Ubuntu 26.04 version.
The monitor and the CPU template do not change.
All guest Python uses the distribution's `python3`, which is 3.14.
No guest component uses a second interpreter.

### A base series in the storage profile

The storage profile gains a base series field with the values `ubuntu-24.04` and `ubuntu-26.04`.
A recorded workspace profile with no base series is `ubuntu-24.04`.
`compatible_boot_profile` refuses a cold boot when the recorded and selected base series differ.
So a 24.04 workspace never boots its upper layer on a 26.04 lower image.
This is new work in `workspaces/storage_profile.py` and in the provider's profile assembly.

### How a workspace moves: Repair system onto the new base

A 24.04 workspace moves to 26.04 only through Repair system with the 26.04 image pinned.
The repair runs offline, after the host fences any running generation, under the existing admission rules of ADR 0113.
The successor disk generation records the 26.04 base series.
The guest clears the writable system layer and keeps the home directory and the Hermes data directory, as Repair system does today.
Conversations, connector grants, schedules and company settings are outside the guest and do not change.
Browser profiles and other files under the home directory are kept.
Packages installed with the system package manager are removed with the system layer, and the member reinstalls them.

The host starts the move at the member's next cold boot after the 26.04 image is pinned.
The member does not start the repair.
An active bot turn or desktop window defers the move, as it refuses a repair today.
This automatic start is new work: today Repair system starts only from the account page.

### The predecessor after the move

The successor commit retires the predecessor's key, as Repair system does today.
Its recovery after the move: Dezk Enterprise covers this part; it is not in this repository.

### What members are told

Before the move, the account page and the computer's start screen say that the next start updates the computer's system.
The notice says that installed system packages are removed.
It says that home files, browser sign-ins, conversations and connections stay.
It says that the member reinstalls the packages they need.
After the move, the member sees one notice that the update finished, with the same list.
A failed move leaves the 24.04 workspace stopped and unchanged, and the member sees that the update failed and can try again.
The text follows the plain-message rules for tenant pages.

### The sealed Hermes runtime

The Hermes runtime is built for Python 3.14 on Ubuntu 26.04 and sealed in the image.
Hermes's own lazy installation stays off.
Hermes's package manager `pm` is not shipped in the image.
The platform bootstrap puts the workspace's durable package directory at the end of `sys.path` itself.
This replaces the Hermes function `activate_durable_lazy_target`, which Hermes 0.22.5 removed.
`PIP_TARGET`, the pinned `uv` resolver and its fourteen-day window of ADR 0090 stay.
So an explicit `pip install` in the terminal or by the agent still installs into the durable directory, and later turns import it.
Hermes no longer installs a skill's dependencies by itself; upstream Hermes 0.22.5 removed runtime installation as well.

### The durable package directory and Python 3.14

Packages in the durable directory were installed for Python 3.12.
Compiled packages for Python 3.12 do not load on Python 3.14.
The durable directory becomes specific to the Python version, for example `hermes/site-packages-3.14`.
The 3.12 directory stays on the disk but is not on the import path.
The member or the agent reinstalls what it needs, and the move notice says so.

### File undo with Hermes 0.22.5

When Hermes is re-pinned under an internal issue, the file undo preview shows the diff only.
Restore uses Hermes's `restore(safe=True)`, which does not overwrite files the member edited and reports them after the restore.
The member sees which edits were kept.
This replaces the earlier preview of user-edited files, which used the Hermes function `safe_restore_plan` that Hermes 0.22.5 removed.

### Until the re-pin

Until Hermes 0.22.5 is pinned, the guest keeps Hermes 0.21.5 with the backported 0.21.6 git-filter fix of an internal merge request.
If Hermes 0.21.5 does not install on Python 3.14, the image change and the re-pin ship together.

### Claims

The microVM is the operating-system boundary between members.
The base series check, the automatic move, the notices and the sealed runtime are application guards.
The package directory and the resolution window are application conveniences, as ADR 0090 says.
Disk encryption, key retirement and writer fencing keep their existing boundaries.

## Consequences

Hermes releases that require Python 3.14 can be pinned.
The guest uses one Python, from the distribution, with distribution security updates.
Every existing workspace loses its installed system packages once, and its Python packages need a reinstall.
Members keep their files, browser sign-ins and everything outside the guest.
The ADR 0055 base-migration coordinator stays unused; a later record can delete it or use it for a reinstall.

This record amends ADR 0055, which says that every incompatible overlay change uses the base-migration path; this base change uses Repair system instead.
It amends ADR 0090: the runtime is sealed, Hermes lazy installation is off, the bootstrap owns the package directory, and the directory is specific to the Python version.
It amends ADR 0113: the host can start Repair system for a base move without the member's request.
It changes ADR 0081's guidance blocks only through the re-pin of an internal issue.

## Rejected defaults

- A second Python 3.14 interpreter for Hermes only, from python-build-standalone. The owner chose one distribution Python for the whole guest.
- Booting a 24.04 upper layer on a 26.04 lower image. ADR 0068 forbids a silent rebase onto an incompatible filesystem.
- Reinstalling each member's package list on 26.04. The owner chose the reset.
- Keeping 24.04 workspaces until each member opts in. It keeps two base images and two Hermes runtimes in service.
- A Hermes environment on each workspace disk, managed by `pm`. `pm` cannot layer on a sealed runtime, because its first writable generation replaces the payload (`pm/install.py` in Hermes 0.22.5). That puts a network-installed runtime on every disk, and a member's package change can break the agent.

## Open implementation decisions

- The exact Ubuntu 26.04 package pins, including the browser, the desktop and git.
  Owner decisions on 2026-10-30 for the desktop:
  the task bar stays sfwbar 1.0 beta 13, built from its pinned source, because Ubuntu 26.04 does not package it;
  labwc 0.9.3 and wlroots 0.19.2 are the Ubuntu 26.04 packages;
  wayvnc 0.10.2 with Neat VNC 1.0.3 and aml 1.0.0 stays a pinned source build, because the 26.04 wayvnc 0.9.1 can leave a grey screen (cursor build (not in this repository)).
  Under a headless labwc with the same task list and clock, sfwbar used 18.3 MiB PSS and 25.1 MiB RSS, and waybar 0.15.0 used 36.8 MiB PSS and 43.6 MiB RSS, in two runs each.
  The task bar runs in every computer, including bot sessions (`guest/desktop/session.sh`).
  Every other package is the version of the Ubuntu snapshot `20261030T000000Z` that `scripts/build_desktop_image_2604.sh` installs; the image manifest records it (image results (not in this repository)).
- Whether the guest kernel 6.18.44 needs an update for Ubuntu 26.04's systemd. If it does, the kernel digest changes, and the base series check still governs the move.
  Answered on 2026-10-30: the pinned kernel boots the 26.04 base and its systemd 259 with no failed unit, so it needs no update (base root results (not in this repository)).
- Whether Hermes 0.21.5 installs on Python 3.14, which decides whether the image change and the re-pin ship separately.
- The final notice text.
- How many moves the host runs at the same time on one host.

## Required behavioral tests

- A 24.04 workspace whose next boot selects the 26.04 image does not boot its old system layer; it moves through the repair path or stays stopped.
- After the move, the home files, the browser profile and the Hermes data directory of the 24.04 workspace are present, the system packages it installed are absent, and the workspace boots on 26.04.
- A failed or interrupted move leaves the 24.04 workspace recoverable and never activates two generations.
- An active bot turn or desktop window defers the move.
- The member sees the notice before the move and the result after it.
- On the guest, `python3` is 3.14, and the Hermes worker runs from the sealed runtime with no `pm` command present.
- An explicit `pip install` in the terminal installs into the Python 3.14 package directory, and a later turn imports it.
- A package in the 3.12 directory is not imported.
- Hermes does not install a package by itself during a turn.
- The guest qualification checks for the desktop, the browser, egress, package installation and a Hermes turn pass on 26.04, with a live turn on Claude Haiku 4.5.
- Restore computer: Dezk Enterprise covers this part; it is not in this repository.

## Pin on main — 2026-10-31

The owner decided on 2026-10-31 to pin the 26.04 image on main, which reaches each install at its next release.
Each stopped workspace moves through Repair system before its next cold boot, as slice 2 defines.
The pin, the archive fix for the `base_series` profile field and the move qualification are recorded in the image results (not in this repository).

## Exit of the 24.04 series — 2026-11-19

This section states when the 24.04 series leaves the code.
The 24.04 series leaves when no computer on any install records it.
The restore window: Dezk Enterprise covers this part; it is not in this repository.
A computer with no `base_series` field in its storage profile records 24.04.

### What left on 2026-11-19

- The Hermes 0.21.5 pin of `scripts/hermes_runtime.py`, its metadata directory `guest/hermes/runtime/` and the git filter backport patch.
- The 24.04 image build `scripts/build_desktop_image.sh`.
- The company plugin check reads the 0.22.5 wheel inventory, which the guest runs. Before, it read the 0.21.5 inventory.

A move needs none of these.
Repair system clones the disk and starts the successor on the current 26.04 pins.

### What stays

- `DEFAULT_BASE_SERIES` and the 24.04 value in `workspaces/storage_profile.py`, so a stored 24.04 profile reads correctly and its next cold boot moves it.
- The move path in `workspaces/member_vm_recovery.py` and `base_series_move` in `workspaces/firecracker.py`.
- The browser computer image, which a build script outside this repository builds on 24.04. ADR 0294 lists it as a later step.

### Remaining exit condition

The test install had none.
When no install records 24.04, the 24.04 value can leave `storage_profile.py`.
The restore window: Dezk Enterprise covers this part; it is not in this repository.

This section does not change the move rules.
