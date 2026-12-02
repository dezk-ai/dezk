# ADR 0025: Stacking Guest Desktop with labwc

- Status: Accepted on 2026-10-23 by the product owner (status review)
- Date: 2026-09-09
- Decision owners: Product, runtime, and security maintainers

## Status review — 2026-10-23

The product owner accepted this record because labwc replaced Sway in the shipped image.
The session runs labwc 0.9.1 from a pinned source build in `/opt/desktop-cursor`.
Interactive sessions also run wayvnc 0.10.2 from that build.
The Ubuntu labwc 0.7.1 and wayvnc 0.7.2 packages named below stay pinned in the image, and bot sessions use the Ubuntu wayvnc.
The browser is pinned Chromium from the Debian 13 security archive.
The 480 MiB and 512 MiB limits apply only to the `compact` profile.
Member computers use the ADR 0139 (not in this repository) sizes.

## Current applicability — 2026-09-16

ADR 0067 (not in this repository) governs this record’s current profile and supersedes conflicting staged requirements below.
Retained contract within the staged scope.
A conventional guest desktop directly improves usability.
Earlier requirements for deferred capabilities apply only if those capabilities are explicitly activated and qualified.
This amendment changes design scope, not recorded implementation results.

## Scope

This record replaces the guest compositor selected in ADR 0019 (not in this repository) with a stacking window manager.
It amends ADR 0019's naming of Sway and keeps every other ADR 0019 and [ADR 0020](0020-renewable-desktop-authority.md) rule unchanged.
It does not change the desktop gateway, the RFB filter, the vsock relay, host egress, or the web home.
It does not add applications beyond the browser, file manager, and terminal already in the default image.
[ADR 0055](0055-persistent-guest-package-installation.md) later allows subject-private guest software installation without changing this default image set.
It does not qualify a production deployment or publish a security guarantee.

## Context

The guest desktop runs Sway 1.9 in headless mode behind wayvnc.
Sway is a tiling compositor driven by keyboard bindings.
It cannot draw title-bar buttons, so a window has no close, maximize, or minimize control.
New windows tile unless a fixed rule floats them, and the top bar shows shortcut hints rather than open windows.
The product's primary users are people without engineering support who expect a conventional desktop.
Sway is therefore the wrong treatment for the workspace's interactive use, even though it was the right choice for proving the display pipeline.

Ubuntu 24.04 packages labwc, a stacking compositor built on the same wlroots library Sway uses.
wayvnc supports any wlroots compositor and already runs on the wlroots headless backend in this image.
Switching the compositor therefore leaves the display and input path that has real evidence untouched.

## Decision

### Compositor and panel

The guest desktop uses labwc `0.7.1-1build1` from Ubuntu 24.04 in place of Sway.
It keeps wayvnc `0.7.2-1build2`, Xwayland, pcmanfm, and xterm.
The pinned Chromium build uses guest Xwayland and disables optional post-fork stack-guard rotation in sandboxed child processes.
It adds sfwbar `1.0~beta13-1build2` with only a task list and clock.
It adds fuzzel `1.9.2-1build2` with an initial application directory containing Browser, Files, and Terminal launchers.
No panel module that opens a network connection is enabled.
Sway and its configuration are removed from the image.

### User-visible behavior

Every window has a server-side title bar with minimize, maximize, and close buttons.
A window can be moved and resized with the pointer.
The first browser window opens maximized; later windows open cascaded and unmaximized.
The panel lists open windows and switches focus on click.
A right-click on the desktop opens a fixed menu with Browser, Files, and Terminal.
The launcher opens with Super+Space and reads the merged guest's standard XDG application directories after ADR 0055 activation.
Standard desktop-entry visibility rules hide support packages that do not declare a user-facing application.
The headless output remains 1024 by 768 so the web home's desktop frame is unchanged.
The guest records whether Files and Terminal are open on the workspace disk and starts those applications after a fenced restart.
Chromium continues to retain its profile on the workspace disk.
This application restoration does not preserve unsaved process memory or terminal jobs.

### Preserved contracts

The five web home shortcuts keep their exact key combinations and meanings.

| Shortcut | Keys | Action |
| --- | --- | --- |
| Browser | Super+B | Launch or focus the browser |
| Files | Super+F | Launch the file manager on the workspace home |
| Terminal | Super+Return | Launch the terminal |
| Address bar | Ctrl+L | Passed through to the focused browser |
| Close window | Super+Shift+Q | Close the focused window |

The compositor, panel, and launcher are untrusted guest code and hold no authority.
The relay, the vsock port, the RFB filter's raw-display negotiation, and the gateway's ticket and window rules are unchanged.
Guest networking remains subject to host-opened egress windows.
This record leaves the workspace disk layout, user identity, and privilege drop unchanged, while ADR 0055 separately adds the persistent overlay and guest-local sudo profile.

### Image and provider changes

