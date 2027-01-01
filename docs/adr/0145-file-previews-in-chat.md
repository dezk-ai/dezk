# ADR 0145: File Previews in the Chat

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-09
- Decision owners: Product owner, model and agent, chat client, host and lifecycle, and security maintainers
- Builds on: ADR 0007 (not in this repository), ADR 0285 (not in this repository), [ADR 0129](0129-connector-results-as-workspace-files.md), [ADR 0141](0141-chat-message-attachments.md)
- Amended by: ADR 0178 (not in this repository), which brings previews in rooms into scope and keeps every file version a bot writes.
- Amended by: [ADR 0224](0224-interactive-bot-pages.md), which answers the open decision on scripts: an HTML file runs no script, and a checked page package runs in its own frame with no network.

## Status review — 2026-10-24

The product owner accepted this record because `file.show`, attachment previews, typed sandboxed rendering, shown-file versions, room folder previews, Markdown and Mermaid documents, and Word and Excel previews are built.
Cite this record by its file link.
The open decisions on text bounds, Office documents, and room previews are answered.

## Scope

This record lets a bot show a file to the member in the chat: from its workspace, including the files on its computer's desktop.
It also lets a member preview a file they attached to a message.
It covers how a shown file leaves the workspace, where it is kept, who can read it, how the page renders each type, and the audit.
It does not cover previews in rooms (ADR 0133), editing a file in the chat, or published apps (ADR 0138).
It does not change how a bot reads a file a member attached (ADR 0141).

## Context

Bots write reports, charts, spreadsheets and HTML pages in their workspace.
Today the member sees them only by opening the computer's desktop, or when the bot pastes text into its answer.
A member who attaches a file sees only its name and size on their message.
Comparable assistants show a generated chart, document or page inline in the conversation, with a download control.

Two exchanges already exist.
ADR 0285 streams a workspace file out of the guest to the host in checked chunks.
ADR 0141 keeps a member's attached files on the host, bound to their message.

A shown file is untrusted content that the bot, a web page it read, or a skill wrote.
Rendering it in the chat page must not let it run code with the member's sign-in, read the page, or reach the member's other data.

## Decision

### A bot shows a file with one tool

The host offers `file.show` with a workspace path and an optional title.
The guest streams the file to the host through the ADR 0285 copy frames: begin with size and SHA-256, chunks, finish.
The host checks every chunk and the whole digest, and refuses a file over 20 MiB or a path outside `/run/workspace/home`.
A turn may show at most eight files.
The tool result tells the model the file is shown, with its name, type and size; it never returns the file's content.
A bot shows only files from the workspace that runs its turn.
The files on the computer's desktop are part of the workspace home, so `file.show` covers them.

### A bot shows a file from the member's own computer

Dezk Enterprise covers this part; it is not in this repository.

### A shown file is conversation content

The host stores the shown file as content of the turn, encrypted under the owner's conversation key like the answer.
It is kept and deleted with the conversation under ADR 0007 and the company's retention.
A context reset keeps the earlier conversation's files with that conversation.
An attached file (ADR 0141) is previewed from its stored record by the same reader and the same rules.

### Only the conversation's reader can open it

The chat edge serves a file to the signed-in member who owns the conversation, with the same check as the history.
A file identifier alone is not authorization; a file of another member, company or conversation answers as not found.
Dezk Enterprise covers this part; it is not in this repository.
Share recipients of a bot see only files from their own conversations.

### The page renders by type, never as the platform's own page

