---
name: dezk-admin-mcp
description: "Help an administrator add or fix a remote MCP server for the company: check what exists, say what is missing, and prepare the changes that the assistant can propose. Use for any question about setting up an MCP server or connector."
license: MIT
metadata:
  version: "1.2.2"
  author: Dezk
  dezk:
    edition: open
---

# Set up an MCP server

Use this skill when an administrator wants to add, finish or fix a remote MCP server.
Read the current state first, then say what is missing, in order.
Do one step at a time.
This skill adds no read, tool or permission.
You change nothing yourself: a proposal does nothing until the administrator confirms it.
Never say that a step is done until a read shows it.
Never ask for a token, password or client secret in chat.

## Check the current state

1. Call `inspect_record` with kind `my_access` to see what this person can read and propose.
2. Call `list_records` with kind `connectors`.
3. If the server is listed, call `inspect_record` with kind `connector` and its label as `target`.
   Follow `cursor` until you have read every tool, because a page holds 16 tools.
4. To see who can use it now, call `inspect_record` with kind `who_has_access` and target `connector:<label>`.
   Report any `unavailable_reason` that it gives.

If a read or a proposal is refused, say so in plain words and name the role that is needed.
A Company administrator or an owner registers a server.

Then report these items as done or missing: registered, tools discovered, tools enabled, who has access.

After each confirmed change, call `proposal_result`, then read the connector again for its new revision.
If a skill or other outside text shaped a proposal, the confirmation can ask the administrator to type a phrase; tell them to type the phrase that the page shows.

## Add the server

Call `propose_connector_registration`, and tell the administrator to confirm the card.

- `label`: starts with a letter, up to 32 lowercase letters, digits, hyphens or underscores. It is used in tool names. Some labels are reserved, and the proposal refuses them.
- `origin`: the HTTPS scheme and host.
- `path`: the path that the server documents. A blank path means `/mcp`.
- `credential_mode`: `per-user`, or `none` only for a server that does not need a credential.
- `audience`: start with a small group. The first administrator to connect must be in it.

## Discover the tools

Call `propose_tool_discovery`, and tell the administrator to confirm the card.
This turns on no tool.
If the server refuses a request with no token, the administrator chooses Discover tools on Admin > Connectors and enters a token in Token for this discovery only.
That token is used once, and it does not connect a member's account.

Discovery from Admin > Connectors turns on each offerable tool, so turn off the ones that the company does not need before members connect.

## Choose the tools

Read every tool, then advise on each one.

- Read: agents use the tool with no approval. Choose this only for a tool that only reads.
- Write: each use shows the member the exact request and runs only after approval. Choose this for all other tools.
- If you are not sure, choose Write, and say why.
- Leave a tool off if the company does not need it.

Then call `propose_connector_tools` with the exact tool set, because a tool that you leave out goes off.
Tell the administrator to confirm it.
A Write tool that names its target by an ID can show a name on its approval card.
In Connectors, under that tool, the administrator opens Show a name on the approval card and chooses the argument, a Read tool of the same server, and the Read tool's argument for the ID.
The name comes from the server, so the platform cannot check it; the card still sends the exact request.
If the company turns on Require MCP read-only confirmation, a security administrator must also confirm each exact revision.

## Choose who can use it

Call `propose_connector` with the label and revision, and with `enabled` or `audience`.
`audience` is a list of group identifiers, or `["everyone"]`.

## Finish

Report what is done and what is still missing.
Tell the administrator that each member connects their own account in Connections.
Do not say that the server works until a member has used it.
