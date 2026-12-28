# Responsive chat island

React owns the history viewport, turn presentation, composer and inline approval cards.
The existing controller owns authenticated chat requests, retry identities, streaming, bot navigation and schedules.
The shared safe Markdown parser supplies answer text nodes without accepting model HTML.
The noVNC frame remains outside the React root.
This directory does not implement authentication, authorize effects, proxy conversation content or emulate a VM.

Use Node 22.12 or newer.

```sh
npm --prefix frontend ci
npm --prefix frontend run build
cd frontend
npx playwright install chromium
npm test
```

`npm test` builds first, so the browser tests never run a stale bundle.

Tests use synthetic data and intercepted HTTP responses.
They do not require connector credentials, a running model or a VM.
The browser checks cover bounded rendering, pagination, reconnect gaps, approval identity, duplicate submission, stale reads and viewport resizing.
Real phone keyboard behavior and live noVNC continuity still require device acceptance.

## Assets and rollback

The build writes a content-named bundle under `tenancy/static/tenancy/chat-assets/` and its matching Django include under `tenancy/templates/tenancy/chat_assets.html`.
The security island writes `security_assets.html` the same way.
None of this output is in git; commit only the source and lockfile.
CI builds it once and hands it to the Django suite; the Django test runner builds it when a checkout has none.
Each deploy builds it from the deployed commit: the release build of an install runs the build.
Old bundles stay in the deploy tree's output folder rather than in git, so open pages keep their bundle.

Copy the new versioned assets before selecting a shell that references them.
Keep earlier assets available to open browser clients and rollback shells.
An install upgrade builds the bundle and the shell of its release together, so they always match.
Local release and rollback tests do not replace real phone and live noVNC acceptance.

## Migration seam

`PlatformChatView.mount(container, {actions, loadOlder})` returns `update(conversation, turns, hasOlder)` and `clear()`.
`TurnActions` in `src/turn.tsx` declares the callback seam.
React does not replace the authenticated chat request path.
The callback conversation and run identify the selected operation; they do not authorize it.
Queue and cancel callbacks reject a superseded conversation before submitting and ignore its late history.

`mountComposer(container, {submit, create, error})` owns the form and keyboard events.
It returns `setAvailability`, `setDraft`, `focus` and `submit` for controller interactions.
`submit(text)` resolves true only after the controller admits that text for the still-current conversation.
A false result retains the draft.
Edits typed during a successful send are also retained.
The composer prevents duplicate concurrent submits; the controller retains the existing idempotent request identifier across uncertain retries.

React renders approval cards only beside a matching conversation and run.
The existing control-plane list, decide and forget endpoints retain their payloads and Django CSRF token.
Remembered checkbox state is keyed by nonce and revision and starts false on a replacement revision.
No UI state grants authority or permission to repeat an effect.
Approval selection survives virtual-row unmounts within the active conversation.
The old detached-row renderer, DOM approval adapter and `platform:chat-render` event are removed.

`PageHistory` belongs to one open conversation.
It merges by stable message identity and fills reconnect gaps using bounded older-page reads.
The controller ignores results belonging to a superseded instance.
The shell requires its matched bundle; it reports a load failure rather than starting a second legacy controller.
Isolated Python browser fixtures load that same committed bundle and use bounded history responses.

## Regions

`RegionBoundary` in `src/region-boundary.tsx` surrounds the chat, the rail, the panes, the side panel and the whole page.
A component that throws stops its own region: the region shows a plain message with Reload, and the other regions stay.
The console line names the region and the kind of error, never the error's message, because a message can hold a member's text.
Create a root that holds a region with `CONTENT_FREE_ROOT`; React otherwise logs the whole error.

## Bot and routine screens

`mountBots({choose, mutate})` renders the bot rail, search, templates and management controls through portals into the existing shell.
`BotActions` restricts mutations to the existing create, delete, update, share and unshare endpoints.
The controller retains authenticated requests, the selected bot and remembered conversation recovery.
Refreshes preserve editor drafts and keyed rows.
Only owned non-default bots show management controls; server ownership checks remain authoritative.
Uncertain writes display a local error and are not automatically repeated.
Sign-out clears bot rows and drafts and disables creation.

`mountRoutines(container, {add, cancel})` renders short labels and expandable instructions.
Cancellation includes the conversation that supplied the row and the exact schedule identifier.
The controller rejects a superseded conversation before dispatch.
Conversation switches clear the prior list immediately; late reads cannot repopulate it.
Read failures show temporary unavailability rather than an empty list.
These UI checks are application guards, not authorization boundaries.
