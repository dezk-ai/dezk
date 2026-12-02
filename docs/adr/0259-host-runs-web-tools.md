# ADR 0259: The Host Runs the Web Tools

- Status: Accepted on 2026-11-04 by the product owner, as the direction of an internal issue; the details below are engineering choices
- Date: 2026-11-05
- Decision owners: Product owner, model and agent lane
- Issue: An internal issue
- Reverses: ADR 0230 (not in this repository) slice 6
- Builds on: ADR 0080 (not in this repository), [ADR 0243](0243-agentic-loop-on-the-host.md)

## Scope

This record moves `web_search` and `web_extract` out of the guest.
The host runs both tools, and no guest code takes part.
It does not cover MCP servers or the other connector proxies, which also run through the guest.
It does not remove network access from a guest shell or browser.
The egress policy of that network access does not change.

## Context

ADR 0230 slice 6 retired the host-relayed `web_search` of ADR 0080.
Hermes's web tool then ran in the guest and reached the search provider through the route proxy.
The search key and the provider call stayed on the host.
The guest held only the code that makes the request and formats the result.
So a search starts a computer, and it has a guest route that it does not need.
A turn with search available must keep stub tools in the image table.

## Decision

### 1. Names and result shapes

The model sees the Hermes names `web_search` and `web_extract`.
Their results keep the Hermes shapes of the pinned versions 0.21.5 and 0.22.5, so unmodified skills keep working.

- `web_search` returns `{"success": true, "data": {"web": [{"title", "url", "description", "position"}]}}`.
- `web_extract` returns `{"results": [{"url", "title", "content", "error"}]}`.
- A failure returns `{"success": false, "error": <text>}`.

### 2. No Hermes code on the host

The host does not import Hermes web code, because that would move it out of the guest boundary.
Platform code builds the provider request and reads the provider answer, for Brave and Tavily.
`workspaces/web_search_contract.py` keeps the declarations and the argument checks.

### 3. Path

The model broker runs the tools as host tools with no computer.
The executor sends one request to the host web search service.
The service uses the existing entry check, turn bound, daily cap, key handling and upstream of ADR 0230 slice 6.

### 4. Audit

The service reserves audit capacity before the provider call and records the exact outcome, as ADR 0080 did.
The route proxy has only its call log, so this is a stronger rule than slice 6 had.

### 5. Long results

The host cuts a long `web_extract` text to the Hermes head and tail, with a default of 15000 characters.
Hermes also saves the whole text on the guest disk, and the host does not, because a turn can have no computer.
The result says that the text is cut.
The model can read the page again with the browser or the terminal.

### 6. Differences from the guest tool

- Hermes keeps a short memory of recent results, so a repeated call does not reach the provider. The host has no such memory, so each call counts against the cap.
- The host refuses a `web_extract` URL that holds a credential, and it checks each URL with the contract's URL check. The provider fetches the page, so the host makes no request to that URL.

### 7. Turn budgets (owner, 2026-11-18)

A turn can make 16 `web_search` calls and 16 `web_extract` calls; each budget counts on its own.
Before, one budget of 8 counted both tools, and the ninth call was refused.
In a test, a digest of ten law firms used all 8 calls on searches and could read none of the pages it cited, with the Dezk `competitor-watch` skill and with the unmodified Hermes `competitor-news-monitor`.
A `web_extract` call reads up to 5 URLs, so one turn can read up to 80 pages.
The daily cap of each company still bounds the provider calls and their cost.
A call over its budget is refused before any audit reservation, as before.
The budgets are an application guard on resource use, not a security boundary.

## Control classification

- Key handling follows ADR 0015.
- The model broker is the broker boundary of the tool call.
- The entry check, the turn bound and the daily cap are application guards inside that boundary.
- Audit reservation and outcome are an application guard; the open edition keeps no audit record (NullAudit).
- Text from the provider stays untrusted.
- This record makes no security guarantee. Its controls have not had an external review.

## Slices

1. Host-loop turns run the web tools on the host. This removes the reason for a computer on those turns. Old images stay as they are.
2. Old-path turns reach the host tools through the guest's host tool wrapper, on a new image with no web toolset.
3. After the pin moves: remove `guest/hermes/web_proxy.py`, the route proxy path, `web_tool_names`, the stub tools and the `web_search` turn field.

Amendment, 2026-11-06: slice 2 is not needed, because ADR 0243 slice 11 removed the old path first.
Slice 3 is done, and it did not wait for a pin. The host stops the path, so the change works on the pinned image.
The broker no longer sends the `web_search` turn field, so a guest never configures Hermes's web tools.
The declarations come from the host's table, with no guest stub, on each turn except a room turn.
A room keeps its text-only surface and has no web tools, as before.
The route table has no `brave` or `tavily` provider, so a guest shell has no search route through the route proxy.
A guest stub for a web tool is now refused as an unknown tool.
ADR 0194 protection still keeps the provider off, and this is an application guard.
This change does not remove network access from a guest shell or browser.
The old call log rows with `results` stay in place, and no reader uses them now.
`guest/hermes/web_proxy.py`, the guest validator and the seams change only on the next image.
A live `web_extract` is still not proven, because the test install has only Brave.

Each slice adds no tests net of the tests it removes (ADR 0217).

## Rejected defaults

- Run Hermes web code on the host. It would move unreviewed code out of the guest boundary.
- Restore ADR 0080's result shape. It added fields that the Hermes tool does not return.
- Save the whole page to the guest. It would start a computer for a search.

## Open implementation decisions

- The length of the head and tail when a company sets no value.
