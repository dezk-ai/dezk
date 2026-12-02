# ADR 0110: Shared Visible Browser and Desktop Watching

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-09-25
- Updated: 2026-09-26 after product owner clarifications on the shared browser and automatic handoff
- Decision owners: Product, runtime, host, and security maintainers
- Amends: [ADR 0030](0030-host-relayed-browser-tool.md)'s browser instance and profile rule; ADR 0019 (not in this repository)'s manual desktop release and bot queue rule; ADR 0021 (not in this repository)'s desktop handoff rule

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Status review — 2026-10-24

The product owner accepted this record because the shared visible browser, the watch view, Take control, and the two-login takeover are built.
The 2026-10-02 amendment brought back the Release computer control, so the decision text and test 15 are out of date.
The watch view opens on a browser tool call (2026-10-12 amendment).
The file name says "per-bot browsers", which is a rejected default.
An internal change decides the dispatch path and the kept handoff call.

## Note: agent browser sessions — 2026-11-20

ADR 0300 (not in this repository) has an amendment of 2026-11-20 that conflicts with this record.
The owner accepted that amendment on 2026-11-21.
This record keeps one shared visible browser and one profile for the member and all agents.
The amendment adds a hidden browser session with its own profile for each agent, behind a switch on each agent that is off by default.
With the switch on, a turn of that agent in an automated generation uses the agent's session and not the shared browser.
A turn beside the member's open desktop still uses the shared browser, and the watch view still shows only the shared browser.
The owner decided on 2026-11-20 that the watch view does not show an agent session; a member who wants to watch an agent keeps that agent's switch off.
For the turns that rule A4 of the amendment names, the amendment replaces this record's rule of one shared browser and one profile.
For each other turn, this record's decision does not change, and its status does not change.

## Amendment: the agent shares the member's open computer, one step at a time

- Date: 2026-11-14
- Status: Accepted on 2026-11-14 by the product owner, with scheduled turns included
- Decision owner: Product owner
- Source: An internal issue, a recording of 2026-11-13
- Amends: the 2026-10-02 amendment below; [ADR 0047](0047-concurrent-desktop-and-bot-dispatch-channels.md) "Exclusive interface modes"

### Problem

A member opened the agent's computer and signed in to a site in its browser.
The member then asked the agent to read that site.
The member did not choose Release computer first.
The turn stopped with the general refusal text, because the host refused to start the computer for the agent's browser step.
Once the same request ran beside the open desktop with no browser tools, and the agent could not read the site.
In both cases the member must know that the computer is exclusive, and choose Release computer before asking.
The member expected the agent to use the browser that they had just signed in to.

The exclusive rule protects two things.
The member and the agent do not send input to one screen at the same time.
The audit record of each agent browser step names one actor.
It does not protect a security boundary.
The member and their agent are one principal on the member's own computer.
Agents that share a workspace are already not isolated from one another.

### Decision

The member's open computer and an agent turn share one running generation, one browser and one profile.
Control moves at each agent browser step, and the computer does not fence or boot again.

1. A turn that the queue admits beside the member's desktop receives the browser tools of an automated turn.
2. Before each browser or computer-control step of that turn, the host takes an input lock on the member's attachment.
3. While the lock is held, the gateway drops the member's keyboard, pointer and clipboard input, as it does for a watch view.
   The display stays live, so the member watches the step.
4. The page shows "The agent is using the browser" and a Take control control while the lock is held.
5. When the step ends, or its deadline passes, the host releases the lock and the member's input returns.
6. Take control keeps its current meaning: it cancels the agent's turn and returns input at once.
7. The browser guardian binds the step to the turn's dispatch for the step's duration.
   Network records and audit records of the step name the turn's run, which is its dispatch's admission slot, and the member's window, as for an automated window.
8. A member's input that arrives while the lock is held is dropped, never queued and replayed.
9. A step does not start while the member's attachment has unconfirmed input in flight; the host waits up to its step deadline, then refuses the step with its own code.
10. A scheduled turn shares the member's open computer in the same way.
    It no longer waits for desktop expiry or a member's release.
11. There is no private login handoff: it was never built, and the guardian no longer accepts its mode (2026-11-14).
    A member signs in on their open desktop, where rule 2 holds their input only during an agent's browser step.

### Failure semantics

