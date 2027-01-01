# ADR 0224: Interactive Bot Pages

- Status: Accepted by the owner on 2026-11-11
- Date: 2026-10-29
- Decision owners: Product owner, model and agent, chat client, control plane, host and lifecycle, and security maintainers
- Builds on: [ADR 0145](0145-file-previews-in-chat.md), ADR 0019 (not in this repository), ADR 0138 (not in this repository), ADR 0163 (not in this repository)
- Amends: ADR 0019 (not in this repository) (untrusted content without executable HTML) and [ADR 0145](0145-file-previews-in-chat.md) (HTML frame rules and its open decision on scripts)
- Issue: An internal issue

## Amendment — 2026-11-06

`dashboard` now holds the procedure of `dezk-page`, and the owner removed the name `dezk-page`.
A page that is not current must say that it is a snapshot, and it must show the date of its data.
`page.py` refuses a snapshot with no `asOf` date.
A page from a live source offers updates; this is guidance to the model, not an enforced control.

## Scope

This record lets a bot show an interactive page in the chat.
A page is a dashboard, a tracker, a report or an explainer with controls such as filters, switches, sorting and tabs.
The record covers the page file, the host check and compile step, the page runtime, the frame that runs the page, the company control, and the claim.

This record does not cover these items:

- A public link for a page, a page library, or sharing a page with other members.
- Page buttons that run a routine or a connector tool.
- Network access from a page, and data sources that a page refreshes by itself.
- Pages in rooms (ADR 0133 (not in this repository)): a room shows the source of a page and does not run it.
- Packages that a page adds by itself: a page uses only the pinned runtime.

## Context

ADR 0145 renders an HTML file in a frame that blocks scripts, forms and network loads.
It left open "whether HTML may run its own scripts in the sandboxed frame, and with which network allowance".
ADR 0019 says that the web home renders guest-derived content "without executable HTML".
A member who asks for a dashboard thus gets a static page, or a published app (ADR 0138) with a public link and a running computer.

Comparable assistants show interactive pages.
A study of Grok Bot 0.78.1 on 2026-10-29 found this design:

- The bot writes one React file against a typed component kit.
- The server type-checks and compiles the file when the bot writes it, and returns diagnostics with line and column to the bot.
- The client runs the compiled page in a frame with `allow-scripts` and no same-origin, and with `connect-src 'none'`.
- The page data is a separate JSON document.

React is the page language because models write it well and one pinned kit gives pages one look.
A separate data document lets a refresh replace the data without a change to the code.

A script in a frame can navigate the frame to an outside address with its data in the address.
No content security policy directive stops this; browsers do not support `navigate-to`.
The request comes from the member's browser, so it does not pass through the host-enforced egress policy of the workspace.
Grok Bot's frame has the same gap.

## Decision

### A page is one package file

A bot shows a page with `file.show`, as it shows any file (ADR 0145).
The file name ends in `.page.json`.
The file is a JSON object with these fields and no other field:

- `page`: the number `1`.
- `source`: the page module, as TypeScript with JSX (TSX) text, at most 256 KiB.
- `data`: a JSON object, at most 4 MiB as UTF-8 JSON.
- `title`: optional, the page title, at most 200 printable characters.

The module has a default export that is a React component.
It imports only `react` and `page-kit`.
It reads its data with `usePageData()` from `page-kit`.
The bot writes the package from its own files, for example with a short Python command that reads `page.tsx` and `data.json`.

A file with this name and a shape that is not valid is refused with a message that names the error.
Nothing is shown.

### The host checks and compiles the page when the bot shows it

`file.show` receives the file from the guest, as before.
When the file is a page package, the model worker checks and compiles the module before it keeps the file.

- The compiler is the TypeScript 7 native compiler (`tsc`), the version that the frontend pins.
  It is one static binary.
  The release bundle and a test deployment carry the binary and its digest.
- The worker writes the module, a fixed `tsconfig.json`, the React type declarations and the `page-kit` declarations into a new private temporary folder.
- The worker runs `tsc` in a child process with an empty environment, a 10 second wall clock limit, a 10 second CPU limit, a 512 MiB data size limit, a 4 MiB file size limit, and no core file.
  The worker reads at most 1 MiB of its output.
  An address space limit is not used, because the Go runtime of `tsc` reserves a large address range when it starts.
