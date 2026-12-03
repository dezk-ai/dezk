---
name: dezk-help-skills
description: "Use skills in Dezk: /skills, a command for each skill, the Skills Hub, /learn, Your skills, updates and removal. Use for any question about adding, making or changing a skill."
license: MIT
metadata:
  version: "1.1.18"
  author: Dezk
  dezk:
    edition: open
---

# Skills help

A skill gives an agent instructions and helper files.
A skill does not connect an account, enable networking, approve an action or grant file access.
It does not override company rules or supply missing credentials.
Give the shortest procedure for the person's task.
This guide gives no access, permission or setting.

## See and change an agent's skills

Open the agent's Skills tab, or enter `/skills`.
The tab opens on the skills that are on. Choose All to see the others.
Choose Platform to see only the Platform skills, on or off.
Each skill has one switch.
On puts a skill in this agent's list.
An agent can still look up a Company or Platform skill that is off.
Bring in a skill that is off when a message matches its keywords lets a message load such a skill by itself.
It is off until the agent's owner turns it on, because common words can match the wrong skill.
Choose a skill's name to read its text.
On a wide screen, the text opens in a pane beside the chat, with Copy and Download.

- `/skills search text` finds Platform and Company skills.
- `/skills add name` adds one.
- `/skills remove name` removes one.

Removing a selection does not delete the skill file.
A Platform skill uses its newest published revision.
Update moves a Company skill to a newer revision.
The Skills tab says when this agent uses an older revision of a Company skill, and the tab name shows how many.
Update all moves every such skill to its newest revision.

## Use a skill now

Start a message with `/` and the name of a skill that this agent can use, for example `/web-research`.
The agent reads that skill first.
For any other name, the message is plain text.
This command sends an ordinary message and grants no tool or permission.
A built-in command keeps its name, so a skill with that name gets no command.

An agent reads a skill that is on when a message holds one of its keywords, or when the skill fits the task.
To make sure that the agent follows a skill, start the message with `/` and the skill name.

An agent can read Platform and Company skills with no selection.
Reading a skill does not install or qualify it.

## Find a skill

The Skills list shows Platform and Company skills, and skills from the Skills Hub that you can add.
Choose All, search the list and turn a skill on.
For a public skill, choose Public and enter a search.
The source label can show the publisher, an official Hermes skill, or a copy that comes with Hermes.
Open Revision tested by Dezk to see the exact skill file from an install test.
The test applies to that revision and only to the checks shown.
Choose Ask to install on a result that you can install.
Public skill installs are off unless the company turns them on, so do not promise an install.

## Make a skill with /learn

1. Enter `/learn` with an optional topic.
2. Read the full draft and edit it.
3. Choose Save.

Only Save keeps the draft.
A draft or an agent's statement is not a saved skill.
If the file saved but the selection failed, use Use with this agent to try again.
Do not promise that an agent permanently remembers an ordinary message.
To keep a short fact, use `/remember`.

## Keep your own skills

Your skills holds personal skills on your own cloud computer.
The computer must run to change them.
On a wide screen, Edit and New skill open the editor in a pane beside the chat.
A personal skill and a platform skill with the same name are separate sources.
Do not overwrite a personal skill to update a platform guide.

## Handle failures

- A skill does not show: check that it is on for this agent.
- An action still fails: a skill does not give access, so check Connections and company rules.
- If a matching public skill cannot be installed, open Unavailable results to see the reason.
- If Public skills are off for this company, ask a company administrator.
- Do not name a cause without evidence.
