# ADR 0201: Published app panes

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-21
- Decision owners: Product owner

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Status review — 2026-10-24

The product owner accepted this record because the app pane, Open in pane, the sandboxed frame with no `allow-same-origin`, the stopped and replaced states, `frame-ancestors 'self'` on edge responses, and the `frame-refused` edge page are built.
The frame rules are application guards that the browser enforces.
The text agrees with the code.
An internal change changes the 15-second app list refresh and the visibility listener of the pane (`useApps` in `frontend/src/app-pane.tsx`).
The four open implementation decisions stay open.

## Scope

This record lets a member open a published app (ADR 0138) in a pane beside the chat (ADR 0178).
It adds the `app` pane kind, its page address form, its states, and its controls.
It changes which pages may frame an app response at the app edge.
It sets how the edge answers a framed request for an app that refuses framing.

This record does not add an owner-only preview route or a private app link.
It does not publish an app, and it does not change who may publish an app.
It does not give a bot a new app permission or a new tool.
It does not add audit or approval enforcement for actions inside an app.
It does not change the app edge limits, the wake rules, or the WebSocket rules of ADR 0138.

## Context

An internal issue asks for a way to open an app that a bot started in a pane beside the conversation.
ADR 0138 publishes an app at `PUBLIC_ORIGIN/<tenant>/<app id>/` on the platform origin.
Anyone with the link can reach a published app.
The edge forces `Content-Security-Policy: sandbox ...` without `allow-same-origin` on every app response, so app script runs in an opaque origin.
Before this record, the edge removed the app's own Content-Security-Policy and set no `frame-ancestors`.
Thus any web site could frame a member's app, and an app's own `frame-ancestors` refusal was silently lost.
The only way to open an app from the console was a new tab.

The product owner decided two points on 2026-10-21.
The first version shows published apps only, from cloud workspaces only.
Only the platform's own pages may frame an app page.

## Decision

### Pane kind

The pane kind is `app`, and its page address form is `app:<app record id>`.
The record id is the `InboundApp` primary key, a UUID.
The page address and a saved layout never hold the app link or its app id, because the app id is the secret part of the link.
The pane reads the link from the member's own app list, `/account/apps/api/`, which answers only the signed-in member's own apps.
A record id that is not one of the member's apps shows "This app is not available" and no frame.
Thus a pane id is not authorization and gives nothing.

### Opening a pane

The Computers panel and the published app card in the conversation have an Open in pane action for each live app.
The old Open link is now Open in new tab.
Open in pane uses Open beside (ADR 0178) and closes the Computers drawer, so that the pane is visible.
On a phone the pane covers the chat and has a back control, as other panes do.
A pane can pop out to its own window.
A saved layout can hold an app pane.

### The frame

The pane shows the app in an `iframe` with `sandbox="allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads allow-modals"`.
This is the same sandbox that the edge forces, and it does not include `allow-same-origin`.
The frame has `referrerpolicy="no-referrer"` and an empty `allow` list.
The pane bar has Reload, which loads the frame again, and Open in new tab.
Reload, close, and pop-out change only the frame; they do not stop the app or change the conversation.
The pane bar says that anyone with the link can reach the app.

### States

The pane reads the member's app list when it opens, every 15 seconds while the page is visible, and when the page becomes visible.
These reads go to the control plane, not to the app edge, so they use no app rate budget, reserve no app audit record, and wake no workspace.
A live app shows the frame.
A stopped app shows its name and its stop reason, with no frame.
When the owner replaces a link, the pane moves to the new record of the same app request.
While the frame has not loaded, the pane says that it waits for the app.
The frame load event ends the wait, and the pane sends no probe.
A starting, sleeping, or busy workspace that the edge cannot answer in time shows the edge's own 503 page in the frame, and Reload tries again.
A failed list read says that the apps could not be loaded and offers Try again.

### Framing at the edge

Every edge response, including the edge's own error pages, carries `frame-ancestors 'self'` in its forced Content-Security-Policy.
Thus only a page on the platform origin with a real origin may frame an app page.
A sandboxed app page has an opaque origin, so it cannot frame another app page.
The edge treats an app as refusing framing when its response has any `X-Frame-Options` header, or an enforced Content-Security-Policy with a `frame-ancestors` directive other than `*`.
For an app that refuses framing, the edge forces `frame-ancestors 'none'` and removes the app's `X-Frame-Options`.
When such a response answers a request with `Sec-Fetch-Dest: iframe` or `frame`, the edge does not send the app's response.
It sends its own page, "This app does not allow display in a pane. Open it in a new tab."
The edge gives the reason `frame-refused` of that request to the audit sink.
The edge does not bypass an app's framing refusal.

### Claim discipline

The frame sandbox, the forced Content-Security-Policy, and the framing rules are application guards that the browser enforces.
They are not an operating-system boundary.
The edge still removes platform cookies from app requests, and the browser still runs app script in an opaque origin.

## Consequences

A member can use an app beside the chat without a second tab.
Other web sites can no longer frame a member's app.
An app that frames its own pages no longer works, in a pane or in a tab, because its pages have an opaque origin.
An app that refuses framing works in a new tab and shows the edge's page in a pane.
`Sec-Fetch-Dest` comes from the browser; a client that does not send it gets the app's response with `frame-ancestors 'none'`, which the browser enforces.
The pane adds one control plane read every 15 seconds while an app pane is visible.

## Rejected defaults

An owner-only preview route was rejected for the first version.
It needs an owner-bound token at the app edge, with expiry and revocation.
Removing an app's `X-Frame-Options` so that every app shows in a pane was rejected, because it silently bypasses the app's choice.
Putting the app link in the page address was rejected, because the address goes into history, saved layouts, and shared links.
Probing the app from the console to find its state was rejected, because each probe uses the app's rate budget, reserves an audit record, and can wake the workspace.

## Members-only apps — 2026-11-03

The ADR 0138 members-only amendment of 2026-11-03 (accepted that day) opens a `company` app or page only in this pane, for members of the owner's company.
The pane then reads a company list as well as the member's own apps, and loads the app under a visit path that the edge issues.
The pane id stays a record id and stays without authority.

## Open implementation decisions

- An owner-only preview route for apps that are not published.
- A Chooser entry in an empty pane that lists live apps.
- A separate apps host for apps that need cookies or absolute paths (ADR 0138).

## Required behavioral tests

1. Open a live app in a pane and observe the sandboxed frame load the app's link.
2. Observe that the page address holds the record id and not the app id.
3. Observe that script in the frame cannot read the console document.
4. Replace the app's link and observe the pane follow the new link.
5. Stop the app and observe the pane show the stop reason and no frame.
6. Open a pane for a record id that is not one of the member's apps and observe no frame.
7. Observe `frame-ancestors 'self'` on an app response and on the edge's 503 page.
8. Send a framed request to an app that sends `X-Frame-Options` and observe the edge's page, with no app content, and the reason `frame-refused` that the edge gives to the audit sink.
9. Send the same request as a top-level document and observe the app's response with `frame-ancestors 'none'`.
10. Save a layout with an app pane, and observe that a layout with an app link is refused.