- Landlock confines the child process: it can read and run the compiler folder, read the declarations, and read and write only the temporary folder.
  With Landlock ABI 4 or later, it also cannot bind or connect a TCP socket.
  A host without Landlock refuses the show, and nothing runs.
  The worker removes the folder after the run.
- The compile options are fixed: `strict`, `jsx: react-jsx`, `module: esnext`, `target: es2022`, `noEmitOnError`.
  The page cannot change them.
- When the check fails, nothing is shown.
  The tool result gives at most 20 diagnostics as `page.tsx(line,column): TSnnnn message`.
  A diagnostic keeps the indented lines that follow it in the compiler output, because they name the missing property or the expected type.
  The tool result also gives the page-kit declarations, so the bot can read each component and its props.
  The result names no host path.
  The bot fixes the module and shows the file again.
- When the check passes, the kept file is the package with two more fields: `module`, the compiled JavaScript, and `runtime`, the version of the page runtime.
- A package from the bot that already has a `module` or a `runtime` field is refused.

The check is a quality step for the bot, not a security control.
The page module is untrusted code whether it passed the check or not.

Compiling on the host gives the bot its own errors in the same turn.
A compile in the member's browser shows errors to the member first.
A compile in the guest needs Node packages in the guest image, and `npm install` cannot pass the egress policy.
ADR 0145 used browser workers for Office previews because those parsers only display a file.
Here, the diagnostics must reach the model, so the step runs where the model worker runs.
The model worker is in the data plane; the control plane does not see the page.

### A page is conversation content

The kept page is a shown file under ADR 0145.
It is encrypted under the owner's conversation key, kept and deleted with the conversation, and served only to the owner.
The module, the data, the compiled code and the runtime version are all in the one kept file.
There is no separate cache.
A page opens when the computer is stopped.
The tool call record keeps the digest and the size of the kept file.

### The pinned page runtime

The platform builds a page runtime from the frontend's pinned packages.
It holds React and React DOM at the frontend's version, and `page-kit`.
`page-kit` gives `usePageData()`, layout parts, a stat tile, a table that sorts and filters, select, toggle and search controls, bar and line charts, and a freshness note.
It uses the colour tokens of the member's active colour scheme.
The runtime is public platform code under the platform's static files.
A change to the `page-kit` interface gets a new runtime version.
The host keeps the declarations of each runtime version that it compiles against.

### The page runs in an opaque-origin frame

The chat page shows a page in a frame of a fixed platform document, as the desktop frame of ADR 0019 does.

- The frame document holds only public platform code and no conversation content.
  Django serves it with the header `Content-Security-Policy: sandbox allow-scripts; default-src 'none'; script-src 'self' <origin> blob:; style-src 'self' <origin> 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; frame-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'`.
- The frame element has `sandbox="allow-scripts"`, `referrerpolicy="no-referrer"` and an empty `allow` list.
  It has no same-origin, forms, popups, modals, downloads or top navigation.
- The chat page reads the kept file from the chat edge as before.
  It sends the compiled module and the data to the frame in one message, after the frame says that it is ready.
  It checks that the message source is the frame and that the origin is `null`.
- The frame makes the module a `blob:` URL in its own origin and imports it.
  It imports `react` and `page-kit` from the platform's static runtime through an import map.
- The frame gets no cookie, token, conversation identifier, member name or other content.
- The frame can send the chat page only these messages: ready, its content height, and a failure with a short message.

### The frame contains a navigation away from the page

No browser control stops a frame from navigating itself.
A test on 2026-10-29 found that Chromium does not fire the Navigation API `navigate` event for these navigations, so the frame cannot cancel them.

Before the page module runs, the frame bootstrap does these things:

- It listens for `beforeunload`, which fires when a navigation of the frame starts, also to a destination that answers HTTP 204.
  It then tells the chat page, and the chat page removes the frame.
- It removes the WebRTC constructors (`RTCPeerConnection`, `webkitRTCPeerConnection`, `RTCDataChannel`), because ICE requests do not pass `connect-src`.

As a second guard, the chat page counts the `load` events of the frame.
The first load is the platform document.
At any later load, the chat page removes the frame.
In both cases, the chat page shows: "This page tried to open another address, so it was closed."
The chat page then shows the source of the page.

The residual is this:

- Each navigation that the page starts before the chat page removes the frame sends a request.
  A page that starts navigations in one burst sends each of them; the test above sent three of three.
  The containment stops a page that sends over time, not a burst.
- A browser can resolve a host name that the page names, for example in a link, before any request; the name can carry data.

These requests and lookups come from the member's browser and can carry page data to any address.
This record states that residual and does not bound its size.
To make it smaller, a page gets only the data that it shows: the skill writes the shown fields into `data`, not a full connector result.

### Company control

A new company Security control, "Bots can show interactive pages" (`interactive_pages`), decides whether pages run.

- It is on by default under the built-in Standard profile.
- Under another profile, a stored row from before this control reads it off, as ADR 0163 does for web search.
- Dezk Enterprise covers this part; it is not in this repository.

A page runs only when all of these are true:

- `interactive_pages` is on.
- `unmediated_routes` is on, because a page's navigation is an unmediated route.
- The company network default rule is not "No egress".
- Dezk Enterprise covers this part; it is not in this repository.

The control plane computes this one value from the selected member's company and puts it in the shell data.
The chat page reads it when it renders a page.
When the value is false, the page card shows the page title, the note "Interactive pages are off for your company.", and the Source and Download controls.
The value is display data for the chat page and grants nothing.

### Rooms

A page in a room shows its source and download only.
A room page would run one member's bot code in the browsers of other members, and this record does not decide that audience.
Dezk Enterprise covers this part; it is not in this repository.

### Claim discipline

- The `tsc` check, the bounds, the package shape check and the company control are application guards.
- Landlock is an operating-system boundary for the compiler process only; no external review has tested it.
- The frame sandbox, the content security policy and the opaque origin are browser controls.
- The `beforeunload` report and the WebRTC removal are application guards in the frame, and the load count is an application guard in the chat page.
  They do not stop the requests of the residual.
- None of them is a platform boundary.
- A page is untrusted content.
  A prompt-injected page can show misleading content, and it can send requests from the member's browser with its data, as the residual above states.
  It cannot act with the member's sign-in or read the chat page.
- The member's browser is outside host-enforced egress.
  The security claim does not cover a page's navigation.

### Amendments to accepted records

ADR 0019 says "Render bot text and guest-derived content as untrusted content without executable HTML."
This record adds one exception: a page under this record runs its compiled module in the opaque-origin page frame, and never in the document of the web home.
Bot text and every other guest-derived content stay without executable HTML.

ADR 0145 renders HTML "under a content security policy that blocks scripts, forms and network loads by default".
That rule does not change for HTML files.
This record answers the open decision of ADR 0145: an HTML file still runs no script; a page package under this record runs its module in the page frame with no network.

## Consequences

- A member gets an interactive dashboard beside the chat without a public link or a running computer.
- The bot sees its own type and syntax errors in the same turn.
- Each release carries the `tsc` binary of the frontend's pinned TypeScript version.
- A refresh by a routine replaces `data` and shows the file again, so the module does not change.
- A company that restricts egress or unmediated routes gets static pages.

## Rejected defaults

- Running bot scripts in an HTML file preview: an HTML file has no checked module, no pinned runtime and no data separation.
- A frame from `srcdoc`: it inherits the chat page's policy and its origin rules, and a fixed platform document is simpler to check.
- Compiling in the member's browser: the bot would not see its errors.
- Compiling in the guest: the guest image would need Node packages that the egress policy cannot install.
- A page that fetches its own data: it would need network access from the member's browser.
- Passing the full connector result to a page: it makes the navigation residual larger.
- Running pages in rooms.

## Open implementation decisions

- The exact `page-kit` components of runtime version 1 and their props.
- Whether the chat page shows a page full width beside the chat, as a pane under ADR 0178.
- How a later record adds page buttons for routines and connector tools behind an approval card.

## Required behavioral tests

1. `file.show` with a valid page package keeps a page whose kept file has `module` and `runtime`, and the tool result says that it is shown.
2. `file.show` with a module that has a type error shows nothing, and the result has the line, the column and the code of the error and no host path.
3. A package with an unknown field, a `module` field, a source over 256 KiB, data over 4 MiB, or data that is not an object is refused.
4. A module that does not stop within the time limit, or a compiler that is missing, refuses the show with a general message.
   A module that references a host file outside the compiler folders does not read it.