The image build script installs the new packages by exact version and removes Sway.
The executable spike derives from the pinned qualified Sway desktop image because the earlier intermediate browser image was not retained.
The guest desktop directory carries the labwc configuration, menu, and autostart files in place of the Sway configuration and status script.
The image manifest records the new packages and guest-file digests.
The desktop provider's image revision string names labwc and this record, and its expected image digest is replaced only by a digest produced from the committed build script.
The desktop provider sets a 512 MiB memory ceiling and zero swap explicitly.
The desktop guest receives 480 MiB of RAM within the host-enforced 512 MiB Firecracker cgroup ceiling.
The guest permits virtual memory reservations because Chromium's sparse reservation exceeds the zero-swap heuristic commit limit without consuming the reserved range as physical memory.
The host cgroup remains the operating-system boundary for physical memory and keeps swap disabled.
The earlier desktop prototype inherited the browser provider's 1536 MiB ceiling, so the claim that 512 MiB was already current did not match the implementation.
No Django, gateway, relay, or egress code changes.

### Qualification harness

The harness's focus check reads Sway's IPC tree and must be replaced.
It uses wlrctl `0.2.2-1` inside the guest to test the expected application identifiers for active state.
wlrctl cannot enumerate an unknown focused identifier, so failure diagnostics retain the candidate identifiers and relevant guest process state.
The image uses wlr-randr `0.3.0-1` to set the headless output to 1024 by 768 before wayvnc starts.
These tools are present only in the image, never on the host.
The check keeps the same six-second deadline and the same diagnostic output on failure.

## Consequences

The desktop becomes usable by pointer alone, which is what interactive workspace use requires.
The image digest changes, so the desktop checkpoint and the renewable desktop fixtures must be re-run before their evidence applies to the new image.
Guest memory is expected to stay within the explicit 512 MiB cgroup ceiling and must be measured.
ADR 0019 continues to govern desktop sessions with the compositor name read as labwc.

## Rejected defaults

- Reconfiguring Sway to float windows. It cannot draw title-bar buttons and still leaves closing on a shortcut.
- An X11 stack with Xvfb, openbox, and x11vnc. It replaces the display server, the RFB server, and the browser's output path that ADR 0019 accepted and that has live evidence.
- GNOME, KDE, or Weston. wayvnc does not support them.
- Changing the web home shortcuts or the desktop frame size as part of this change.
- Accepting a rebuilt image digest without the committed build script producing it.

## Spike choices

The Ubuntu Noble package spike selected sfwbar because it adds 11 packages to the current image while waybar adds 34 and pulls audio, power, and multimedia services that the required panel does not use.
The spike selected fuzzel and an isolated application directory for the fixed M2 image.
ADR 0055 later amends that choice to the merged guest's standard XDG application directories so user-installed graphical applications can appear in M3.
The spike selected wlrctl because Ubuntu Noble does not package lswt.
The spike selected wlr-randr because its packaged command supports an explicit custom 1024 by 768 mode.
The initial image keeps xterm and the packaged labwc theme, font, and cursor defaults.
Sfwbar memory use, headless task-list interaction, and pointer behavior still require live guest qualification.

Amendment 2026-10-30 (ADR 0231): Ubuntu 26.04 does not package sfwbar.
The owner kept sfwbar on the 26.04 image, built from its pinned 1.0 beta 13 source with no optional modules, instead of the 26.04 waybar 0.15.0.
With the same task list and clock under a headless labwc, sfwbar used 18.3 MiB PSS and waybar used 36.8 MiB PSS.
The look of the panel does not change.
The 26.04 image uses the Ubuntu labwc 0.9.3 package.

## Required behavioral tests

1. The existing desktop checkpoint checks pass on the new image: login over TLS, desktop attachment, keyboard input, file creation, file-manager launch, expiry, reconnection, and release.
2. Each of the five web home shortcuts produces its documented action in the guest.
3. A window closes from its title-bar button and the harness observes focus return to the remaining window.
4. A window moves and resizes by pointer drag through the RFB path.
5. The panel switches focus between two open windows on click.
6. The root menu and the launcher each start the browser, file manager, and terminal.
7. The launcher lists only declared base-image and current-workspace applications, hides non-application support packages, and the panel opens no network connection.
8. Install a graphical application under ADR 0055 and prove its desktop entry appears only in the owning workspace.
9. The harness focus check identifies the browser, file manager, and terminal by identifier through the new lister.
10. Guest memory under the desktop workload stays within the cgroup ceiling with zero swap and no OOM event.
11. Stop, restart, and a fresh generation start the desktop cleanly with no Sway process or socket present.
12. The relay, gateway, and egress fixtures pass unchanged against the new image.
13. Open Files and Terminal, fence the guest, and verify that a fresh generation starts both applications from workspace state.
14. Close Files and Terminal before fencing and verify that a fresh generation does not start either application.