- If the lock cannot be confirmed, the step does not run and the turn gets a closed code with its own text.
  The text tells the member what to do; it does not send them to an administrator.
- If the lock is not released within the step deadline plus a grace period, the host fences the agent's binding and returns input to the member.
- If the member's attachment closes during a step, the step continues, and later steps run with no lock to take.
- A refusal never becomes the general `operation-denied` code.

### Claims

The input lock is an application guard in the desktop gateway, not an operating-system boundary.
Audit attribution of a shared step depends on that guard.
This amendment does not claim that a member cannot affect the guest during a step through other channels, such as a terminal they opened before the step.

### Consequences

- The member no longer needs Release computer before asking the agent to use the browser.
- The refusal and the "works without its browser" note of an internal change no longer occur for a member's own open computer.
- A coexisting turn needs a new qualification that covers browser tools and the input lock.
- ADR 0047's rule that a coexisting bot has no browser, pointer, keyboard or screen operations changes for the member's own desktop only.

### Required behavioral tests

1. A turn beside the member's open desktop uses the browser, and the member's input during the step does not reach the guest.
2. The member's input returns after the step, and after a step deadline that the agent does not release.
3. Take control during a step cancels the turn and returns input.
4. A step refused for an unconfirmed lock shows its own code and text.
5. The guardian refuses a `private-login` window and binds a bot channel only beside a `user-interactive` window.
6. The audit record of a shared step names the turn's run (its dispatch's admission slot) and the member's window, and the member's input of the same minute is outside it.
7. A scheduled turn that starts while the member's desktop is open uses the browser under the lock.

### Built and qualified — 2026-11-14

Wording change of 2026-11-14 (no behaviour change): rule 7 and required test 6 said that a step's records "name the dispatch".
The guardian's dispatch label is one host constant for every run, so it identifies no run.
A step record identifies the dispatch by the turn's run, which is the bot channel's admission slot, as an automated window's step record does.
Rule 7 and test 6 now say so.

Built this amendment.

Scheduled turns already used the coexisting channel like a Send, so rule 10 needed no code.
A deferred turn whose computer does not start now fails with `computer-not-started`.

### Not covered

Control of one member's computer by another member's agent.
Two agent turns that share one desktop at the same time; ADR 0067 keeps one bot channel.
Hand-over between two browser logins of one member, which the 2026-09-27 amendment covers.

## Amendment: the watch view opens when a turn uses the browser

- Date: 2026-10-12
- Decision owner: Product owner, through the GUI sweep in an internal issue

This amendment changes when the web client opens the watch-only view described in "Exclusive control and watching" below.
The view no longer opens because the bot's generation is ready.
A plain chat turn wakes the computer, and the restored screen still shows what earlier turns left open.
The sweep found a full-screen image from an earlier test shown after a plain message.
The view now opens by itself once the running turn makes a host-observed browser tool call.
Until then the card says that the computer is on and offers Watch bot.
A watch of the member's own interactive desktop from another login still opens at once.
Hiding the view still keeps it closed until the next generation.
This is a client presentation rule, not a privacy control: Watch bot shows the same screen at any time.

## Amendment: Send no longer hands over the computer

- Date: 2026-10-02
- Decision owner: Product owner

This amendment changes the manual Send handoff in "Exclusive control and watching" below.
A Send no longer retires the member's desktop window.
Every Send fenced and rebooted the workspace, so the shared browser restarted and restored its tabs even for a turn that never used the screen.
With the member's desktop open, the queue admits the turn beside it when [ADR 0047](0047-concurrent-desktop-and-bot-dispatch-channels.md) allows.
That turn has no browser, pointer, keyboard, or screen tools, and the desktop and its browser are not touched.
When the bot needs the browser, it says so, and the member releases the computer with the Release computer control and asks again.
When no desktop is open, a turn runs in an automated generation with the shared browser as before.
When the turn cannot run beside the desktop, it waits for the desktop to be released or to expire.
The Send control no longer says that sending gives the bot control of the computer.
The server-bound handoff call, its receipts, and its tests are kept for an explicit hand-over control; no Send produces one now.
The trade-off is one extra step for browser work while the member watches the desktop, in exchange for no interruption on every other turn.
A scheduled turn still waits for normal desktop expiry or a member-initiated release.

