# ADR 0030: Host-Relayed Browser Tool

- Status: Accepted on 2026-10-23 by the product owner (status review)
- Date: 2026-09-09
- Decision owners: Product, runtime, and security maintainers

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Status review — 2026-10-23

The product owner accepted this record because the host-relayed browser tool is built and active.
The 2026-09-16 line "Deferred expansion; this record is not an active staged-launch dependency" is out of date.
The tool set is larger than the first five functions, through the dated amendments.
ADR 0024 (not in this repository) lets a model family raise the eight-round default to 32 rounds.
[ADR 0110](0110-per-bot-browsers-and-watching.md) governs the browser instance.
The image revision in `workspaces/desktop_provider.py` carries `browser-console-v2` and `browser-console-v3`.
`browser-console-v3` adds no tool, so the `browser-console-v2` tool gate below stays correct.

## Operator path out of the console — 2026-11-30

This amendment records four text edits to this decision; it changes no rule of the tool path.
The console no longer holds the operator path: the peer-authenticated `handle` call, its operator uid and the caller uid of its command records.
Only a synthetic browser fixture used that path, and that fixture now holds it.
The context line on the operator console is now in the past tense.
The reuse line in the decision says the console core, not the operator console.
The line on the console socket now says that the console serves no inbound socket and checks the guardian and audit peer uids.
Test 12 now says that the console core serves the tool path with the same review and policy stores.
This amendment does not change the review, policy, audit, guardian or relay controls of the tool path.

## Upload through a file input — 2026-11-13

An agent could not attach a file to a web page.
A click on a file input opens Chromium's own file chooser, and an agent cannot use that chooser.
Pinned Hermes 0.21.5 has no upload tool either.
This amendment adds one host tool, `browser_upload`, and one relay action, `upload`.

### Feature and tool

The relay feature label is `browser-upload-v1`.
It requires `browser-hermes-names-v1`.
The host refuses a selection with `browser-upload-v1` and without `browser-hermes-names-v1`.
With the label, the host declares `browser_upload` with two required string arguments and no other argument.
`ref` is the ref of a file field from the latest `browser_snapshot`.
`path` is the path of one file in the member's home, absolute under `/run/workspace/home` or relative to it.
The host also accepts the form `~/` for the home.
`browser_upload` is in `BROWSER_TOOL_NAMES`.
It is not a page content tool, because its result holds no page content.

### Snapshot

The outline gives an `<input type=file>` the input kind `file`.
Its role stays `textbox`.
Its name is its label, or `File` when it has no label.
The host accepts the input kind `file` from every relay as one more closed value.
Only a relay with `browser-upload-v1` reports it, so an earlier image does not change.
The snapshot note names `browser_upload` when the outline has a file field.

### Host checks

The host does these checks before review, policy and the relay:

1. The ref is in the latest outline, and that node has the input kind `file`.
2. The path is a string of 1 to 1024 bytes with no control character.
3. The host joins a relative path to `/run/workspace/home` and normalises it with `posixpath.normpath`.
4. The normalised path is below `/run/workspace/home/` and has no `..` part.

A `browser_type` or `browser_click` call with the ref of a file field is refused before the relay.
Its text tells the model to use `browser_upload`.
A click would open Chromium's own file chooser in the member's visible window.

The relay command is `{"action": "upload", "ref", "role", "name", "path"}` with the normalised path.
Review, the policy decision and the audit see the ref, the field's role and name, and the path.
The file goes to the website when the page sends it, so an upload is an effect like typed text.
The egress policy of the computer still applies to that request.
No record holds the file content.

### Relay

The relay resolves the real path with `os.path.realpath`.
It refuses the call unless the real path is a regular, readable file below the real home, of at most 64 MiB.
It opens the file with `O_NOFOLLOW` and reads it once for its size and sha256.
It finds the element with the outline function and the role and name of the ref, as a click by ref does.
A changed element gives `{"stale": true}`.
The outline function returns the element by reference only when it is an enabled `<input type=file>`.
The relay then calls `DOM.setFileInputFiles` with the real path and that element.
The page gets the `input` and `change` events that a person's choice makes.
The relay does not intercept the file chooser, because the visible browser is the member's own window.

The relay reply is `{"name", "bytes", "sha256"}`, `{"stale": true}`, or `{"refused": code}`.
The codes are `not-a-file-field`, `no-such-file`, `too-large` and `outside-home`.
The host refuses any other shape as an unknown outcome.
The host gives the model `{"outcome": "attached", "ref", "file": {"name", "bytes", "sha256"}, "next"}`.
The `next` text tells the model to click the page's own upload or submit button.
Each refusal code has a closed host text.
A page dialog that blocks or follows the upload gives a closed host text without the dialog's message.

### Classification and limits

The host checks are an application guard, and the review is the existing computer-use review.
The relay checks are a guest application guard.
Neither is a security boundary.
A process in the computer can change the file after the relay reads it and before the page sends it.
The sha256 is the file at the time of the call, not proof of what the website got.
This amendment does not cover drag-and-drop upload areas without a file input, or more than one file in one call.
It does not cover a file outside the member's home, a folder upload, or a file chooser that a page opens with `showOpenFilePicker`.
The issue proposed to intercept the file chooser; this amendment does not, so a person's click still opens it.
It adds no fixture site page, and it is not microVM qualification.

## Click hit test and download notice — 2026-11-13

A click by reference now clicks the centre of one line box of the element.
The relay checks with `elementFromPoint` that the point hits the element or a part of it.
Before this, the relay clicked the centre of the element's whole box, and a link on two lines got a click between its lines.
An element that no point of it hits is not clicked, and the host refuses the call as "could not be brought into view".
The pointer moves to the point before the press.
These are guest application guards, not a boundary.

