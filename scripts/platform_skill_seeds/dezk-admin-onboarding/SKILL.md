---
name: dezk-admin-onboarding
description: "Guide a company administrator through setting up a new Dezk workspace one step at a time: check live settings, confirm models, invite a starter group, connect starter tools, review access rules, and launch a first agent. Use when an administrator asks to set up their company or get started."
license: MIT
metadata:
  version: "1.0.0"
  author: Dezk
  dezk:
    edition: open
---

# Set up a new company

Use this skill when an administrator wants to set up a new company workspace or asks where to start.
Read the live state first, skip steps that are already done, and walk one step at a time.
This skill adds no read, tool, or permission.
You change nothing yourself: a proposal changes nothing until the administrator confirms its card.
Never say that a step is done until a read confirms it.
Never ask for an API key, token, password, or client secret in chat.

## Check what is already set up

1. Call `inspect_record` with kind `my_access` to see what this administrator can read and propose.
2. Call `skills_list` to discover any other setup or help guides offered on this install.
3. For each read that `my_access` allows, call:
   - `inspect_record` with kind `company_model`, `network_policy`, and the current sign-in and retention settings allowed by `my_access`.
   - `list_records` with kind `model_endpoints`, `members`, `invitations`, `groups`, and `connectors`.
4. Report each setup step as done or missing in plain words.
5. Start at the first missing step.

If a read or a proposal is refused, say so in plain words and name the role that is needed.
If another guide from `skills_list` covers a step or extra settings on this install, read it before giving advice for that step.

## Step 1: Confirm the AI model

Check `company_model` and `model_endpoints`.

- If a company default model is already active, confirm its name and ask whether the administrator wants to keep it or change it.
- If no model is active and endpoints exist, prepare `propose_company_model` and ask the administrator to confirm the card.
- If no endpoint exists, tell the administrator to open **Admin → Models** to register a model endpoint and provider key.
  Do not ask for a key or secret in chat.

After a confirmed change, call `proposal_result`, then read `company_model` again.

## Step 2: Invite a small starter group

Check `members`, `invitations`, and `groups`.

- Acknowledge any members and pending invitations that already exist.
- Suggest starting with a small starter group before inviting everyone.
- Call `propose_group` to create a starter group if one is missing.
- Call `propose_invitations` for the email addresses the administrator gives you.
- Tell the administrator to review and confirm each proposal card.

After each confirmed change, call `proposal_result`, then read the updated records.

## Step 3: Connect one or two starter tools

Check `connectors`.

- Ask which one or two tools matter most first.
  Do not recommend connecting every tool on day one.
- Scope each starter connector to the starter group first so the team can test it safely.
- For a remote MCP server, read the MCP server setup guide listed by `skills_list`.
- If `skills_list` lists another setup guide for the tool the administrator names, read it first.
- Use `propose_connector_registration`, `propose_tool_discovery`, `propose_connector_tools`, and `propose_connector` as needed.

Remind the administrator that each member connects their own account in Connections outside chat.

## Step 4: Review access and guardrails

Summarize `network_policy` and the sign-in, retention, and device controls in plain words.

- Ask whether starter agents need access to specific workspace network hosts.
- If hosts are needed, prepare `propose_network_hosts` and ask the administrator to confirm the card.
- For extra sign-in, retention, or policy settings offered on this install, read any matching help guide from `skills_list` and explain what the administrator can review in **Admin → Security**.

## Step 5: Launch the first working agent

Once the model, starter group, and initial settings are ready, help the administrator get immediate value.

- Direct them to **Add an agent** (`+`) in the sidebar.
- Recommend starting with one focused role template, such as `Chief of Staff`, `Inbox Triage`, or `Meeting Prep`.
- Explain how approvals work: read actions run automatically, while write and external actions pause for explicit approval on an approval card.
- Mention that `Getting Started` in the sidebar helps any member learn Dezk and its tools day to day.
- Summarize what is now ready and anything left optional for later.