## Amendment: explicit control transfer between the member's browser logins

- Date: 2026-09-27
- Decision owner: Product owner

The member may be signed in through two browser logins for the same subject and workspace.
Both logins report the same current workspace generation and show its desktop display.
The login without the interactive attachment uses the existing view-only relay.
That relay drops keyboard, pointer, and clipboard input before it reaches the guest.
Only the login holding the interactive attachment can send desktop input.
An explicit Send from either login may hand the current desktop to that turn.
An explicit Open desktop request with `{"takeover":true}` may move desktop control to the requesting login.
The host derives both logins' owner bindings from current trusted session authority.
The host checks that the requester and current desktop have the same tenant, subject, and workspace.
The host binds Send to the exact desktop generation and slot retained when that turn was queued.
The gateway checks that exact slot before closing the previous desktop.
The gateway closes the previous input and display channel and confirms its host fence before another desktop or bot can be admitted.
An uncertain retirement leaves the old slot reserved and the new request pending or refused.
A stale Send cannot close a successor desktop.
A ticket request without the explicit takeover flag does not close another login's desktop.
History reads, background polls, scheduled turns, and a different owner never take control.
The first login's viewer receives a session-ended closure when control transfers.
This amendment replaces the earlier rule that a Send from another login must wait for desktop expiry.
It does not authorize two simultaneous interactive attachments, change browser policy, or grant a login control of another owner's workspace.

The required behavioral checks are a same-owner two-login Send, a second-login view-only display, an explicit desktop takeover, a different-owner refusal, stale-slot replay, and unconfirmed-fence refusal.

## Scope

The member and their bots use the same visible browser session and subject-owned profile.
The desktop and browser are visible in a watch-only view while a bot controls the computer.
An authenticated manual Send transfers control without a separate Release Computer button.
The member may request control back.
This record does not change browser tool schemas, review, policy, audit, provenance, or call bounds.
It does not isolate bots sharing a workspace or qualify production deployment.

## Context

ADR 0019 selected one browser profile shared between the member and their bots.
ADR 0030 launches a separate headless Chromium process for a bot window and opens a blank target.
Its profile lock refuses attachment while the member's visible Chromium process is alive.
ADR 0110 originally proposed a separate browser and profile for each bot.
The product owner clarified on 2026-09-26 that separate browsers do not meet the requirement.
A bot must be able to use the browser session and page the member sees on the desktop.
The product owner also clarified that the desktop and browser must stay visible while the bot works.
The current Release Computer button makes a manual bot turn wait for a second action.
The manual Send action is the member's explicit request to hand control to that bot turn.

## Decision

### One browser session

The workspace has one subject-owned browser profile and one visible Chromium instance at a time.
The member and every admitted bot use that browser's open tabs, cookies, and sign-ins.
No per-bot profile or hidden headless browser is created for this flow.
The browser remains visible on the guest desktop while either party controls it.
The automated generation starts its visible browser before the watch view reports the computer ready.
The browser stays visible throughout bot control, including while the bot uses non-browser tools.
The web client shows a separate activity status for work that does not change the screen.
Fencing can end the old Chromium process before the next control window starts.
The new process uses the same persisted profile rather than a separate bot browser.
After a fenced generation, the browser must restore its last session and selected tab before a bot is told it can inspect the member's page.
An unverified restore is explicitly unavailable, never an empty page presented as the member's browser.
The first bot browser action uses the selected visible tab unless the bot explicitly navigates.

### Exclusive control and watching