The relay turns on Chromium's download events with `Browser.setDownloadBehavior` and the behaviour `default`.
The managed policy of the 2026-10-23 amendment still chooses the folder, and Chromium keeps its insecure download protection.
A click by reference or a key that starts a download does not wait for it (2026-11-13).
Its result shows the download as the settle wait after the input saw it, so a download that is still running is `in_progress`.
Before an internal change the relay waited up to 3 seconds, and in a test every click whose download had not finished then ended as an unknown outcome.
A download whose every byte arrived but that Chromium did not finish is held by Chromium's download check, which waits for Keep or Discard.
The relay cancels such a download with `Browser.cancelDownload` and reports the state `held`; the file is not saved (owner's choice, 2026-11-13).
The host adds a closed note that tells the model the file was flagged and not saved.
In a test, a held download stopped the page from answering, and the click ended as an unknown outcome.
Its result then has a closed `download` field: the file name, the bytes and the state (`completed`, `in_progress` or `canceled`).
The host refuses a name that is empty, longer than 255 bytes, or that holds a control character or a path separator.
The host adds the folder `/run/workspace/home/Downloads` to the result.
The file name comes from the website, so it is page content of unknown access (ADR 0028).
This amendment adds no download tool and no upload tool, and the host keeps no copy of a file.

## Guest home, downloads and date fields — 2026-10-23

An internal change left uploads, downloads and their provenance for a separate decision.
This amendment decides where the browser saves files and what the bot gets.
It does not add a tool.
It also lets `browser.type` by reference fill date, time, colour and range fields.
These changes ship in one guest image with the image label `browser-console-v3`.

### Home and environment

The relay starts Chromium with `HOME` set to `/run/workspace/home`, the member's home.
The applications of the desktop session use the same home.
Before this amendment, the browser got `HOME=/run/workspace`, so its file chooser opened at `/`.
Chromium's environment is a closed list of names, never the relay's own environment.
The names are `PATH`, `HOME` and `LANG`.
The visible browser also gets `XDG_RUNTIME_DIR=/run/user/1000` and the session's `DISPLAY`, `WAYLAND_DISPLAY` and `DBUS_SESSION_BUS_ADDRESS`.
The start script of the standalone browser image starts the relay with `env -i` and the same names.
That script makes the member's home and runtime directory and changes their owner without following a link.
The desktop image does not contain that script; its session already starts the relay with the member's home.

### HOME upgrade and startup preservation — 2026-10-25, findings 3 and 5

The guest startup helper preserves the supported old HOME certificate stores when Chromium changes HOME.
The Chromium profile remains at `/run/workspace/profile`.
The helper moves only `.pki/nssdb` and `.local/share/pki/nssdb` from the old HOME to the same paths in the member home.
It does not move arbitrary old HOME files or inspect certificate records.
An old-only layout can migrate after a durable fixed move record is written.
A new-only layout keeps its active stores.
Any old-plus-new layout without that unfinished record is ambiguous, including a conflict across the two NSS paths.
Startup refuses that layout without selecting a different active certificate identity.
It requires deliberate stopped-guest repair instead of an automatic database merge or trust rollback.
The helper can resume its own interrupted moves only when each recorded directory identity still matches.
The startup contract (not in this repository) defines the closed calls, states, and failure outcomes.

The standalone launcher preserves a colliding home file or symbolic link under a unique sibling archive.
It creates a real home without following the old link or overwriting an archive.
The desktop keeps its existing real-home overlay requirement.
Both guest image paths install the helper and run it before the relay or desktop session starts.
An unsafe layout or storage failure prevents launch.
These are guest application consistency guards.
They do not isolate bots or programs of the same member.
This amendment does not deploy an image or migrate live guest data.

### Downloads and Save as PDF

A managed browser policy in the guest image sets these values.

| Policy | Value |
| --- | --- |
| `DownloadDirectory` | `/run/workspace/home/Downloads` |
| `PromptForDownloadLocation` | `false` |
| `PrintingEnabled` | `true` |

The policy is machine-level and mandatory, so the profile cannot change it.
The relay makes the `Downloads` folder before it starts Chromium, when the home exists.
A download then saves to that folder without a native save dialog.
The bot cannot operate a native dialog, so before this amendment such a save stopped and waited.
Chromium keeps its insecure download protection, and the image adds no policy that changes it.
Chromium holds a download from a plain-http page or URL until the member decides, so that file does not save by itself.
Save as PDF in print preview still opens Chromium's native Save dialog, and a bot cannot answer it.
This record makes no claim about where Chromium's PDF printer saves a file.
The qualifier does not observe Save as PDF.

A file that the browser saves is workspace content in the member's home.
Its provenance is unknown-access (ADR 0028), as for other guest-produced content.
The relay and the host do not make a source record for the file when it is saved.
A later tool that reads the file treats it as workspace content of unknown access.

This amendment adds no bot download tool, no upload tool and no host copy of a saved file.
The bot gets no new tool argument, and it cannot choose where a file is saved.

Security effect.
A click on a download link now saves the file without a question, for the member and for a bot.
This is normal browser behaviour, and a website can put files in the member's home through it.
A download is an unmediated effect of a click or a key press.
Review and audit record the forwarded click or key, not the file that the website sent.
Bots that share the computer are not isolated from one another.
Each of them, and each program of the member's user, can read and change the saved files.
The policy file is guest configuration, not a boundary.

### Proposed download storage resource contract — 2026-10-25

The download storage contract (not in this repository) defines the proposed resource seam for finding 1.
It specifies a trusted budget without selecting a numeric quota.
It distinguishes filesystem allocation from guest CDP checks and preserves existing files.
The contract is not an implemented limit, a qualified image, or a deployment instruction.
The current download policy and browser audit scope above remain unchanged.

### Date, time, colour and range fields

A page ignores `Input.insertText` for these input types: `date`, `time`, `datetime-local`, `month`, `week`, `color` and `range`.
Before this amendment, `browser.type` by reference left such a field empty.
The relay command does not change: `type-ref` with `ref`, `role`, `name` and `text`.
The fixed outline function reports the input type when it focuses the field.
For one of these types, the relay checks the text against the type's format.

| Type | Format |
| --- | --- |
| `date` | `YYYY-MM-DD` |
| `time` | `HH:MM`, `HH:MM:SS` or `HH:MM:SS.sss`, 24 hours |
| `datetime-local` | `YYYY-MM-DDTHH:MM`, with optional seconds |
| `month` | `YYYY-MM` |
| `week` | `YYYY-Www`, weeks 01 to 53 |
| `color` | `#rrggbb` |
| `range` | a decimal number |

An empty text clears the field.
When the text has the format, the fixed outline function sets the value with the native value setter.
It then sends `input` and `change` events, as a person's edit does.
The value and the type are CDP arguments, never script source.
The relay replies with one of these closed shapes.

| Reply | Meaning |
| --- | --- |
| `{}` | text inserted into another field, as before |
| `{"stale": true}` | the reference no longer names that field |
| `{"value": V, "kind": K}` | field of type `K` now holds `V`, at most 100 characters |
| `{"invalid": K}` | the relay rejected the input format after the command could focus the field |

The host refuses any other reply and records the call as `unknown`.
With the `browser-console-v3` label, the result of `browser.type` includes `value`, so the bot can see whether the field took the text.
Without the label, the result stays `{"outcome": "typed", "ref": ...}`.
An `invalid` reply becomes the input rejection result defined below.
The description of `browser.type` names the formats only with the label.
The value is page content, and the result gets an ADR 0028 source record, as before.
A plain `browser.type` without a reference does not change.

### Forwarded input rejection — 2026-10-25, finding 2

This amendment corrects the host result for an input format rejection.
It replaces the earlier claim that nothing went to the page.
The relay focuses the field before it checks the format.
Focus can cause page events even when the relay does not set the value.
The host must not report this forwarded command as a refusal before execution.

The guest reply remains `{"invalid": K}` for a supported input type `K`.
The host result has exactly these fields.
`R` is the resolved field reference.
`F` is the host format string for `K` from the table above.

```json
{"outcome": "input-rejected", "ref": "R", "kind": "K", "format": "F", "note": "The browser command was forwarded and may have focused the field. The relay rejected the input format."}
```

This result describes the relay report, not a verified page value.
It does not use `ran: false` or claim that no page event ran.
The command audit outcome stays `created` for a valid reply after forwarding.
The result does not approve a semantic page effect.
The host result checks are application guards.
The console command remains the broker boundary.

| State and event | Model result | Forward and command audit |
| --- | --- | --- |
| Host arguments, reference, policy, review or authority fail before forwarding | Existing refusal with `ran: false` | No relay command; existing denial or absent audit remains unchanged |
| A bound `type-ref` command returns valid `{"invalid": K}` | Closed `input-rejected` result above | One forwarded command; `created` |
| A forwarded command returns a malformed reply, or its result is lost | Existing `unknown` result | Existing `unknown` audit outcome |
| A valid field value reply returns | Existing `typed` result, with value only under v3 | Existing `created` audit outcome |
| An exact retained command is replayed | Same host result from the retained reply | No new relay command or command audit outcome |
| Owner, generation or command binding conflicts | Existing denial | No new authorized forward |

Scripted relay tests must exercise the public browser service and its retained command replay.
They must check the exact input rejection shape and the `created` audit outcome.
They must also check that an invalid host argument still fails before the relay.
Existing malformed reply tests must keep the `unknown` result.
This amendment does not change the guest image, wire reply, permissions, review, egress, or owner binding.
It does not decide download capacity controls or close the other findings in an internal issue.

### Form value correctness — 2026-10-25, findings 6 and 8

The closed correction contract (not in this repository) precedes the producer and host changes.
It corrects the earlier format-only path above for read-only fields and calendar or numeric validation.
It adds only the closed `{"rejected": "read-only", "kind": K}` guest reply and the corresponding truthful `input-rejected` host result.
The relay checks a live read-only value input before focus and again before setting.
It sets no value and sends no input/change event after that rejection.
The host still reports that the command was forwarded and may have focused the field.
Created command audit, exact replay, owner binding and unknown malformed replies remain unchanged.

Years must be positive and calendar dates and ISO weeks must exist.
Range accepts finite HTML decimal or exponent syntax without a leading plus sign.
This replaces the earlier range-only decimal restriction.
Empty values keep native setter behavior and actual-value reporting, not a promise that every native kind becomes empty.
Native range min/max/step sanitization remains unchanged.
This amendment changes neither snapshot metadata nor semantic browser approval.
The independent host/guest kind tables gain a literal parity test.
The corrected producer requires rebuilt guest images with this relay source.
A host-only update does not fix an older guest, and no image build or deployment is claimed here.
It does not close the HOME, download or host-prevalidation work in an internal issue.

### Classification

The feature check and the reply shape check are application guards in the host.
The format check runs in the relay, which is untrusted guest code, so it is not a guard.
The console's relay command remains the broker boundary.
Guest networking stays under host-enforced egress; that is the operating-system boundary.
A typed value is an unmediated effect, like other typed text.
This record makes no claim of semantic approval for a download, a saved file or a typed value.

### Lanes and image

The relay and the host console belong to the model and agent lane.
The standalone start script belongs to the host and lifecycle lane.
This section is the contract between them.
One derivation from the browser console v2 image replaces the relay and the managed policy.
The image adds `browser-console-v3` to its revision.
An image without the label keeps the v2 behaviour of `browser.type`.

This amendment does not cover:

- a bot download tool, an upload tool or a file chooser for uploads;
- a host copy, scan, size limit or source record for a saved file;
- a print preview that the bot operates;
- the folder where Save as PDF saves a file;
- custom date pickers that are not native input fields;
- isolation between bots that share one workspace browser;
- the image build, its qualification and its pin, which follow separately.

Behavioral tests must show the following.
Chromium starts with the member's home and only the listed environment names.
The standalone start script starts the relay with `env -i` and the member's home.
The installed managed policy sets the download folder and no download prompt.
The qualifier reads the managed policy files as guest root.
It requires the three policies in the table above and `EncryptedClientHelloEnabled: false` from ADR 0089.
It refuses a policy file that is not a regular file, that root does not own, that group or others can write, or that has a POSIX ACL.
It applies the same rule to the managed folder and to each parent folder, and it refuses a symbolic link there.
It does not follow a symbolic link in place of the managed folder.
These checks read file metadata only; they do not prove that no other process can change the files.
The qualifier does not start a second Chromium to read the policy page.
An HTTPS download saves to `~/Downloads` without a dialog, and Chromium holds a plain-http download.
The qualifier trusts its fixture CA only through a managed policy file that it writes into the throwaway guest and then removes.
A date or time field set by reference holds the value, and the page sees `input` and `change` events.
A text outside the format that the host refuses before it forwards the command sends nothing to the page, and the refusal names the format.
A text that the relay rejects after the command was forwarded returns the closed `input-rejected` result of "Forwarded input rejection": it names the format and says that the command was forwarded and may have focused the field.
The test does not claim that the value is unchanged or that no page event ran.
A malformed reply records `unknown`.
Without the label, the result of `browser.type` does not show the value.

## Outline, navigation, dialogs and frames — 2026-10-23

Internal changes add these tools under the same `browser-console-v2` image label.
They ship in the same guest image as phases 1 and 2.
An image without the label declares none of them.

| Name | Arguments | Result |
| --- | --- | --- |
| `browser.snapshot` | optional `part`, 1 to 64 | a page outline: nodes with `ref`, `role`, `name` and state, paged |
| `browser.click` | `ref`, or `x` and `y` | `clicked`, and the landing address when policy admits it |
| `browser.type` | `text`, optional `ref` | with `ref`, the field's text is replaced |
| `browser.select` | `ref` and `value`, 256 bytes | the chosen option |
| `browser.back` | none | the landing address when policy admits it |
| `browser.reload` | none | the landing address when policy admits it |
| `browser.tabs` | none | up to 16 tabs by index |
| `browser.tab` | `index`, 1 to 16 | the selected tab's address |
| `browser.dialog` | `action` accept or dismiss, optional `text` | `answered` or `no-dialog` |

### Outline and references

This settles the open decision on the accessibility tree.
The outline is not Chromium's full accessibility tree.
A fixed relay function walks the page and its same-origin frames in document order.
It lists visible links, buttons, fields, lists, check boxes, tabs, menu items and headings.
It lists at most 400 nodes, with names and values of at most 100 characters.
It never lists the value of a password field.
Every argument of the function is a CDP argument, never script source.
The relay pages the outline in parts of at most 8 KiB, and each result stays at or under 16 KiB.
A reference is `e` and the node's position in the outline, such as `e12`.
References are untrusted guest values.
The host keeps the references of the latest outline only, with each node's role and name.
The host refuses a reference that the latest outline did not list, before review, policy or relay.
A navigation, back, reload or tab change discards the outline.
For click, type and select, the host sends the reference with its expected role and name.
The relay acts only when the node at that position still has that role and name.
Otherwise it reports the reference as stale, and the host refuses the call with a detail that says to take a snapshot again.
The staleness report is a guest claim; the host records the call as it records any relay reply.

### Navigation and tabs

`browser.back` and `browser.reload` report the landing address.
The host checks that address with the same route check as `browser.navigate`.
An address that policy does not admit is withheld, and later actions are refused as for a press.
`browser.back` can show a page from the browser cache, so the guest can display a page of a site that policy no longer admits.
The host then withholds its address and its content from the model, but it cannot hide the page in the member's browser.
`browser.tabs` lists at most 16 tabs of the shared browser.
A tab whose address policy does not admit shows only its index, not its title or address.
`browser.tab` checks the listed tab's address against policy before the relay.
The relay brings the tab to the front only when the tab still shows the listed address.
The host checks the reported address again after the call.
Tab tools need the shared visible browser of ADR 0110.
This amendment does not open or close tabs.

### Dialogs and frames

The relay enables page events on the session of each action.
When a page opens a JavaScript dialog, the relay stops waiting for the action's reply and reports the dialog type and message.
The message is at most 1 KiB, and a prompt's default text is at most 512 bytes.
The relay keeps that page session attached until the dialog closes.
While the dialog is open, every other action returns `dialog-open` with the dialog, from the browser process, without a page call.
That result says the action was not sent to the page.
`browser.dialog` accepts or dismisses the dialog; text is accepted only to accept a prompt.
The relay answers the dialog with `Page.handleJavaScriptDialog` on the session that saw it.
A dialog that opened when no relay session watched the page is not detected.
That page then reads as unresponsive, as before this amendment, and no action waits on it past its deadline.
The read text includes same-origin frames, each under a label, up to three levels deep.
A cross-origin frame is not read; the text marks it, and the outline counts it.
A frame is same-origin only when its declared source origin and its loaded document origin both equal the parent's origin; any other frame, including a blocked or error frame, fails closed to cross-origin.

### Classification

The feature check, the reference check, the tab check, the landing checks and the argument bounds are application guards.
The console's relay command remains the broker boundary.
Guest networking stays under host-enforced egress; that is the operating-system boundary.
A click, typed text, a selected option, a key press, a history move, a reload, a tab change and a dialog answer are unmediated effects.
Review and audit record the command the host forwarded, not what the website did.
This record makes no claim of semantic approval for any of them.
Results of these tools can carry page content, so each gets an ADR 0028 source record, as for read.
`browser.snapshot` is not a page read for the answer-link check; only `browser.read` is.
The tool descriptions tell the model to prefer `browser.snapshot` and refs over coordinates.

This amendment does not cover:

- screenshots, vision model input or the full accessibility tree;
- cross-origin frames, shadow roots, canvas content or custom drop-down widgets;
- opening or closing tabs, downloads, uploads, or file choosers;
- a dialog that opened before the relay watched its page;
- isolation between bots that share one workspace browser;
- semantic approval of any website effect;
- the image build, its qualification and its pin, which follow separately.

Behavioral tests must show the following.
An image without the label refuses every tool in this amendment before any record.
An outline passes its arguments as CDP values, numbers its references and stays within its bounds.
A reference that the latest outline did not list is refused before the relay.
A stale reference reported by the relay is refused, and later calls need a new outline.
Click, type and select by reference forward the expected role and name, with one review, one policy decision and one audit event each.
Back, reload and tab selection check the landing address, and a tab outside policy is not selectable.
A dialog opened by an action is reported, blocks other actions without a page call, and only `browser.dialog` answers it.
Read includes same-origin frame text and marks cross-origin frames.

## Keys, long pages and relay features — 2026-10-23

Internal changes add `browser.press`, paged `browser.read` and `browser.scroll`.
The guest relay changes need a new guest image.
The workspace image label names the relay features that the image supports.
The host offers the new tools only when the label carries `browser-console-v2`.
The chat host reads the label from the workspace store, which is trusted host state.
The launcher gives the closed feature list to the browser tool service and to the worker entry.
An image without the label keeps the five original tools, and those tools behave as before.
The service refuses a call to a tool that its features do not offer, before review, policy or relay.
An entry that names an unknown feature fails closed.

`browser.press` takes one key from a closed list.
The list is Enter, Tab, Shift+Tab, Escape, Backspace, Delete, ArrowUp, ArrowDown, ArrowLeft, ArrowRight, Home, End, PageUp, PageDown and Space.
The relay sends the key as `Input.dispatchKeyEvent` events: `rawKeyDown`, a `char` event for Enter and Space, and `keyUp`.
Any other key is refused before review, policy or relay.
A press uses the same declaration, review, single policy decision, audit reservation, per-turn call limit and deadlines as click and type.
A press is an unmediated effect, like click and type.
Review and audit record the key that the host forwarded, not what the website did.
This record makes no claim of semantic approval for a press.

The relay reports the page address after a press.
The host checks that address against the current hostname policy, with the same route check as `browser.navigate`.
When policy admits the address, the result names it.
When policy does not admit it, the result withholds it and tells the model to navigate to an allowed page.
The host then clears its last admitted route, so later actions are refused until an admitted navigation.
In the shared tab, every later call checks the selected page against policy before the relay, as before.
A guest-reported address can only narrow what the host offers; it never becomes an admitted route.
`browser.click` does not report an address; this amendment does not change click.

`browser.read` takes an optional `part`, from 1 to 64.
The relay reads at most 256 KiB of page text and splits it into parts of at most 8 KiB.
A part ends at a paragraph break, else a line break, else a space, in the second half of the part.
The result names the part, the number of parts and the total characters, with a note "Part N of M".
Links come with part 1 only.
A read without `part` reads part 1, so it stays compatible.
A part outside 1 to 64 is refused before the relay.
A part after the last part returns a refusal that names the number of parts.
The relay splits the current page at each call, so parts of a changing page can overlap or skip text.

`browser.scroll` takes `up`, `down`, `top` or `bottom`.
`up` and `down` move one viewport; `top` and `bottom` move to the ends.
A fixed relay function performs the scroll; the direction is a CDP argument, never script source.
The result gives the scroll position from 0 to 1 and at most 2 KiB of the text now in view.
Every tool result stays at or under 16 KiB.

Results of `browser.press` and `browser.scroll` can carry page content.
They get an ADR 0028 unknown-access source record before they enter the transcript, like read and find.
The tool descriptions tell the model to press Enter to submit and to read long pages in parts.

The feature check, the key list, the part bounds and the landing check are application guards.
The console's relay command remains the broker boundary.
Guest networking stays under host-enforced egress; that is the operating-system boundary.
The relay is untrusted guest code, and its reported address, text and position are untrusted values.

This amendment does not cover:

- an outline with element references, back, reload, tabs, dialogs or frames;
- screenshots or vision model input;
- semantic approval of any key press or its website effect;
- isolation between bots that share one workspace browser;
- an image build, its qualification or its pin, which follow separately.

Behavioral tests must show the following.
An image without the label declares five tools and refuses the new tools before any record.
A key outside the list is refused before review, policy and relay.
A press makes one review, one policy decision, one audit event and one relay command.
A press that lands outside policy withholds the address and refuses the next page action before the relay.
Read parts outside their bounds are refused, and a part after the last names the part count.
Each scroll direction reaches the relay as an argument, and a malformed relay reply records `unknown`.
The new tools share the 32-call turn limit.

## Owner workspace browser baseline — 2026-10-08

A bot admitted to a member's workspace may use that workspace's browser when the deployment offers host browser tools.
Browser use is no longer a separate company or group entitlement.
The `bot:dispatch` operation in the run's current grant replaces `browser:automate` as the required operation for tool declaration and each mediated browser call.
Existing company browser switches, group restrictions, and historical grants do not control browser tools after this change.
The Security and Groups pages no longer offer those switches, and old write actions are refused.
This supersedes the 2026-10-01 company and group setting amendment and the earlier team-grant requirement.
The launch's browser-tool availability, trusted owner, current dispatch, exclusive browser window, hostname policy, reviewer, audit, and broker checks remain required.
Hostname policy may still deny a website.
This decision does not give a bot another member's browser, bypass a credential handoff, enable browser tools in a deployment lacking the service, or prove semantic approval for unmediated website actions.
Behavioral tests must show that a current owner-bound bot dispatch receives tools despite historical disabled browser settings, while missing dispatch, window, reviewer, hostname policy, and service still deny.
Security and Groups tests must show no browser entitlement control and refusal of stale write actions.

## Per-run socket path — 2026-10-08

The host launcher uses a short private-root directory and a short socket basename so the per-run Unix socket pathname fits within 107 encoded bytes.
The launcher checks the pathname before starting a service and fails closed if the root is too long.
This repairs availability only; the dispatch grant, reviewer, hostname policy, audit, and browser broker checks remain unchanged.
This amendment does not decide whether browser automation remains a configurable company entitlement.
The behavioral test binds a run under a production-length service root and verifies that the resulting socket pathname fits and the worker receives a browser tool entry.


## Page links and off-screen find — 2026-10-06

A `browser.read` result may carry `links`: up to 40 labelled http or https links from the page, each a text of at most 512 bytes and a URL of at most 2048 bytes.
The guest relay omits the field when the page has none, and the host accepts a read without it, so an older guest image still reads.
A listed link is page content like the text; it is not a page read, and rule 16 below is unchanged.
An answer that names a listed link as a Markdown link still needs its own same-turn read; a plain URL is not checked.
`browser.find` scrolls the first match outside the 1024 by 768 viewport into view before it reports coordinates.
Later off-screen matches are skipped as before.
In one test, Claude Sonnet 5 could not give press-release links, and `browser.find` matched nothing for headlines below the fold.
A successful `browser.navigate` now returns a closed host-authored result naming the next step, not an empty object.
The relay changes take effect only in a guest image built from this revision; the host lane pins it.
This amendment does not change review, audit, provenance, or egress policy for any browser function.

## Current applicability — 2026-09-16

ADR 0067 (not in this repository) governs this record’s current profile and supersedes conflicting staged requirements below.
Deferred expansion; this record is not an active staged-launch dependency.
General host-relayed browser automation is unnecessary while the interactive VM and local browser work.
Earlier requirements for deferred capabilities apply only if those capabilities are explicitly activated and qualified.
This amendment changes design scope, not recorded implementation results.
Amendment note, 2026-09-19 (proposed): `browser.read` and `browser.find` are live behind the ADR 0067 access window; the increment's remaining three functions, `browser.navigate`, `browser.click`, and `browser.type`, are proposed for M2 rather than M3 so a cited answer can follow a result link the tool found, under this record's execution steps unchanged; see ADR 0080 (not in this repository) for the search that supplies the links.
Correction, 2026-09-23: no `browser.*` tool is declared to the model on `main`; `BrowserToolExecutor` has no production caller and activation (not in this repository) remains denied, so the 2026-09-19 note's "live" claim is withdrawn; the roadmap (not in this repository) records the delivery order.
Amendment note, 2026-09-23 (implementation seam): the model worker cannot reach the guardian, the audit service or the guest relay, so the broker's execution steps run in a host browser tool service for one generation (`workspaces/browser_tool_service.py`).
The worker calls it through `BrowserToolClient` and checks the service's kernel uid; the service accepts tool calls only from the worker uid and run bindings only from the launcher uid, and the console checks the guardian and audit peer uids.
The launcher binds one run to the guardian's window and host-defined dispatch label; the console requires that exact label in an automated or held window.
Every call is admitted against a route resolved from the generation's pinned hostname policy and current window binding, and re-resolved immediately before the relay command; read, find, click and type use the last route the host admitted for navigation, never a guest-reported address.
These are application guards; the console's relay command remains the broker boundary and the packet rules remain the operating-system boundary.
A held generation under node networking reports no window, so the tool path denies it until the host lane issues one.
Amendment note, 2026-09-23 (declaration and review): each browser call has one required review, obtained by the console for the exact command it forwards, as step 4 states.
The launcher binds the run's independent governed reviewer into the service, and the reviewer accepts the service's uid beside the worker's; the broker records a browser call without a second review because its host tool entry names the executor as the reviewer, which the broker admits only for the in-round computer-use class.
The worker declares the five tools only from a launcher-issued entry naming the service socket and uid, and only when the run's grant ceiling holds `browser:automate`.
The service refuses a bind without a governed reviewer or a current non-empty hostname policy, and the launcher then adds no entry, so no tool is declared.
`workspaces/browser_tool_contract.py` states the launcher seam and its failure semantics and carries a fake for the host lane.
Amendment note, 2026-09-23 (launcher and grants): the launcher starts one service process per bound run rather than per generation, so the service's lifetime never exceeds the run it serves.
The service's policy context is the run's current node dispatch grant, read for every decision; the capability must be in its ceiling and the grant unexpired.
`browser:automate` reaches a subject only through a team-tier grant rule within the company profile's delegation ceiling, and the launch ceiling must also carry it.
A held generation under node networking names one window so a run can bind to it; the window grants no network authority.
Correction, 2026-09-26: [ADR 0110](0110-per-bot-browsers-and-watching.md) selects one visible browser session shared by the member and admitted bots.
Its attachment and exclusive-control rules replace this record's separate headless process, blank-target startup, live-profile denial, and rejected default against one live browser.
The host review, policy, audit, provenance, and command bounds below continue to apply to the mediated tool path.
Unmediated guest browser actions have no semantic review or exact action-audit claim.
Amendment note, 2026-10-01: a security administrator can enable `browser:automate` in the company policy for every member.
An active group can restrict that operation for its members, and a restriction from any group wins over another group's grant.
The company switch and group setting are application guards compiled into the subject policy.
This replaces the earlier team-grant-only requirement for the activated profile.
The launch ceiling, access window, reviewer, hostname policy, audit, and host broker checks still apply to every browser call.
This amendment does not authorize unmediated website actions or claim semantic approval for them.

## Scope

This record defines the first host-relayed tool for the guest agent: bounded browser control offered to the model as ordinary function calls.
It amends the guest-local-only tool rule in ADR 0024 (not in this repository) and withdraws that record's rejected default against browser tools for the profile defined here.
It reuses the browser transport, relay, console checks, and window rules accepted in [ADR 0018](0018-controlled-browser-and-egress-slice.md) and the general automated browser mode in [ADR 0010](0010-workspace-lifecycle-storage-and-browser-control.md).
It applies the `computer-use` operation class, the required action reviewer, and the deterministic policy decision of the console core.
It does not authorize public destinations beyond the hostname policy in [ADR 0026](0026-hostname-bound-workspace-egress.md), semantic approval of website actions, vision model input, parallel bots, customer data, or production deployment.
It does not change the desktop transport, the RFB filter, or the private login handoff.

## Context

The guest agent executes terminal, file, and code tools inside the workspace under ADR 0024.
Those tools run in the guest and their results are guest-declared claims.
Before this decision, browser control existed only as an operator console: a trusted host process authenticates its caller by kernel peer credentials, admits one command at a time under an access window and generation, runs a required computer-use review and a policy decision, records audit, and forwards five fixed actions to an untrusted guest relay over vsock.
No code path lets a model tool call reach that console.
The Hermes bootstrap disables the browser, web, vision, and computer-use toolsets and fails closed if the local tool inventory changes.

Three bounds shape the design.
The v2 protocol limits a tool result to 16 KiB and the pinned local model profile accepts text only, so a screenshot cannot be a tool result.
The relay clicks by pixel coordinate on a fixed 1024 by 768 viewport, so the model needs a bounded way to locate targets without an image.
An awake workspace has exactly one access window, so the bot browser and the user desktop never run at the same time.

## Decision

### Placement

Browser control is a host-relayed tool.
The host executes it; the guest never does.
The model broker, not the guest, owns the tool declarations, argument validation, review, policy, audit, relay call, and result.
A browser tool result is recorded as host-observed because the host performed the call and read the relay reply.
Host observation still proves only that the relay answered, never the semantic outcome on the website.

The guest shim forwards the model's tool call to Hermes as an already-executed call with a host-supplied result.
Hermes local tool execution is not invoked for any `browser.*` name.
A guest that submits a `browser.*` tool result of its own is rejected as a forged host result.

### Declarations

The host declares the tools; the guest cannot add, remove, or redefine them.
A round's declared set is the union of the guest-declared local tools accepted by ADR 0024 and the host-declared browser tools admitted for this dispatch.
The host admits browser declarations only when all of the following hold: the dispatch ceiling includes `browser:automate`, the workspace holds an automated access window bound to this dispatch, current policy admits at least one hostname, and the required computer-use reviewer is available.
Otherwise no browser tool is declared for that round and a call to one is undeclared.

The first increment declares exactly five functions.

| Name | Arguments | Result |
| --- | --- | --- |
| `browser.navigate` | `url` string, 2048 bytes, `http` or `https`, hostname required | `{}` or `{"error": text}` |
| `browser.read` | none | `url`, `title`, and visible text of at most 8 KiB |
| `browser.find` | `text` string, 256 bytes | up to 16 matches with a bounded label, element role, and center coordinates |
| `browser.click` | `x` and `y` integers inside 1024 by 768 | `{}` |
| `browser.type` | `text` string, 512 bytes | `{}` |

Every argument object is closed.
Every result is a closed object of at most 16 KiB.
A screenshot is never returned to the model in this increment.
The relay gains two fixed actions: `find` evaluates a fixed host-supplied script and returns bounded element summaries, and `read` returns only bounded URL, title, and visible text.
The host-relayed `read` action never invokes screenshot capture or retains a PNG reply.
No other relay action, raw script, or CDP method is added.

### Execution

On observing a declared `browser.*` call the broker performs these steps in order and fails closed at each.

1. Validate the call arguments against the closed schema and record the call as host-observed.
2. Confirm the dispatch, generation, and automated window are current with the guardian.
3. For `browser.navigate`, resolve the hostname against the current ADR 0026 policy document bound to this window and deny before any relay call when it is not admitted.
4. Build the `computer-use` action proposal for `browser.<action>` with the exact arguments and destination, obtain the required reviewer result, and retain it in the browser review store.
5. Record the deterministic policy decision with operation class `computer-use`, the dispatch as run and dispatch, and the window as destination.
6. Reserve audit capacity, then forward the single fixed relay command.
7. Validate the relay reply shape, record the terminal outcome as `created`, `denied`, or `unknown`, and finish audit.
8. Append the result to the transcript as a host-observed `tool_result` and deliver it to the guest.

Steps 3 through 7 use the console core with the dispatch binding as the caller authority.
The console serves no inbound socket and has no caller peer check of its own (amended 2026-11-30).
It still checks the kernel peer uids of the guardian and the audit service that it calls (`guardian_uid` and `audit_uid`).
A relay timeout, malformed reply, or lost reply records `unknown` and returns an explicit unknown result to the model; it is never retried by the broker.
Each call is one durable decision; a retry of the same request identifier replays the retained outcome and never repeats the relay command.

### Browser instance and profile (historical; superseded by ADR 0110)

The bot drives the same subject-owned profile that the desktop browser uses.
The relay starts headless Chromium against that profile only while an automated window is open and closes it gracefully before the window ends.
Because the desktop generation is fenced before a bot dispatch boots, no live browser holds the profile; the relay removes a stale singleton lock only when no browser process exists in the guest.
A profile held by a live process denies the automated window rather than sharing it.

### Bounds

Existing ADR 0024 bounds apply: at most eight tool calls per round and eight rounds per turn.
At most 32 browser calls per turn across rounds.
[ADR 0293](0293-browser-call-limit-96.md) raises this limit to 96 calls; the other rules of this section are unchanged.
The model ledger reserves each host-executed browser call durably against the complete admitted turn binding before its executor runs.
Uncertain attempts retain their slot, exact round replay never executes again, and a call identifier cannot acquire another slot in a later round.
The first call over the limit records a denied browser-call-limit outcome before any executor effect.
A provider round whose terminal usage was not received still records an unknown model outcome independently of that browser-call denial.
Older turns with browser observations but no durable call accounting cannot resume browser execution with a fresh allowance.
Each relay command has one absolute 12-second guest deadline across browser startup and all CDP exchanges, and a 15-second host deadline.
Processing buffered CDP events and late replies checks the same deadline before every frame.
Best-effort cleanup triggered by a late attachment cannot extend the receiving phase's deadline.
Unsent session cleanup remains in a bounded guest queue and is sent only when a later call has pipe capacity and time.
An expired phase leaves remaining frames for a later call, where replies are still matched by identifier.
Content-free guest markers distinguish a request written to Chromium from a timeout while writing or waiting for its reply.
Those markers contain a fixed stage and CDP method, never a URL, page title, page text, request body, or reply body.
A transport timeout does not restart or terminate the running browser.
These guest availability checks do not change the host's independent deadline or authorize any browser action.
The 120-second run deadline includes browser waits.
A window closes at its lease expiry regardless of an in-flight call; the call then records `unknown`.

### Provenance and retention

Every `browser.read` and `browser.find` result is unknown-access content under [ADR 0028](0028-tool-call-provenance-enforcement.md) and receives a source record before it enters the transcript.
The existing authenticated `agent.append` operation first persists a host-observed-only `provenance_source` record in the encrypted conversation store.
The record carries the ADR 0028 browser source label, the exact result digest, call identifier, and a digest binding the admitted turn and round request.
The broker validates its exact content receipt before appending or delivering the tool result.
Source identifiers are deterministic over the admitted turn, request, call, and result digest, and retained bindings are checked before context assembly.
Source policy revisions come from the trusted admitted policy input rather than a manufactured permission revision.
Interruption after source persistence leaves an unknown model outcome and never re-executes the browser call or invents its missing result on replay.
Source metadata remains outside provider messages and guest event delivery; it remains part of durable transcript sequence and receipt accounting.
Screenshots are not captured in this increment.
When a later increment captures them, they are subject-private artifacts under ADR 0010 retention rules and are never model input without a separately accepted vision profile.
Typed text is not recorded in audit metadata; the review store retains the proposal digest.

### Answer links after a browser read

A completed answer that used `browser.read` treats simple Markdown HTTP links as source claims.
The content service compares each link with final page URLs in host-observed successful `browser.read` results from that same turn.
The comparison ignores URL fragments and normalizes scheme, hostname, and default port while preserving path and query.
An unmatched link marks the answer unverified and leaves its text visible with a diagnostic.
A guest-declared result, a refused read, a prior turn's read, and a mere `browser.navigate` do not supply a matching source.
This check is an application guard.
It proves only that the host observed a read of the linked URL in the same turn.
It does not prove that the page contained the claimed article, that a price is correct, or that a website action had the claimed outcome.
Plain URLs and non-Markdown links are outside this check.
Markdown links with nested URL parentheses or link titles are outside this increment.

### Control classification

Argument validation, hostname policy lookup, reviewer invocation, and window checks are application guards.
The host browser control endpoint with its exact recorded decision is the broker boundary for browser input.
Namespaces, nftables, the DNS proxy, and microVM confinement are operating-system boundaries.
No external review has tested them.
Nothing here isolates one bot from another in the same workspace or proves which guest process asked for a call.

## Consequences

The model gains governed website use without any guest-side browser automation, debugging port, or copied credential.
Every browser step has a reviewed proposal and a policy decision, and gives its outcome to the audit sink, which is more than the interactive desktop provides.
Text-only observation limits what the model can do on visually complex pages; `browser.find` covers labeled controls and links, not canvases or images.
The relay, the review store, and the policy store see one more caller path and need their concurrency assumptions re-checked.
Denying browser tools when any prerequisite is missing means most existing fixtures see no change in declared tools.

## Rejected defaults

- Returning screenshots to the model through the 16 KiB result bound or a side channel.
- Letting the guest run Chromium automation locally through a debugging pipe or port.
- Accepting a guest-declared `browser.*` tool or a guest-supplied `browser.*` result.
- Sharing one access window or one live browser process between the desktop and a bot.
  ADR 0110 supersedes the live-browser part while preserving exclusive control windows.
- Calling `browser.read` read-only or treating a completed relay reply as a website outcome.
- Retrying a timed-out browser command because the page looked unchanged.
- Adding a generic script or CDP passthrough action to the relay for convenience.

## Open implementation decisions

- The exact `find` script, its element summary schema, and its handling of frames and shadow roots.
- Whether `browser.read` should expose a bounded accessibility tree in place of visible text.
  Settled on 2026-10-23: `browser.snapshot` returns a bounded outline beside the visible text.
- Remaining live qualification of the host-executed result and guest shim path.
- The `browser:automate` capability name and its place in the ADR 0012 policy algebra.
- Screenshot capture, artifact storage, and the owner's review view in a later increment.
- Whether a vision-capable provider profile is ever accepted for browser observation.

## Required behavioral tests

1. A guest-declared `browser.*` tool, and a guest-supplied `browser.*` result, are rejected without a relay call.
2. Browser tools are absent from the declared set when the ceiling, window, hostname policy, or reviewer is missing, and a call to one is then undeclared.
3. Each of the five calls with valid arguments produces one reviewed proposal, one policy decision, one audit event, one relay command, and one host-observed result.
4. Malformed, oversized, or extra arguments deny before review, policy, or relay.
5. `browser.navigate` to a hostname outside current policy denies before the relay while a permitted hostname proceeds.
6. A relay timeout or malformed reply records `unknown`, returns an explicit unknown result, and never repeats the command on retry.
7. Replaying the same request identifier returns the retained outcome without a second relay command.
8. Window expiry during a call fences the generation and the call records `unknown`.
9. A `browser.read` result is bounded to its limits and carries an unknown-access source record.
10. Two subjects in one tenant and one in another cannot reach each other's relay, review store, or profile through the tool path.
11. A live browser process holding the profile denies the automated window under this historical process-launch design.
    ADR 0110 replaces this test with a single visible browser and an exclusive-control handoff.
12. The console core serves the tool path with the same review and policy stores.

13. A `browser.read` call invokes no screenshot method and retains no PNG in the review store or transcript.
14. Browser startup and compound CDP commands share one absolute deadline, including blocked writes and process shutdown.
15. Forwarded uncertainty goes to the audit sink as `unknown` and cannot replay as `denied` or `created`.
16. An answer with a Markdown link to a URL not returned by a same-turn host-observed browser read is unverified, while a matching read URL completes.
17. A redirect to a different final page, a refused read, and a guest-declared result cannot validate the linked URL.
18. Buffered event processing and blocked late-attachment cleanup stop at the existing phase deadline, and a later call ignores the old reply without restarting Chromium.
19. Pipe timeout markers distinguish write and reply waits without revealing request or page content.


## Browser relay feature dependency — 2026-10-25

This amendment fixes feature selection in an internal issue, finding 7.
It does not add a feature, change a guest image, or change the input-kind catalog.
The `browser-console-v3` value-field behavior uses the reference tools of `browser-console-v2`.
A selection of v3 without v2 is invalid.
The host refuses it instead of silently offering only the original five tools.
The host never inserts v2 to repair that selection.

The closed host call is `checked_browser_features(features) -> frozenset[str]`.
It accepts the existing list, tuple, set, and frozenset containers.
It accepts only the existing closed browser feature names.
It refuses an invalid selection with the existing `ProviderDenied` feature refusal.
Worker configuration keeps its stricter sorted, unique, nonempty list and existing configuration refusal.
The trusted image-label reader still ignores unrelated labels and then checks the selected features.
The service, executor, worker entry, and declarations check the same dependency.
No tool call, service start, or new authority repairs an invalid selection.

| Selected features | Result |
| --- | --- |
| No browser feature | Keep the original five tools. |
| v2 | Keep the existing reference and navigation tools. |
| v2 and v3 | Keep the v2 tools and the existing formatted-value behavior. |
| v3 without v2 | Refuse before binding, service start, or tool declaration. |
| An unknown explicit feature | Keep the existing refusal. |

The existing `FakeBrowserToolLauncher` is the executable fake for image selection and the worker entry.
Its dependency regression precedes the production caller changes.
The regression checks refusal for a v3-only image and the exact retained tool sets for valid selections.
These checks are application guards at the existing browser broker boundary.
They do not establish guest behavior, a security boundary, or deployment qualification.

## Optional input-kind hints and host preflight — 2026-10-25, finding 9

The closed preflight contract (not in this repository) adds an optional supported input kind to snapshot textbox nodes and their identity.
The host can use this untrusted, possibly stale hint to refuse known invalid text before console admission.
An absent hint keeps the existing live relay path.
A forwarded expected kind is checked against the live input before focus.
The host preflight is an application UX guard and does not replace live relay checks or establish semantic browser approval.
The compatible host and rebuilt guest must be deployed together because older strict shapes reject the added fields.
This amendment does not build, select, deploy or qualify a guest image.

## Hermes browser names — 2026-11-02

ADR 0230 slice 10 (not in this repository) gives eight browser tools the names of Hermes's own browser tools on an image with `browser-hermes-names-v1`.
For example, `browser.navigate` is `browser_navigate` and `browser.snapshot` is `browser_snapshot` for the model.
The six tools with no Hermes equivalent keep their names.
The relay, the review, the policy decision, the audit record and the bounds of this record do not change, and they name the host operation as before.
An earlier image keeps the earlier names.
This amendment does not add a relay command or a Hermes browser backend.

### Amendment — 2026-11-13

On an image with `browser-hermes-names-v1`, `browser.read` is `browser_read` for the model.
Hermes has no read tool.
In the live tests of 2026-11-13, Claude Haiku 5.5 called `browser_read`, because each other renamed tool had the `browser_` form, and the call had no tool.
A rename gives one name for each tool; an alias gives two names for one tool and a name that is not declared.
`browser.read` is not declared on such an image, the same as the other earlier names.
Host-authored text in results and declarations names `browser_read` on such an image.
The relay command, the review, the audit and the earlier images do not change.
`browser.find`, `browser.select`, `browser.reload`, `browser.tabs` and `browser.tab` are `browser_find`, `browser_select`, `browser_reload`, `browser_tabs` and `browser_tab` on such an image.
In the live re-test of 2026-11-13, Claude Haiku 5.5 called `browser_tabs` three times and the call had no tool.
Every host browser tool then has the `browser_` form on an image with `browser-hermes-names-v1`.

`browser_dialog` accepts `text` as well as the declared `prompt_text`, with the same bounds.
A call that has both is refused, and the refusal names `prompt_text`.

A refusal for arguments that are not valid names the tool, its missing required arguments and the arguments that it takes.
It uses only the host declaration of the tool; it never repeats an argument name or value that the model sent.

A read result whose list has the relay bound of 40 links, or fewer links to fit the result, has a note that the page can have more links.
The note points to `browser.snapshot`, or to `browser.find` on an image without `browser-console-v2`.

This amendment does not change the relay, the guest image or the result bounds.

## Amendment 2026-11-22: an oversize result after the call ran

A host tool result over the 16 KiB record bound is not kept.
The call already ran, so its refusal now has `ran: true` and says that the call ran.
It tells the model to check a change before it repeats the action.
The refusal shape stays `{ran, refused}` and still carries no page content, so it records no source.
`is_browser_refusal` accepts both values of `ran`.
Refusals before a call runs keep `ran: false`.
This amendment does not change the relay, the guest image or the result bounds.
