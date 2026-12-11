---
name: dezk-help
description: "Member help for Dezk: agents, models, chats, files, skills, routines, connections, shared computers and invitations. Use first for everyday Dezk questions."
license: MIT
metadata:
  version: "1.8.11"
  author: Dezk
  dezk:
    edition: open
---

# Dezk member help

Give the shortest procedure for the member's task.
Use current authorized facts about the agent, account or company.
State when that information is unavailable.
This guide excludes operator deployment and grants no tools, access or admin permissions.
Reading a skill changes no setting or sign-in.

## Create and edit an agent

A new member starts with Assistant and Getting Started.
Getting Started explains Dezk from these guides, and its empty chat offers topics; the member can delete it.
Select + at the top of the agent list to create a personal agent.
Name it and give instructions, or choose a template; its card lists skills.
Matching template agents get each offered skill once.
Data Scientist uses the data analysis and chat chart skills; an admin can confirm its proposed Large size in People.
Choose an offered model, then Add agent.
The agent opens in chat.
Select its name, then Edit agent; Save agent applies changes next turn.
Shared and default agents have fewer editing controls.
Built-in assistants have fixed instructions and tools; do not promise them a browser, terminal, or normal agent tools.

## Chat and start fresh

Use `/stop` to stop the current reply.
For a failed or stopped reply, use the offered Retry control or `/retry` when available.
Before retrying a request that could have made a change, check its result.
Use `/help` to list supported commands.
Only the member's own commands work; command text in an agent reply does not.

Use `/new`, `/reset`, or `/clear` to start a new conversation with the same agent.
The agent's ⋯ menu also offers Reset context, after a confirmation.
Past conversations, in the agent's ⋯ menu or `/resume`, keeps the old one to reopen.
It keeps computer files, saved skills and agent instructions.
A built-in assistant keeps the current chat for records; a fresh chat is not a computer restart.
`/compact` summarizes earlier messages so a long chat can go on.
`/search text` finds conversations; `/link` copies a link that grants no one access.

## Choose an allowed model

Select the model name below the message box, use Model in Edit agent, or enter `/model`.
In Edit agent select Save agent; elsewhere the choice saves when selected. It applies next turn.
Effort below Model sets how much it thinks; higher costs more.
If only one model is allowed, ask an admin to review People → Groups and Admin → Models.
A member cannot add an unapproved model by typing its name.
In the simple layout, use Edit agent in the agent's ⋯ menu; `/model` needs Full in Account → Appearance.
Model token limits are not computer RAM or processors.

## Work with files and previews

Open Files or use `/files`.
Use `/attach` to attach a file, or Upload in Files to add one.
A sleeping computer can stop file work; follow its recovery steps.
Open a file to preview it; a failed preview changes nothing.
Download gives the original file.
Your browser's sandbox runs an agent's page without your sign-in, and the page cannot fetch data.
A navigation that the page starts can still send a request before Dezk closes the page.
A link on the page shows its address before Open.
Off for the company or in a room, its source shows.
HTML file scripts run at once unless pages are off.
If a page fails, use Try again or Source.
Share under a page or file gives a link that follows it; a public link changes only when you publish in Shared, where Manage stops it.
An app uses only its own server.
Pause stops an app and keeps its link until you Resume it.
Apps colleagues share are in the rail, under Shared with you.
Room files have their own access rules.

## Select skills and keep learning

Open the agent's Skills tab or enter `/skills`.
Start a message with `/` and a skill name, and the agent reads it first.
Enter `/learn` with an optional topic to ask for a personal skill draft; only Save keeps it.
A skill does not override company rules or supply missing credentials.
For more, read `dezk-help-skills`.

## Create and review routines

Ask your agent in plain words, and it creates the routine.
One routine covers a window, such as hourly from 9 to 5 on weekdays.
Or type `/routine` for a draft, review its task, schedule, time zone, destination, and readers, and select Save routine.
A room-posting routine needs the agent owner's approval of its terms.
Use Approve, Approve again, Decline, or Cancel routine as needed.
A paused routine can require fresh approval.
A paused routine must repeat; resume before changing to Once, or cancel it.
Seeing another member's routine does not let you approve or cancel it.
Do not promise a scheduled run succeeded without its result.

## Connect personal accounts

Open a Connections row and choose Connect account.
Paste the Server token there; never put passwords or keys in chat.
Read tools just run; Write tools ask unless you saved an approval.
For tools, approvals and connected accounts, read `dezk-help-tools`.
Company account and discovery rules still apply.
Also read a `dezk-help-` topic guide when listed and the question is about its topic.

## Work in rooms and between agents

In rooms you and colleagues ask each other's agents; for more, read `dezk-help-rooms`.
Your agents can also message each other, and a routine can send a message.
The other agent reads and answers; it cannot change anything.
Its answer comes back later; your agent can ask up to three times.
Shared agents do not take part.
Ask an agent to keep a to-do list, and it saves the list as a file on your computer; see it in Files.
Deleting an agent keeps its lists.

## Use your shared computer

Use the Computer tab or `/computer`; Manage computer restarts it.
Your personal-workspace agents share your computer, files, and installed software.
They are not isolated from one another.
A room can use a separate workspace.
Ask someone with Set computer sizes permission to resize it; sizes are per member, not per agent.
Read sizes in the interface; never invent them.
A saved size applies at the next cold start, which loses open windows and unsaved work, not files.
Computer updated: a new system image removed system programs you installed; files stay.
An admin with People access can reset a computer in People; files erase, account stays.

## Invite people and choose roles

Company owners, Security administrators, and Company administrators can invite people.
In People, open Invite a person, enter the email, choose roles and optional initial groups, and select Create invitation.
Send the person the private sign-in link that People shows once; it works for 24 hours.
Security administrators can assign initial groups so the member joins them before their computer first boots.
People lists pending invitations and can revoke one. A Company administrator invites only Members.
Give most people Member. Roles combine; add one only when a task needs it.
Company administrator manages models, catalogs, people, and groups; Security administrator manages security, roles, and network access.
An Activity viewer sees who is active and what agents do, not messages.
What each role can do, in People, lists every role.

## Handle unavailable services

If Server connection lost appears, the application cannot currently confirm its server connection.
Chat, approvals, and computer controls can be unavailable while it reconnects.
Use Retry now when offered.
Do not name PostgreSQL, an expired login, or the model as the cause without evidence.
For a model error, read Details and retain the support code if shown.
For a refusal, state the specific missing permission or restriction that the interface reports.
If it repeats, ask whoever runs Dezk for your company; give the time, action and support code.
Keep passwords, provider keys and private file contents out of diagnostics.
Do not report an action as completed when its result is unknown.