5. The frame document answers with the sandbox and the policy above, and a direct open of its address runs no conversation content.
6. In a browser test, a shown page renders its data, a filter control changes the rows, and the page reads no cookie and makes no network request.
7. In a browser test, a page that navigates its frame, also to an address that answers with HTTP 204 and in a loop, is removed, and the member sees the note and the source.
   A page finds no `RTCPeerConnection`.
8. With `interactive_pages` off, `unmediated_routes` off, or the "No egress" rule, the page card shows the note, Source and Download, and runs no page code.
9. A page in a room shows its source and runs nothing.
10. Deleting the conversation deletes its pages, and a page opens while the computer is stopped.

## Published pages — 2026-11-01

### Context

The owner asked that a member can publish an interactive page at a public link.
The Scope section above excludes a public link.
This amendment replaces that exclusion for a page that a member publishes.

### Decision

A member publishes a page that a bot showed in their chat.
The member starts publication on the shown page card, and confirms a dialog that says that anyone with the link can open the page.
A bot does not publish a page.

The control plane checks and compiles the page source again with the pinned compiler.
It does not keep a module that the browser sent.
It keeps the source, the compiled module, a frozen copy of the data and the runtime version.
A later change to the page in the chat does not change the published copy.
To publish a changed page, the member publishes it again.

The page is served at `/p/<page_id>/`.
The page id is 128 random bits, as for an app id.
No computer runs for a visitor.
The public document starts the same page frame as the chat, `/pages/frame/`, and sends it the kept module and data.
The frame keeps the rules of this record: sandbox `allow-scripts` only, an opaque origin, `connect-src 'none'`, and navigation containment.
The public document has its own policy: `script-src 'self'`, `connect-src 'none'`, `frame-src 'self'`, and `frame-ancestors 'none'`.
It sends no referrer and asks search engines not to index it.

The link lives until the member stops or replaces it.
In the open edition it also stops 7 days after it became public ([docs/editions.md](../editions.md), decision 2f).
A replacement stops the old link at once and gives the same page a new id.
Each request checks the owner's membership, the `interactive_pages` control, and the new `page_publishing` company control.
When any of them fails, the link answers "Page not available" with no detail.
`page_publishing` is on under the built-in Standard profile and off under the other built-in profiles.
A member holds at most 20 published pages at a time.
Publication, replacement and stop each give their outcome to the audit sink.

### Security

The sandbox, the frame policy and the navigation containment are browser controls.
The checks in the control plane are application guards.
None of them is a platform boundary.
A published page is public: anyone with the link can read its data.
The member's confirmation names that reach.
The residual of this record stays: each navigation that a page starts before the frame is removed sends a request.

### What this does not cover

A company-only link behind sign-in. The ADR 0138 members-only amendment of 2026-11-03 (accepted 2026-11-03) proposes it, opened only in a Dezk pane.
A bot request to publish a page.
A page that refreshes its published data.
An expiry for a link, other than the 7-day life of a public link in the open edition.

## Agent request to publish a page — 2026-11-02

The owner decided on 2026-11-02 that an agent may ask the member to publish a page it showed.
This replaces the line "A bot request to publish a page" under What this does not cover above.

- The host tool `page.publish` takes the workspace path of a `.page.json` that the agent showed with `file.show`.
- It records and publishes nothing; its result is `awaiting_user` with that path and guidance for the agent.
- The chat shows that page, from the turn that showed it, under the requesting reply with its Publish confirmation open and the line "Your agent asks to publish this page."
- Only the member's Publish in that confirmation publishes it, through the same endpoint, checks and frozen copy as the Publish control under the page.
- When the page is not shown in the conversation, the chat says so, and nothing can be published from the request.
- `page.publish` is offered with the app tools; the broker guidance and the dezk-page skill send a page request there, not to `app.publish`.

In a test on 2026-11-02, Claude Haiku 5.5 kept writing a server for a page and calling `app.publish`, although the tool descriptions and the skill said not to.
The request is model guidance and a member confirmation, not a boundary: the member's Publish is the only effect.
This amendment does not let an agent publish a page without the member, and it does not change who may publish or the company's `page_publishing` setting.

## Scatter, heatmap and 3D charts — 2026-11-03

