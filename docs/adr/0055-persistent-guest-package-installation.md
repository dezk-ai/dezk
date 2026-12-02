# ADR 0055: Persistent Guest Package Installation

- Status: Accepted
- Amended: 2026-09-16 by ADR 0067 (not in this repository)
- Decision owners: Product, runtime, security, and operations maintainers

## Second-pass applicability

ADR 0068 (not in this repository) governs the explicitly amended runtime, provider, and image contracts.
Its scope identifies the replaced requirements; historical implementation evidence does not imply migration completion.

## Scope

This is the current staged-profile contract following the approved complexity review.
The prior record (not in this repository) preserves the superseded protocol and implementation checkpoints.
This amendment does not claim deployment or qualification of the replacement behavior.
Historical required tests apply to the historical profile rather than imposing a second active design.

## Context

The product requires persistent user computers and a small set of auditable enforcement boundaries.
ADR 0067 consolidates authority ownership and removes redundant protocols inside those boundaries.

## Decision

The guest uses a pinned immutable base with a workspace-owned persistent writable system layer and home directory.
The package database, installed files, and user configuration survive stop and cold boot.
Users and local agents may use ordinary package installation and guest root within that workspace.
Guest root is untrusted and receives no host mounts, privileged host devices, or cross-user state.
Package downloads and redirects use the same host-enforced generation hostname policy as browser and other guest networking.
Repository presets may populate that policy but create no independent package-policy grant or gateway lifecycle.
Disk capacity and resource ceilings remain enforced by the host.
Package inventory is support information and does not establish a security boundary.

Repair and base migration run offline after fencing the writable disk.
Validate the target image and overlay compatibility before boot.
Preserve recoverable prior data and atomically select a complete replacement manifest.
A crash resumes or rolls back that offline operation without admitting mixed metadata or duplicate writers.
Repair preserves verified home data; reset removes guest execution state and browser sessions under its explicit lifecycle contract.
Online migration and general successor-generation machinery are deferred.
No wording in this record declares the new image or ordinary package traffic qualified before its tests run.

### Compatible boot image selection

ADR 0068 replaces the bounded desktop patch adoption helper.
The trusted boot configuration selects a pinned image while the workspace is stopped and its prior writer is fenced.
The authenticated journal retains the image that was selected for each boot as evidence.
The recorded image is not authorization for a later cold boot.
An overlay cold boot may change only the immutable lower-layer digest.
The owner, disk generation, storage format, architecture, kernel digest, and CPU template must still match.
The [kernel amendment of 2026-11-18](#kernel-point-release-amendment--2026-11-18) also lets a listed kernel of the same stable series change.
Immutable-root changes and every incompatible overlay change use the explicit base-migration path above.
The backend verifies pinned artifact bytes before launching the guest.
No compatible patch needs a workspace adoption command, operator approval, audit receipt, or predecessor copy.
This is a host lifecycle application guard around the existing storage and operating-system boundaries.
It does not qualify a new image or weaken writer fencing or recoverable incompatible migration.

## Consequences

Ordinary compatible patches no longer create an independent migration protocol or retained predecessor copy.
Incompatible migration must preserve existing restrictions, independent service privileges, durable outcomes, and owner bindings.
The backlog (not in this repository) tracks that work without awarding qualification credit for this document change.

## Rejected defaults

- Treating guest state or opaque identifiers as authority.
- Silently widening policy or interpreting incomplete recovery as success.
- Claiming a new deployment passes because historical application tests passed.

## Open implementation decisions

Bounded schemas, migration mechanics, and deployment limits are resolved in the owning implementation lane against ADR 0067.
No new distributed framework is required merely to implement this record.

## Required behavioral tests

The applicable ADR 0067 tests (not in this repository) govern the replacement profile.
Retain existing same-tenant and cross-tenant denial, expiry, replay, crash, and audit-failure coverage for every enabled operation.

## Kernel point release amendment — 2026-11-18

The owner chose this rule on 2026-11-18, so that the guest kernel can follow the patch timeline of [ADR 0294](0294-guest-image-vulnerability-scans.md).
An overlay cold boot may also change the kernel digest, when both kernels are in `KERNEL_SERIES` (`workspaces/storage_profile.py`) with the same stable series, for example 6.18.44 to 6.18.64.
The guest kernel has no modules, and a stable point release keeps the format of the workspace disk.
A kernel of another series, an unlisted digest, or a changed storage format, architecture or CPU template still needs the exact match or Repair system.
Each new kernel pin adds its digest and series to `KERNEL_SERIES`.
This is a host lifecycle application guard. It does not qualify a new kernel; each kernel still needs its own boot check.