The member's interactive control window and a bot's automated control window do not overlap.
A manual Send from either current login for the same owner creates a server-bound handoff request for that exact turn and desktop window.
The client supplies neither the effective owner nor the window authority.
The Send control explains that sending gives the bot control of the computer.
The trusted host retires the member's input window and waits for its privileged channels and network state to be fenced before admitting the bot.
A trusted chat adapter makes one manual handoff call only after it durably queues the submitted turn.
The closed call contains exactly owner, login-session digest, turn, desktop generation, and desktop slot from authenticated source and admission state.
The first enqueue durably records the current desktop generation and slot with that turn in the same transaction.
A replay uses that retained binding and cannot select a later desktop slot.
The client supplies none of those bindings.
The gateway returns retired, absent, or pending.
Retired means the exact desktop slot has a confirmed fence and retirement receipt.
Absent means that the source login is no longer current or the exact desktop slot changed.
Pending means that exact attachment was closed to input but retirement could not yet be confirmed.
Only the queued turn's trusted source login may produce a matching handoff claim.
The run and slot identifiers are lookup keys and do not authorize a handoff by themselves.
The queued turn remains queued for absent or pending results while a desktop slot still exists.
A retry for the same turn checks the same desktop slot and never closes a successor attachment.
A repeated submission with the same request identifier cannot retire another window or dispatch a second turn.
If retirement is uncertain, the turn stays queued and member input remains closed until the state is reconciled.
History reads, bot requests, and submissions from another owner do not retire a member's active desktop.
A retry can retire only the exact desktop slot retained by its original Send.
A scheduled turn waits for normal desktop expiry or an explicit member-initiated handoff.
The web client automatically opens a watch-only view when the bot's generation is ready.
The gateway sends frames and drops every keyboard, pointer, and clipboard event from that attachment.
Watch start and end go to the audit sink under ADR 0103.
The member can hide the view without changing bot control.
Take control cancels the active turn, retires the bot window, and fences its privileged channels before fresh member input is admitted.
The watch status names the current bot run as a lookup key for Take control.
The authenticated Take control request carries only that run key.
The trusted chat adapter derives and compares the owner from its login session and the desktop registry.
It cancels only if the current bot admission still holds that exact run.
The call returns pending, ready, or absent.
Ready requires the exact run to be retired and no bot channel to remain.
Absent never cancels a successor run.
An interrupted browser call remains unknown unless its exact terminal result was recorded.
The member then controls the same browser and profile.
After a normal bot completion, Use computer obtains a fresh interactive attachment.
The web client has no Release Computer button.
The existing authenticated release operation remains available to retire authority on disconnect, sign-out, expiry, and confirmed teardown.

### Browser attachment contract

A guest-local controller owns the visible Chromium instance and its debugging pipe.
The relay attaches through a fixed guest-local Unix socket.
No guest CDP TCP listener, arbitrary CDP passthrough, or host port forwarding is added.
The guest controller and relay are untrusted and grant no owner, policy, or audit authority.
The host sends only fixed browser commands after ADR 0030's review, policy, and audit gates.
The controller names the selected visible tab and its current URL before a command uses it.
The host treats that report as untrusted context.
The relay preflight request has exactly schema version, inspect-selected action, window, generation, and request identifier.
Its bounded reply has exactly target identifier, URL, and selected state.
The target identifier is a lookup key, never authority.
The reviewed execute request carries the same target identifier and a digest of the preflight URL beside the existing fixed action arguments.
The guest controller checks the selected target and URL digest again immediately before executing.
Unknown fields, mismatched bindings, or changed state deny without performing the fixed action.
The host reserves audit capacity before a preflight that can start Chromium.
It records a failed preflight as denied or unknown according to whether launch or inspection may have occurred.
For a member-opened tab, the host resolves its route under the current bot window and pinned hostname policy before reading or acting.
The host rechecks the target and route immediately before forwarding a reviewed command.
A missing tab, changed target, unsupported URL, unavailable route, or policy denial refuses the command without a browser effect.
The relay never silently creates a blank target to answer a request about the member's selected tab.
The controller identifies the selected page through Chromium's page visibility state.
Missing or multiple visible pages are unavailable.
A visible blank page is reported as unrestored and can only receive an explicit reviewed navigation.
The member's browser shortcut asks the guest-local controller to open a new window in its existing Chromium process.
The host reserves separate audit events for initial inspection and the current-state inspection after review.
After member input closes and before the lifecycle journal leaves `running`, the host sends one fixed `shutdown-for-fence` request to the current generation's browser proxy.
The proxy forwards that exact request to the guest-local controller.
The controller records the selected URL in the subject profile, closes Chromium through its debugging pipe, and syncs the guest filesystem before acknowledging.
The host then performs the independent compute, network, and channel fence even if the guest request fails or times out.
The lifecycle journal advances to `stopping` after the bounded flush attempt, so the guardian cannot observe a stopped authority and fence the guest before the flush finishes.
The guest acknowledgement is an availability hint and grants no authority to retire a window or start another generation.
On the next generation, the controller compares the one-time selected URL checkpoint with the visible selected tab before reporting it as restored.
A missing or mismatched checkpoint reports the tab as unrestored until an explicit reviewed navigation succeeds.
The shutdown request has exactly `{"action":"shutdown-for-fence"}` and a successful reply has exactly `{"flushed":true}` inside the existing relay envelope.