The product owner chose on 2026-11-03 to show interactive 2D and 3D charts in the chat through page-kit, not through Plotly in the frame.
`page-kit` adds four components: ScatterChart, Heatmap, Scatter3D and Surface3D.
They draw SVG in the page frame with no new package, and they read only the page's own data.
A member hovers over a value, hides a series in the legend, and turns a 3D chart with a drag or the arrow keys; Home resets the view.
A heatmap and a surface keep a missing value apart from zero, with its own colour and label.
A chart draws at most 5000 points a series and a grid of at most 120 by 120, and says when it shows less.

This section changes the rule "A change to the `page-kit` interface gets a new runtime version".
An added name or prop keeps runtime version 1, because every version-1 page still compiles against the declarations and runs.
A changed or removed name or prop still gets a new runtime version.
The reason: `kept()` refuses a package whose runtime differs from the current one, so a new version for an addition would hide every kept page in the chats.

The new platform seed `interactive-charts` turns a CSV into chart data with a standard-library helper and shows a page with these charts.
The Data Scientist template lists it.
The data-analysis skills still deliver Plotly HTML and a PNG as files.
The frame policy, the compile step and the company control do not change.
This section does not add Plotly or another chart package to the frame, live data, or chart export from a page.

## A member-started run of an HTML file — 2026-11-04

The product owner accepted this section on 2026-11-04.
It changes the rule of this record that an HTML file runs no script.

A file preview still runs no script.
An HTML file with scripts now offers "Run this page", and the member starts each run.
The action is off in a room, and it is off where the company control turns pages off.
The note beside the action says that a page can send its data to another address.

The run uses a second fixed document, `/files/run-frame/`.
Its bootstrap starts the same guards as the page frame before the file runs.
It parses the file in its own document, because `document.open` erases event listeners.
The chat page sends the whole file in one message, not the first part that the preview reads.

The frame keeps the sandbox `allow-scripts` only, an opaque origin, `connect-src 'none'`, `frame-src 'none'`, and navigation containment.
Its script policy also allows inline scripts and dynamic code, because an HTML file has inline scripts and Plotly can need dynamic code.
That addition gives a file no network, cookie, or storage.
A local browser test drew a Plotly 3.7 `scatter3d` chart in this frame.

The residual of this record stays and has no size bound: each navigation that a page starts before the frame is removed sends a request, and a burst sends each of them.
An HTML file has no compile step and no skill rule on which data it holds, so its data can be larger than the data of a page.
The frame rules are browser controls, the guards in the frame and the chat page are application guards, and none is a platform boundary.

A page still runs when it is shown, and this section does not change that.
This section does not run a file in a room or in a public link.

## An HTML file runs at once — 2026-11-13

The product owner decided this on 2026-11-13, in chat.
It replaces the member-started run of the section.

1. The chat removes the "Run this page" action.
2. An HTML file with scripts runs at once in the run frame (`/files/run-frame/`).
3. It runs in the member's own chat, in a room, and on a share link of ADR 0280.
4. The room exception of the section is removed for HTML files.
5. The company control that turns pages off still stops each run, in each place.
   On a share link, the server says whether the owner's company lets pages run.
6. A file preview without scripts stays for an HTML file without scripts, and where the company turns pages off.
7. The page packages of this record keep their own rules; a page package in a room still shows its source.

The frame rules do not change: the sandbox `allow-scripts` only, an opaque origin, `connect-src 'none'`, `frame-src 'none'`, and navigation containment.

The residual of this record now applies with no member action.
Each navigation that a running file starts before the frame is removed sends a request, and the address can hold the file's data.
In a room, the file runs for each member who opens it.
On a share link, it runs for each visitor.
The note under a running file says that a page can send its data to another address.

The frame rules are browser controls, and the company control and the run check are application guards.
None is a platform boundary.
This section does not add network access, storage, or a cookie to the run frame.

## A page asks to open a link — 2026-11-15

The product owner decided this on 2026-11-15, in chat.
Before this section, a page could not open a source that it showed, so a page that listed sources needed a separate app for its links.

1. `page-kit` adds `Link`, with `href` and its text.
   It is an added name, so the runtime version stays 1, as the section says.
2. `Link` sends the chat page one more message, `page-open`, with the address.
   The frame itself still navigates nowhere.
3. The chat page accepts only an `https` address of at most 2048 characters, with no user name or password.
   It ignores other addresses.
