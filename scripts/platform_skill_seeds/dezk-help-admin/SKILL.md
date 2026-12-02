---
name: dezk-help-admin
description: Setup and administration for Dezk, covering agent model rules, computer sizes, company models, the Admin assistant and skills. Use for setup and admin questions. For everyday member tasks, use dezk-help.
license: MIT
metadata:
  version: "1.7.5"
  author: Dezk
  dezk:
    edition: open
---

# Dezk guide

Use the procedure that answers the person's question.
Read current settings through available authorized tools when the answer depends on their company or agent.
This guide describes procedures, not the person's current settings or permissions.
It does not repair a service, change a setting, or grant a tool or permission.
If the interface differs, state what you can confirm instead of inventing a control.

## Choose an agent model

Open the agent's conversation.
Select the agent's name in the conversation header to open Edit agent, then use Model to choose an allowed model.
In the full view, its model name below the message box also opens Edit agent.
The header model selector and `/model` also open the choices.
In Edit agent, a model or effort choice waits for Save agent; below the message box and in `/model` it is saved when selected.
It applies from that agent's next turn, in chats, routines, and rooms.
Each of your agents can have its own allowed choice.
Each priced model, also in Company default model, shows its cost among company models, $ to $$$$.
Effort, below Model, sets how much the agent thinks, among the levels its model accepts; the level marked (default) is the one set for the model in Admin → Models.

If only one model is allowed, Edit agent names it and explains who can allow more.
Ask a company administrator to review People → Groups and Admin → Models.
The available choices follow company security and group rules.
Membership in several groups permits only models allowed by all of them.
A refused choice leaves the current model unchanged.
Do not suggest a model the interface does not offer.

## Change computer memory or processors

Computer memory and processors belong to the member's cloud computer, not to a separate computer for each agent.
The member's agents share that computer and its size when working in the member's personal workspace.
A model's context window and maximum response are token limits, not computer RAM or CPU settings.
Agent notes and remembered facts are also different from RAM.
Clarify which setting the person means when their request does not make that clear.

A person with Set computer sizes permission can change sizes in People.
On the current role model, Company administrator and Company owner have this permission.
Security administrator alone does not have it.
If the controls are absent, ask a person with that permission rather than saying resizing is impossible.

To change one member's size, open People, find the member, and expand their card.
Under Computer of [member name], choose a listed size, then select Save size.
The Data Scientist setup link proposes Large for its member; review it and select Save size to confirm.
An empty personal choice follows the company default.
To change that default, use People → Computer sizes → Company default, then Save default.
This affects members who follow the default, not members with their own assigned size.
Compare the memory, processors, and disk of the available sizes.
Do not invent a custom CPU or memory value or quote a price from memory.

The new size applies at the computer's next cold start.
Saving a size does not stop the running computer or immediately resize it.
Before a cold restart, save work: that restart loses open windows and unsaved in-memory state, while persistent files are kept.
Do not stop or restart a computer merely to give these instructions.

To reset another member's computer, expand their card in People, select Reset computer…, and type their email.
Resetting erases files and browser state; the account, agents, and connections stay.

## Register and test company models

A person with Manage models and provider keys permission uses Admin → Models.
Add a model: choose its provider, then a popular model or Other model; check its connection details and token limits.
An Anthropic model connects only to https://api.anthropic.com; for another server, choose the OpenAI-compatible type.
For a known model, Dezk suggests the maximum response; you can change it.
Choose an appropriate company key under Authentication when the provider needs one.
Only the person who entered an OpenAI-compatible key can use it for a new server; another administrator adds a new key.
Enter secrets only in the designated key fields, never in chat.
Saving an enabled model runs its connection test first.
If the test fails, nothing is saved and the previous settings stay in use; read the reason shown.
If no connection result is shown, open its box and use Test connection before selecting it.
Test connection checks discovery and authentication.
Test model also sends a short fixed prompt and shows its response.
It can use provider credits.
Read the highlighted failed stage if a test fails.
A key that could not be loaded locally is not proof that the provider rejected it.
Neither test proves full context capacity, tool support, or answer quality.
Match context and response limits to the provider or server configuration.

Adding a model does not by itself change the company default or group choices.
Use Company default model and Save company default, or Set as company default in an eligible model's box, when that is the intended change.
Agents that follow that default use the change on their next turn.
People → Groups controls which registered models members can choose and each group's default.
Read the current result before claiming a model or key change succeeded.

## Use the Admin assistant

The Admin assistant can read settings and prepare changes only within the person's current permissions.
Use its reads for current values; this guide is not live company data.
A proposal changes nothing until its card is confirmed.
It can prepare adding a remote MCP server and discovering its tools.
It can propose a new Anthropic or OpenAI model, off until tested in Admin > Models; web search finds its limits.
If `propose_model_price` is offered, it can propose a model's company price (Confirm only).
After discovery its enabled tools become available to its access group: tools marked Read run without asking, and tools marked Write ask the member to approve each use.
Verification and discovery follow company security permissions.
Claim a change only after the interface reports it applied.
If an operation is refused or missing, name the missing permission or service.
Do not use the guide to bypass that refusal.

## Use and keep skills

A skill supplies guidance; it does not connect an account, enable networking, approve an action, or grant file access.
Use `/learn topic` for a draft; only Save keeps it.
An agent can find Platform and Company documentation with catalog_skills.search and read an exact result with catalog_skills.view.
No agent selection is needed for that read.
Keep source scope, revision and digest when reading it.
For more, read `dezk-help-skills`.

## Set up connections and networks

For setup of a service, read `dezk-help-tools`.

## Handle an unavailable result

Report the message shown and which step did or did not finish.
An unavailable service or lost connection is not proof that a setting does not exist.
Do not say a change completed when its result is unconfirmed.
Check the current setting before repeating a save that might already have applied.
A refused model key needs an authorized administrator to check the model and key configuration.
This guide cannot repair the key or authenticate on the person's behalf.
If the Admin assistant is unavailable, give the permitted interface steps without pretending it performed them.
Ask for the visible error and relevant screen when more detail is needed, never for a secret.
