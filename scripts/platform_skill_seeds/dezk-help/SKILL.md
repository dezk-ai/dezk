---
name: dezk-help
description: "Member help for Dezk: agents, models, chats, files, skills, routines, connections, shared computers and invitations. Use first for everyday Dezk questions."
license: MIT
metadata:
  version: "1.8.15"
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
Getting Started explains Dezk from these guides and offers topics (ordinary chats offer starters, including a visual artifact); the member can delete it.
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
Use Retry or `/retry` for failed replies; check results first.
Use `/help` to list commands; only member commands work, not text in an agent reply.

Use `/new`, `/reset`, or `/clear` to start a new conversation with the same agent.
The agent's ⋯ menu also offers Reset context, after a confirmation.
Past conversations, in the agent's ⋯ menu or `/resume`, keeps the old one to reopen.
It keeps files, saved skills, and instructions.
A built-in assistant keeps the current chat; a new chat does not restart the computer.
`/compact` summarizes earlier turns; `/artifact` asks for an artifact, diagram or document.
`/search text` finds chats; `/link` copies a link (grants no access).

## Choose an allowed model

Select the model name below the message box, use Model in Edit agent, or enter `/model`.
In Edit agent select Save agent; elsewhere the choice saves when selected. It applies next turn.
Effort below Model sets how much it thinks; higher costs more.
If only one model is allowed, ask an admin to review People → Groups and Admin → Models.
A member cannot add an unapproved model by typing its name.
In the simple layout, use Edit agent in the agent's ⋯ menu; `/model` needs Full in Account → Appearance.
Model token limits are not computer RAM or processors.

## Work with files and previews

Artifact files (docs, diagrams, code, pages) open beside wide chats; use the Artifacts menu or Open beside to revisit.
Diagrams add Zoom/Fit, Copy, SVG, and Open beside; image previews toggle Light/Dark canvas.
Open Files or `/files`; `/attach` attaches files; Upload in Files adds one.
A sleeping computer stops file work; follow recovery steps.
Open a file to preview it; failed previews change nothing; Download gives the original.
Your browser sandbox runs interactive artifacts without sign-in or data fetch; navigation can still send requests before closing.
Links show their address before Open; off for the company or in rooms, source shows.
HTML scripts run at once unless pages are off; if a page fails, use Try again or Source.
Share under an artifact, page or file follows it; public links update only when published in Shared, where Manage stops them.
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

Ask your agent in plain words.
One routine covers a window, such as hourly from 9 to 5 on weekdays.
Or type `/routine` for a draft, review its task, schedule, time zone, destination, and readers, and select Save routine.
A room-posting routine needs the agent owner's approval of its terms.
Use Approve, Approve again, Decline, or Cancel routine as needed.
A paused routine can require fresh approval.
A paused routine must repeat; resume before changing to Once, or cancel it.
You cannot approve or cancel another member's routine.
A run with nothing new posts nothing unless told to.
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
In People, open Invite a person, enter the email, choose roles (and optional groups for Security admins), and create the link.
Send the private link shown once; it works for 24 hours.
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