### Authority and limits

An admitted bot with browser automation authority can encounter any site where the member is signed in through this profile.
The browser capability is an application guard, and the host-relayed command is a broker boundary.
The host egress policy remains an operating-system boundary for guest networking.
Guest code shares the member's workspace authority and can manipulate the browser outside the host-relayed tool path.
Unmediated browser actions have no semantic approval or exact browser-action audit guarantee.
This record does not claim that every possible bot-originated browser action is mediated.
Browser credentials remain in the guest; connector tokens remain outside it.

## Consequences

The bot can inspect the page the member left open after manual Send transfers control.
The member sees the bot's desktop and browser during control and can take control back.
Windowless tools may leave the displayed page unchanged, so the activity status remains necessary.
Every admitted bot may encounter the member's signed-in sites.
The headless relay and desktop launcher need a common guest-local controller.
The relay's profile-lock denial cannot remain the normal handoff path.
One browser avoids the second-browser memory estimate, but restore and memory still require live qualification.

## Rejected defaults

- A separate profile or browser per bot, because it cannot inspect the member's open page.
- A fresh headless process with the member's cookies, because cookies do not preserve the selected live tab.
- Removing a live browser's profile lock to launch another process.
- Letting a watch-only member send input during bot control.
- Requiring a separate Release Computer click after manual Send.
- Letting a scheduled turn or another owner's login close the member's desktop to start a bot.
- Claiming that every windowless bot action appears on the desktop.
- A guest CDP TCP listener or unrestricted host CDP command.
- Treating a guest-reported URL as host authorization.
- Claiming review or exact audit for unmediated guest browser actions.

## Open implementation decisions

- The controller's bounded Unix socket framing, peer checks, and process restart behavior.
- How the controller identifies the foreground tab after Chromium restart.
- The exact durable handoff receipt between chat submission, desktop admission, and bot dispatch.
- The reconnection rule when a member hides and later reopens an active watch view.
- Live memory and restored-tab measurements on the pinned guest image.

## Required behavioral tests

1. Open and select a page through the desktop, press Send once, and have the admitted bot read that same page without navigating or a Release Computer click.
2. Return desktop control after a bot action and observe the same tabs, cookies, and selected page.
3. Fence and restart the guest, then prove the selected tab is restored before a bot read or return explicit unavailability.
4. Deny a bot without browser authority before any relay command.
5. Deny a member-opened tab outside the bot's admitted hostname policy.
6. Change the selected target or URL between preflight and execution and observe denial without a browser effect.
7. Show the desktop and browser automatically in a watch-only view during bot control, with no keyboard, pointer, or clipboard input reaching the guest.
8. Show an accurate activity status while a windowless bot tool leaves the browser unchanged.
9. Take control during an in-flight browser call and observe an unknown result, retired bot control, and only then fresh member input.
10. Queue a scheduled turn behind active desktop control without silently retiring it.
10a. Send from a second login for the same owner and retire the exact first-login desktop before admitting the bot.
10b. Explicitly open the desktop in a second login and confirm the first viewer closes before new input is admitted.
11. Replay the manual Send request and confirm one handoff and one bot dispatch.
12. Fail or lose a fencing acknowledgement and confirm no overlapping input authority or bot dispatch.
13. Verify one visible Chromium process and profile, with no headless process or guest CDP TCP listener.
14. Verify the existing review, policy, audit, provenance, call bounds, and host egress checks still apply.
15. Confirm the web client has Send, watch, Take control, and Use computer states without a Release Computer button.

## Implementation slices

1. Define the closed handoff call and fake between chat submission, desktop retirement, and bot dispatch.
2. Define a closed guest-local controller and fake for one visible browser, selected-tab preflight, and failure semantics.
3. Change the relay and desktop launcher to use the controller and qualify the shared-tab handoff.
4. Make the watch view automatic, add Take control and Use computer, and remove the Release Computer button.
5. Qualify manual handoff, scheduled waiting, watching, interruption, and restored browser state on a real guest.