4. The chat page shows the whole address under the frame, with Open and Cancel.
   Open is a link of the chat page with `target="_blank"` and `rel="noopener noreferrer"`.
   Only the member's press opens the address.
5. The first ask stays until the member answers it.
   A later ask from the page is ignored, so the page cannot change the address under the button.

This changes the rule of "The page runs in an opaque-origin frame" that the frame can send only ready, its height and a failure.
The frame can now also send `page-open`.
Any script in the page can send it, not only `Link`; the chat page treats each one as an ask.

The address can hold page data, as the navigation residual of this record says.
The member sees the whole address before it leaves.
The member's press is an application guard, not a platform boundary.
This section does not change the frame sandbox, the content security policy or the navigation containment.

## Amendment — 2026-12-28: the page frame loads no module script from the platform

A module script of an opaque-origin frame loads with CORS.
It thus needs an `Access-Control-Allow-Origin` header on a public asset, and a security scan reports that header.
The frame now loads one classic script and one stylesheet, which load without CORS.
No public asset of the platform sends a CORS header.

This changes one rule of "The page runs in an opaque-origin frame".
The frame has no import map.
Its script holds React and `page-kit`, and it gives them to the page from `blob:` URLs of the frame's own origin.
The import names `react`, `react/jsx-runtime` and `page-kit` stay the same, so a compiled page does not change.
The content security policy is the one that this record states; the hash of the import map is gone from it.

The desktop frame changes in the same way.
The frontend build puts its script and noVNC into one classic script.
This amendment does not change the answers of published apps, which have their own rules.

## Amendment — 2027-01-01: direct policy-checked dashboard links and copy

This amendment updates the 2026-11-15 section "A page asks to open a link".
A dashboard author can mark text with `<Link href={url}>Label</Link>` (optional `copy={false}`) or mark a table column with `href: 'url'` or `href: row => row.url`.
The frame keeps `sandbox="allow-scripts"` and never opens addresses directly.

1. When the member clicks or presses Enter on a link, `Link` sends `page-open` to the parent page (in chat or on a published page).
   A separate copy control sends `page-copy`.
2. The parent page checks active user activation (`navigator.userActivation.isActive`) and confirms focus is inside the frame (`document.activeElement === frame`), validates the destination (`https:` only, at most 2048 characters, no control characters, no embedded credentials, and no IP-literal or localhost host), and checks the company link policy derived from the existing hostname policy and enabled offered connector origins.
3. `allow-all` permits any valid `https:` host not listed in `company_locks`, `company_restrictions`, platform denials, or mandatory mediation, and carries trusted hosts (`company_defaults`, active `team_grants`, and enabled offered connector origins) in `allow`.
   `defaults-plus-team` permits `company_defaults`, active `team_grants`, and enabled offered connector origins minus denies.
   `team-only` permits active `team_grants` and enabled offered connector origins minus denies.
   `none`, lockdown, `unmediated_routes=False`, or `interactive_pages=False` sets `mode='blocked'` with `copy_allowed=False`.
   Anonymous published pages (`/p/<id>/`) use `confirm` or `blocked` mode and never include internal company allow or deny host lists.
   A missing or malformed link policy fails closed (`blocked`, `copy_allowed=False`).
4. Direct one-click `window.open(href, '_blank', 'noopener,noreferrer')` applies only when the URL appears verbatim in the page's static `data` snapshot and its host is on the explicit `allow` list.
   The parent does not infer popup blocking from the return value, because `noopener` always returns `null`.
   Other permitted URLs (including non-allowlisted hosts under `allow-all`, dynamically constructed URLs, and anonymous published-page links) or browsers without user activation show an explicit confirmation banner with the full address, Open in new tab, Copy link (where allowed), and Dismiss.
5. When blocked, the parent explains why and offers Copy link only when policy allows copying (yes for confirm and allowlist misses where `copy_allowed=True`; no for invalid addresses, explicit denies, and `blocked` mode).
   When a browser lacks user activation or clipboard access for `page-copy`, the parent shows a Copy link fallback banner.
   An existing banner stays in place until dismissed, including across successful and failed `page-copy` messages.

The frame sandbox is a browser control.
The parent activation check, URL validation, and company link policy check are application guards, not operating-system boundaries.
This amendment does not add a new Company Security setting, does not change the network policy compiler, and does not cover links inside non-page HTML files.