The host decides the type from the file's bytes and name, not from the bot's claim.
Images (PNG, JPEG, GIF, WebP) render as images; SVG renders only as an image, so its scripts never run.
PDF renders in the browser's own viewer inside a sandboxed frame.
Text, Markdown, CSV, JSON and source code render as text through the page's existing sanitising renderer, with CSV as a table up to a bounded size.
HTML renders in a frame sandboxed without same-origin, under a content security policy that blocks scripts, forms and network loads by default.
An HTML file that shows nothing without its scripts shows a note in place of the frame.
A member can run an HTML file under [ADR 0224](0224-interactive-bot-pages.md#a-member-started-run-of-an-html-file--2026-11-04).
Every other type shows its name, size and type with a download control and no preview.
Every file response carries `X-Content-Type-Options: nosniff`, a restrictive content security policy with `sandbox`, and `Content-Disposition: attachment` unless the page asked for an inline image or PDF.
Opening a file's address directly never runs it as a page of the platform's origin.

### The member sees and downloads it

A shown file appears in the bot's turn as a card with its title, type, size and preview, and a download control.
An attached file's chip on the member's message opens the same preview.
A preview that fails to render falls back to name, size and download.

### Audit

`file.show` is a host tool call recorded with the turn, like every host tool call.
The stored file's digest and size are recorded with it; its content is not written to the audit record.
A download by the owner is a read of their own content and is not a separate audit event.
Dezk Enterprise covers this part; it is not in this repository.

### Claim discipline

The type check, the sandboxed rendering and the edge's owner check are application guards in the host and the chat client.
The browser's frame sandbox and content security policy are browser controls the page relies on; they are not a platform boundary.
A shown file is untrusted content; the platform does not claim it is safe, only that the chat page does not run it with the member's authority.

## Consequences

A member sees a bot's chart, report or page where they asked for it, without opening the computer.
An attached file is checked in the chat before the bot uses it.
Conversations grow by the files shown in them, up to the turn and file bounds, within the company's retention.
`file.show` needs a guest image whose copy dispatch includes the tool, so it waits for a pinned image revision.
HTML reports render without their scripts unless a later decision allows scripts in the sandbox.

## Rejected defaults

- Serving a shown file as a page of the platform's origin, which would let a bot-written page act with the member's sign-in.
- Rendering SVG inline in the page's DOM, which runs its scripts.
- Returning the file's content to the model from `file.show`, which would duplicate what the bot already has and fill its context.
- Keeping shown files in a plain host spool outside the conversation, which would escape retention and deletion.
- Previewing a file by opening the member's computer desktop.

## Open implementation decisions

- Whether HTML may run its own scripts in the sandboxed frame, and with which network allowance.
- The CSV, text and Markdown size bounds for an inline preview.
- Office documents (DOCX, XLSX, PPTX): a converted PDF or text preview, or download only.
- Whether a member may delete one shown file before the conversation is deleted.
- Previews in rooms, with the room's audience and the owner's review (ADR 0133).
- Whether ADR 0141 attachments move from the edge's spool into conversation content.

## First implementation slice (2026-10-09)

This slice implements attached-file previews and the chat card.
It does not implement `file.show` for workspace files, which waits for a guest image.
Dezk Enterprise covers this part; it is not in this repository.

Material choices made while building it:

- The model worker sends a shown file to the content service in 40 KiB calls, because the service reads requests of at most 64 KiB.
- The content service holds at most four uploads in memory, one per run, and encrypts each in one transaction at finish, so one file costs one key release.
- The store keeps the file as the turn's `shown` record and 384 KiB `shown-part` records, under the conversation key, and deletes them with the turn.
- The edge reads a shown file part by part through the content service and checks the whole digest before it answers.
- The owner reads a file only from a current conversation, with the same check as the history.
- The edge serves files only to a `POST` with the login's CSRF token, so a direct navigation never loads one.
- The page builds the preview from the bytes and the host's type in `X-File-Type`; the response itself is always `application/octet-stream`.
- An attached file is previewed from the edge's spool, owner-scoped by the login's subject; moving attachments into conversation content stays open.
- A PDF opens in the browser's own viewer in a new tab, or downloads, rather than in a sandboxed frame, because browsers refuse their PDF viewer inside a sandboxed frame.
- Text previews show the first 256 KiB and CSV tables the first 200 rows and 30 columns; larger files download.
- A file up to 2 MiB with a previewable type previews when the turn renders; larger ones preview on request.

## Second implementation slice (2026-10-10)

This slice implements `file.show` for workspace files, including the files on the computer's desktop.
Image file-show-v1 adds the tool to the guest's copy dispatch; nothing else in the guest changed.
The guest refuses a path that does not resolve inside `/run/workspace/home`, and sends only a source error.
That path check is a guest-side application guard; the host cannot verify which workspace file the guest read, and the bytes come only from the bot's own workspace.
The host checks every chunk and the whole digest and refuses a file over 20 MiB at its first frame.
The host offers `file.show` to guest-tools bots only; a room turn admits only connector tools, so rooms do not offer it.

## Required behavioral tests

### Download status contract — 2026-10-13

Download controls show a starting state before reading or saving a file.
One control cannot start the same download twice while its first request is starting.
Browser downloads show that the request was handed to the browser, not that a file was saved.
The native part: Dezk Enterprise covers this part; it is not in this repository.
This status contract does not add a file-read capability or change origin checks.

1. `file.show` streams a workspace file whose digest matches, and refuses a file over the bound, a path outside the workspace home, and a ninth file in a turn.
2. Dezk Enterprise covers this part; it is not in this repository.
3. The tool result carries the name, type and size and none of the content.
4. The owner opens the file; another member, another company, an unknown identifier, and a signed-out request answer not found.
5. Dezk Enterprise covers this part; it is not in this repository.
6. A file whose bytes are HTML but whose name says PNG is typed as HTML.
7. An SVG with a script, an HTML page with a script and a form, and a PDF with JavaScript run nothing in the page's origin.
8. A direct navigation to a file's address downloads it and never renders it as a platform page.
9. An attached file opens in the same preview, and a failed preview falls back to download.
10. Deleting the conversation deletes its shown files, and a reset keeps them with the earlier conversation.

## Amendment by ADR 0178 — 2026-10-17

ADR 0178 (not in this repository) brings previews in rooms into scope and keeps every file version a bot writes.
ADR 0178 has the status Proposed on this date.
This amendment applies when ADR 0178 is implemented.

What changes:

- Previews in rooms are in scope.
- A file preview in a room follows the room's audience and the owner's review of ADR 0133 (not in this repository).
- This replaces "It does not cover previews in rooms (ADR 0133)" in the Scope section.
- It answers the open implementation decision "Previews in rooms, with the room's audience and the owner's review (ADR 0133)".
- Every file version a bot writes is kept as conversation content, as a shown file is, whether the bot shows it or not.
- A kept version is keyed by its normalized workspace-relative path within the conversation.
- The timeline and the versions list of ADR 0178 read these kept versions.
- In a room, file previews and live file panes show the files of the room folder, written by `room.files.write` under the room folder rules of ADR 0133 and the answer's publication rule, not by a `file.show` call.

What stands:

- A kept version is encrypted under the owner's conversation key and is kept and deleted with the conversation.
- The 20 MiB bound per file applies to each kept version.
- A file identifier alone is not authorization, and a file outside the reader's conversation or room answers as not found.
- Dezk Enterprise covers this part; it is not in this repository.
- The typed, sandboxed rendering and its claim discipline are unchanged.
- The second implementation slice still states that a room turn does not offer `file.show`; this amendment does not add a file tool to a room turn.

Open:

- The bound on kept file versions per conversation is open in ADR 0178.
- Whether a version written and overwritten within one step is kept is open in ADR 0178.

The audience check and the owner's review are application guards in the content service and the chat edge.
This amendment does not decide how the host learns that a bot wrote a file that it did not show.

### First versions slice — 2026-10-18

The product owner decided on 2026-10-18 that the first implementation keeps the versions that a bot shows.
This narrows "whether the bot shows it or not" above for now; it does not reject it.
Keeping a version that the bot writes but does not show needs the host to learn of the write, which stays open.

- A `file.show` record kept from 2026-10-18 holds the file's workspace path and the time it was kept.
- The path is the argument the bot named, relative to the workspace home: `/run/workspace/home/` and `~/` are removed, and the path is normalized.
- The path is a label that groups versions; it is not an access check, because the guest resolves the file.
- A record kept before 2026-10-18 has no path and is not a version of any path.
- The versions of a path are the conversation's shown files with that path, oldest first; a read lists at most the newest 100.
- The bound on kept versions is still the bound on shown files: 8 for each turn, retained with the conversation.
- A file read now releases the key once: the first part's answer names a read handle that keeps the key for the file's later parts for 60 seconds.
- A read handle is bound to the owner, the conversation, the turn, and the file; the cookie is checked on every part; a handle that names another owner or file is not used, and the read releases a key of its own.
- The content service keeps at most 64 open reads in memory; this is an application guard, not a boundary.

### Room previews slice — 2026-10-18

The first implementation of previews in rooms follows the amendment above with the narrowest reading of "the room's audience and the owner's review".

- A room folder file opens in the same typed, sandboxed preview as a chat file: from a file chip under the post that saved it, and from its name in the room folder list.
- The bytes come from `/chat/files` with `room` and `name`, as the download of ADR 0133 does, and are served as an opaque download under a sandbox policy.
- A preview from a post's file chip also names `post`.
- The content service then reads the file only when the post is in that room, the reader is in that post's audience, and that post published a file of that name.
- Otherwise the file answers as not found, as a missing file does.
- A preview from the folder list follows the folder rule of ADR 0133: every current member can read every published folder file.
- A member who joined after a post can read the folder copy from the folder list, but not through that post.
- A file that a turn staged is never read, with or without a post, until its answer posts; a sourced answer posts only after its owner's review.
- A removed member and a member of another company find neither the room nor its files.
- The folder keeps one copy of each name.
- A chip under a post shows the current folder copy, and says "The folder copy changed after this post." when the copy is newer than the post.
- A chip whose name is no longer in the folder says so and asks nothing.
- This slice does not keep earlier room file versions, does not show room files in live file panes, and does not preview staged files in the owner's review card.
- The post check and the audience check are application guards in the content service; the frame sandbox is a browser control, not a platform boundary.

## Markdown document previews — 2026-10-20

The product owner reported that a Markdown file preview showed headings, rules and numbered lists as plain lines.
The preview used the chat answer renderer, which knows bullets, bold text, links and pipe tables only.
A Markdown file preview now uses a separate document renderer in `frontend/src/markdown-document.ts`.
It renders headings, thematic breaks, ordered and unordered lists with nesting, block quotes, code spans, fenced and indented code, emphasis, links and pipe tables.
It builds DOM nodes and never parses HTML, so raw HTML stays text.
A link is a link only for an `http`, `https` or `mailto` destination without credentials, and it opens without an opener.
An image is never loaded; its alternative text shows in its place.
Chat answers keep their own renderer.
This renderer is an application guard, not a security boundary.
This amendment does not change the preview types, the size limits, the file routes or the HTML frame rules.

## Mermaid diagrams in Markdown previews — 2026-10-20

The product owner asked on 2026-10-20 that a Mermaid diagram in a Markdown file shows as a diagram.
Before this change, a fenced block with the info string `mermaid` showed as a code block.
The document renderer in `frontend/src/markdown-document.ts` now draws such a block as a diagram.
Other code blocks do not change.
Chat answers keep their own renderer and show a `mermaid` block as code.

What the page does:

- The page uses the `mermaid` npm package, version 12.1.0, pinned and bundled with the page assets.
- The page does not load Mermaid from another origin.
- A separate build (`frontend/vite.workers.config.ts` with `--mode mermaid`) writes Mermaid as module chunks under `tenancy/static/tenancy/chat-assets/mermaid/`.
- The page loads these chunks only when a previewed document has a `mermaid` block.
- A document can have at most 20 diagrams, and each diagram source can have at most 50,000 characters.
- A block beyond these limits stays a code block.
- Mermaid runs with `securityLevel: 'strict'`, `htmlLabels: false`, and the `dagre` layout.
- The page never calls the click functions that Mermaid returns.
- A `%%{init}%%` directive or front matter in the source cannot change the security level, the labels, the theme, the styles, the fonts, or the layout.
- The page parses the SVG that Mermaid returns as an inert document.
- It removes scripts, links, frames, images, animation, event attributes, external references, and style imports.
- The page shows the result only as an image from a `data:` URL.
- The SVG is not part of the page's DOM, so it cannot run script, and the browser does not load a resource that it names.
- The page never inserts HTML from the diagram source.
- A diagram that does not parse shows its code and the note "This diagram could not be drawn.".
- Diagram colours come from the tokens of the active colour scheme, and the page draws again when the scheme changes.
- A diagram fits the pane width, and is never shown smaller than three quarters of its own size.
- A wider diagram scrolls inside its own box.
- A live refresh with the same diagram source keeps the same image and does not draw again.
- A changed diagram keeps its earlier image until the new image is ready.
- The About box's third-party notices list Mermaid and the parts that it bundles, with their licences.

This amendment keeps the rejected default "Rendering SVG inline in the page's DOM, which runs its scripts".
The page shows a Mermaid drawing as an image, as it shows an SVG file.
Mermaid itself puts a temporary drawing in the page while it measures text.
Mermaid's strict mode sanitises the labels of that drawing with DOMPurify, and Mermaid removes the drawing when it is done.

Claim discipline:

- The strict settings, the locked configuration keys, the second check of the SVG, and the size limits are application guards in the page.
- The image rule, which runs no script and loads no resource from an SVG image, is a browser control.
- Neither is a platform boundary.
- The diagram source is untrusted content.
- The platform does not claim that a diagram is correct or safe to act on.

This amendment does not change the preview types, the file size limits, the file routes, or the HTML frame rules.
It does not add diagrams to chat answers or to the HTML preview.
It does not make Mermaid diagrams interactive.

## Word and Excel previews — 2026-10-23

An internal change asked for read-only previews of Word (`.docx`) and Excel (`.xlsx`) files.
Before this change, these files showed only a download control.
The preview now shows in the Files viewer, in the live file pane, and in chat files.
The Download control does not change.

What the host does:

- The host gives a file the Word or Excel type only when its bytes start as a ZIP package and its name ends in `.docx` or `.xlsx`.
- Any other ZIP package, `.xlsm`, `.pptx`, `.doc` and `.xls` stay a download.

What the page does:

- The page uses `mammoth` 1.13.0 (BSD 2-Clause) for documents and SheetJS Community Edition `xlsx` 0.20.3 (Apache 2.0) for workbooks.
- Both are pinned and bundled with the page assets.
- SheetJS comes from its own distribution, because the `xlsx` package in the npm registry is old and has known advisories.
- A separate build (`frontend/vite.workers.config.ts` with `--mode office`) writes a module Web Worker under `tenancy/static/tenancy/chat-assets/office/`.
- The page starts the worker only when a Word or Excel preview opens, and ends it after it answers.
- The page does not load the libraries from another origin.
- The worker refuses a file over 20 MiB, a package with more than 10,000 parts, a part over 100 MiB unpacked, or parts over 200 MiB unpacked in total.
- The worker has 15 seconds to answer.
- A file over a bound or the time limit shows "Too large to preview. Download it to open.".
- A file that does not parse shows "This file cannot be previewed.".
- A document shows its text, headings, lists, tables, bold, italic, underline, strike, and embedded raster images.
- The worker reads no linked file, and keeps an image only as a `data:` URL of a PNG, JPEG, GIF, WebP or BMP part of the package.
- The page parses the converted document as an inert document and makes each element again from an allowlist.
- No style, class, identifier or event attribute stays.
- A link stays only for an `http`, `https` or `mailto` address, and opens only on a click, in a new tab without an opener or a referrer.
- A workbook shows one tab for each sheet, up to 50 sheets, and up to 10,000 rows and 200 columns for each sheet.
- The page shows 500 rows first, and more rows on request.
- A note says when a sheet or the workbook has more than the page shows.
- A cell shows the value that the file stored, with its number or date format.
- The page does not calculate formulas, run macros, or show formulas.
- Merged cells show as one cell.
- Cell text is written as text and is never parsed as markup.
- The About box's third-party notices list both libraries and the parts that they bundle, with their licences.

The page content security policy does not change.

Claim discipline:

- The package bounds, the time limit, the allowlist, and the link and image rules are application guards in the page.
- The worker, the inert parser, and the image rule are browser controls.
- The browser sandbox is the boundary, not the parser.
- None of them is a platform boundary.
- The file is untrusted content.
- The platform does not claim that a preview is a correct copy of the file.

This amendment does not add editing, old binary formats, macro workbooks, or presentations.
It does not change the file size limits, the file routes, or the HTML frame rules.

## Code in chat answers — 2026-10-23

The product owner reported on 2026-10-23 that a bot reply showed a fenced JSON block as literal fence lines.
The same reply showed inline code as literal backticks.
A link that the model wrote in inline code did not open the site.

The cause was the chat answer renderer in `frontend/src/markdown.js`.
It knew bullets, headings, bold text, links and pipe tables only.
It did not know code spans or fenced code blocks.
Its automatic link continued through a closing backtick.
Thus the text `` `https://httpbin.org` `` became a link to the host "httpbin.org`", which does not exist.
The cause was not the provenance of the text.
The renderer does not have a plain mode for tool results, browser results or unverified answers.
The server stores streamed text with its line breaks, and the client joins the pieces without a separator.

What the chat answer renderer does now:

- A fenced code block with backticks or tildes shows as a code block.
  Its lines keep their indentation.
  A block without a closing fence continues to the end of the answer, so a streamed block shows before its fence arrives.
- A code span shows as inline code.
- Text in a code span or a code block is text.
  It is never a link, bold text or HTML.
- An automatic link stops before a backtick.
- A link is a link only for an absolute `http` or `https` destination without credentials.
  The renderer never makes a relative link from model or tool text.
- A bare domain such as `httpbin.org` stays text.
  The renderer does not add a scheme to it.
- A Markdown link to another scheme, `mailto` included, shows only its label, as the 2026-10-21 amendment of ADR 0178 says.
- The alert popup uses the same renderer, so it shows code the same way.

This change does not change link treatment except to keep links in code inert.
It does not change the source link markers that the host verifies.
It does not change the answer verification of ADR 0030.
The renderer is an application guard, not a security boundary.
It builds DOM nodes and never parses HTML.

Required tests: the Playwright cases for the reported reply as completed and unverified with browser steps and split stream pieces, an open block while the answer streams, an answer with only a fenced block, and the link rules above.
Two more cases use the exact text of two later browser replies with inline code in bullets and in bold text, as a streamed and as a finished turn.

## Source-code previews — 2026-10-24

An internal change asked for readable source-code previews with syntax highlighting.
Before this change, a source file showed as unformatted plain text.
The preview now shows in the Files viewer, in the live file pane, and in chat files.
The Download, Open beside, Pop out and Larger view controls do not change.

What the host does:

- Nothing changes on the host.
- The host continues to type a source file as `text/plain`, and HTML, Markdown and JSON as before.
- The file routes, the file authorization and the 256 KiB preview text limit do not change.

What the page does:

- The page finds the language from the file name only.
  A name that the page does not know, or an ambiguous name such as `.m`, shows as plain text.
- The languages are Python, JavaScript, TypeScript, Java, C, C++, C#, Go, Rust, Ruby, PHP, Swift, Kotlin, SQL, shell, HTML, CSS, JSON, YAML, Markdown and XML.
- The page uses Prism 1.30.0 (MIT License), pinned and bundled with the page assets.
  It bundles only the grammars of these languages.
- A separate build (`frontend/vite.workers.config.ts` with `--mode code`) writes a module Web Worker under `tenancy/static/tenancy/chat-assets/code/`.
- The page shows the text at once without colours.
- One shared worker highlights one text at a time, however many previews are open.
  Previews of the same text share one job.
  The running job keeps its answer for later previews, also when its own previews have closed.
  A queued job whose previews have all closed is dropped.
- The worker has 10 seconds to load.
  If it does not load, the waiting previews show plain text with a note, and a later preview tries again.
  If the worker stops after it loaded, only its running text shows without colours, with a note.
  The next text starts a new worker.
- Each text has 3 seconds from when the loaded worker receives it.
  A text that takes longer shows without colours, with a note, and the page ends that worker.
- A late text or a stopped worker can come from a busy page or the browser, and not from the text.
  So the note has a Try again control, and the page also tries again when the file is opened again.
  Try again runs its own file again.
  When the highlighter of that file could not start, Try again also runs every other preview whose highlighter could not start, because that is about the worker and not about a text.
  It does not run other files whose text was late or whose highlighter stopped.
  The second late run, or the second stop, for the same text makes the page keep that result.
  The page counts each kind separately, and a new answer from the worker clears both counts.
- The worker answers with text pieces and fixed colour role numbers, never with HTML.
  The page uses the answer only when the pieces join to the exact input text.
- React writes each piece as text, inside a span with a class from a fixed list.
- A file with a line longer than 5,000 characters, or more than 100,000 pieces, or a late answer, shows without colours and with a note.
- The page draws up to 20,000 lines, and a note says when the file has more.
- Line numbers are CSS content, so a selection and the Copy control do not include them.
- Copy writes the text of the shown lines without changes.
  For a JSON file that shows formatted, Copy writes the file's own text.
  A JSON file that can show formatted also has a Source view, which shows it as written.
- A JSON file shows formatted only when it nests 32 levels or less, its formatted text cannot be longer than 2,097,152 characters, and it is not longer than 524,288 characters after formatting.
  The page checks this before it formats the file.
  Other JSON files show as written.
- Download continues to save the original bytes.
- Long lines scroll inside the code box.
  A Wrap lines control wraps them, and the page remembers this choice in browser storage on that device only.
- The code box takes keyboard focus, so the arrow keys scroll it.
- Each colour scheme sets its own code colours.
  Each colour has a contrast of at least 4.5:1 on its background, and at least 7:1 in High Contrast.
- HTML shows as a sandboxed page first, Markdown as a document first, and CSV as a table first.
  Each one also has a Source view.
- The view choice belongs to one file in one place: a chat card by its file, a pane by its conversation and path, and the Files viewer by its path.
  A page shows one computer, and switching company loads a new page.
  The page keeps the choices of recent files while it is open, across new versions, tabs and the Changes view.
- In a file pane, when the changed lines of a newer version are marked, a file on its default view moves to Source and stays there.
  The page keeps this automatic view apart from the member's choices.
  A view that the member chose does not change.
  The Files viewer keeps the member's view and marks lines only in a source view.
- A file that the host typed as HTML, but whose name gives another language such as XML or PHP, shows its source first.
- XML shows as text.
  The page does not parse it, resolve entities, read a DTD or a schema, or make a network request for it.

Claim discipline:

- The language detection, the worker answer check and the text-only rendering are application guards in the page.
- The worker is the browser's control.
- The highlighting is a reading aid.
  The platform does not claim that it is correct for each file.

This amendment does not add an editor, a formatter, a compiler, a language server or code execution.
It does not change the file size limits, the file routes, the file authorization, or the HTML frame rules.

Required tests: `frontend/tests/code-preview.spec.ts` shows each listed language and XML highlighted, keeps markup and scripts in a file as text, copies text without line numbers, keeps the downloaded bytes, bounds large, long-line and many-token files, measures the token contrast in all six colour schemes, and fits a phone width.

## More file types — 2026-10-28

An internal change compared the previews with Grok Bot 0.75.8.
Grok Bot previews image, video, audio, PDF, table, JSON, Markdown, HTML, Word and text files.
This amendment adds the types that Grok Bot previews and this platform did not.
The preview shows in the Files viewer, in the live file pane, and in chat files.
The Download control does not change.

What the host does:

- The host types AVIF images, MP4, QuickTime, WebM and Ogg video, and MP4, WebM, Ogg, WAV and FLAC audio from their bytes.
- A short signature also needs its name: BMP (`.bmp`), icons (`.ico`), MPEG audio frames (`.mp3`) and ADTS frames (`.aac`).
  An ID3 header types MP3 audio without a name.
- An OLE package named `.xls` is a legacy Excel workbook.
  Any other OLE package, such as `.doc` or `.ppt`, stays a download.
- A `.tsv` text is a TSV table, and a `.mdx` text is Markdown.
- Other UTF-8 text without NUL bytes stays plain text, as before.
  Thus the text names that Grok Bot previews, such as `.log`, `.toml`, `.env`, `.proto` and `Dockerfile`, already show in the code preview.

What the page does:

- AVIF, BMP and icon images show as images.
- Video and audio play in the browser's own controls.
  They do not start until the member starts them, and they load only their metadata first.
  A format that the browser cannot play keeps its Download control.
- A TSV table splits at tabs and has no quoting.
  It has a Table view and a Source view, as CSV does.
- A legacy workbook uses the Excel worker and sheet view of an internal issue, with the same size and time bounds.
  It has no ZIP package to check, so the worker checks the OLE signature instead.
- HEIC and HEIF images are not added, because most browsers cannot decode them.

The page content security policy does not change.
No library is added.

Claim discipline:

- The type rules and the rendering are application guards in the host and the page.
- The browser's media decoders and the worker are browser controls.
- The file is untrusted content.

This amendment does not change the file size limits, the file routes or the file authorization.
Media in this slice plays from the bytes that the page already reads, up to the 20 MiB preview bound.
Range reads for longer media and rendered presentations are later slices.

Required tests: `workspaces/test_shown_files.py` types each new signature and refuses a short signature with another name; `frontend/tests/code-preview.spec.ts` shows a TSV table and media controls without autoplay; `frontend/tests/office-preview.spec.ts` shows a legacy workbook and refuses a file that is not an OLE package.

## Presentations — 2026-10-28

The page cannot draw slides.
An internal change first proposed a render of each deck in the member's workspace, at show time or on first view.
The owner rejected that chain as too complex: a guest render operation, a digest check, a new conversation key purpose for stored renditions, and a fallback for a stopped workspace.

What the host does:

- The host types a ZIP package named `.pptx` or `.odp`, or an OLE package named `.ppt`, as a presentation.
- A presentation shows its name, type and size with a download control and no preview.
- When a bot shows a presentation, the `file.show` result asks the bot to convert it to PDF with `soffice --headless --convert-to pdf` and to show that PDF too.
  The guest image carries LibreOffice Impress since an internal issue.
- The PDF is an ordinary shown file.
  It previews in the PDF viewer, it is kept with the conversation, and it needs no running workspace later.

The page gives a presentation a "PowerPoint presentation" or "OpenDocument presentation" label.

Claim discipline:

- The request to show a PDF is guidance to the model, not a control.
  A bot can ignore it, and then the member has the download only.
- The conversion runs as a bot tool in the member's workspace, under the existing workspace and egress rules.

This amendment does not add a host or guest render service, a file route, a key purpose or an image change.
A presentation that a member attaches, or that a room or the Files viewer holds, has no preview.

Required tests: `workspaces/test_shown_files.py` types `.pptx`, `.odp` and `.ppt` as presentations and checks that the `file.show` result of a presentation asks for its PDF.

## Showing finished files — 2026-10-30

When a round offers `file.show`, the host instructions now say to show a finished file the member asked for before the answer.
A workspace path alone is not enough, because the member cannot open it from the chat.
The guidance is `FILE_SHOW_GUIDANCE` in `workspaces/shown_files.py`.
An answer that names a deliverable workspace file that was not shown gets one correction under the ADR 0068 amendment of the same date.
This amendment does not change the `file.show` tool, its bounds, its types or the content rules.
Room turns do not offer `file.show` and do not change.

## Slides kept with a shown deck — 2026-11-12

The owner decided on 2026-11-12 that the computer renders a deck to PDF once, when the agent shows it.
The platform keeps that PDF with the deck, so the chat pane and a share show slides without a running computer.
For a deck, `file.show` asks the computer's file service for the PDF of the exact bytes that it sends, over a local socket that takes only that read.
LibreOffice runs in the file service, with no IP sockets, a private /tmp, and macros off; the host never parses the deck.
The PDF follows the deck in the same copy, and the host checks its digest and keeps it only when its bytes are a PDF.
The kept PDF is a shown file of the same turn that names the deck as `of`, has no workspace path, and uses one of the turn's eight files.
The content service keeps it only when `of` names a deck of the same turn that has no slides yet.
The chat shows no card for it; the deck's pane shows it first.
Without slides, for example after a render timeout, the agent still gets the earlier note to show a PDF itself, and the pane renders in the computer as before.
A share of a deck also keeps those slides, as ADR 0280 says in its amendment of the same day.

## The answer with the last file — 2026-12-28

`file.show` takes an optional `answer`: the agent's final answer to the member, in Markdown.
Before this change, an agent needed one more model call after it showed a file, only to write its last sentence, and it often used that call to check finished work again.
When the last step only showed files, the member sees each of them, and one of the calls has an answer, the host ends the turn with that text.
When two calls have an answer, the last one counts.
The host does not call the model for this last round.
The round keeps its checks, its policy decision, its audit record and its answer record, and its usage is zero tokens.
The answer checks of ADR 0068 read the text as they read a text from the model, so a correction still starts a model round.

The model runs again in each of these cases:

- A file was refused, so the agent reads the reason.
- The step also called another tool, so the agent reads its result.
- No call has an answer.
- The member sent a steering note.

The host reads the answer from the recorded call, not from the computer.
`FILE_SHOW_GUIDANCE` and the tool's description tell the agent about the argument.
The guidance is not a control: an agent can omit the answer, and then the turn continues as before.
Assistant turns and delegated subtasks do not end this way.
This amendment does not change the bounds, the types or the content rules of `file.show`, and it needs no new computer image.

Required tests: `workspaces/test_model_broker_v2_tools.py` ends a turn with the answer of a shown file and makes no model call, and calls the model in each of the cases above.

## A finished file in the round that time makes final — 2026-12-30

The host closes the tools when a turn's remaining time leaves no room for another round.
A long round that writes a file can be the last round before that, and then the agent could only write text about a file that the member never received.
The first round that time makes final now lets the agent show finished files, and its notice asks for the answer in the `answer` argument.
Every other tool call in that round still runs nothing.
When the member sees each file and one call has an answer, the turn ends with that text and no more model calls.
In every other case the next round accepts text only.
A model family whose final round declares no tools keeps its rule, so this change does not apply to it.
The rounds that a round limit, repeated work or a content limit makes final do not change.

Required tests: `workspaces/test_model_broker_v2_tools.py` shows a file in the round that time makes final, and runs no other tool there.

## Results of Excel formulas — 2027-01-01

The preview shows the result that an Excel file stores with each formula, and it calculates nothing.
The library that agents use to write Excel files stores no results, so a new formula cell looked empty in the preview.
Agents worked around this with their own code that edits the XML of the file, which took time and could damage the file.

When an agent shows an `.xlsx` file, the computer now looks for formulas without a stored result.
If there are any, LibreOffice calculates a copy in the computer's file service, as it renders a deck.
Only the missing results go into the file; the formulas, the formats and all other parts of the file stay the same.
The workspace file and the shown file both get the results.
A file whose formulas all have results is not calculated.
The step has a limit of 20 seconds, and on any failure the file is shown as it is.
LibreOffice reports `#NAME?` for a function that it does not have, and the file keeps no result for that cell.

Only a computer image with the label `file-show-results-v1` does this, and only its agents get the sentence that says so.
No image has the label yet: the next image that holds these guest files adds it in `workspaces/image_features.py`.
The instructions also ask for all `file.show` calls in one step when there are several files.
This amendment does not calculate `.xls` or macro workbooks, and it does not replace a stored result that is out of date.

Required tests: `workspaces/test_workspace_files.py` stores the missing results and changes nothing else, `workspaces/test_hermes_shim.py` sends and keeps the changed file, and `workspaces/test_model_broker_v2_tools.py` gives the sentence only for such a computer.
