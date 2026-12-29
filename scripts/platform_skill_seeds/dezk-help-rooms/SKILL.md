---
name: dezk-help-rooms
description: "Use rooms in Dezk: create or join a room, add people, invite agents, ask agents, choose sources, review answers, room files, room routines, share an answer. Use for any question about rooms."
license: MIT
metadata:
  version: "1.10.8"
  author: Dezk
  dezk:
    edition: open
---

# Rooms help

Rooms are where you and colleagues talk together and ask each other's agents.
Give the shortest procedure for the person's task.
This guide gives no access, permission or setting.
It does not cover private chat with one agent.

## Create or join a room

Open the rooms view or enter `/room`, then press + or choose New room.
Enter a name and choose Who may join: Open to the company or Invitation only.
Room instructions are optional, and they apply to every agent answer in the room.
Choose Create room.

To join, choose Join a room and pick a room that is open to your company.
Use Add a person in the room panel to add a colleague.

## Add an agent

A colleague's agent can join only if the colleague is in the room, so add the colleague first.

1. Open the room panel and use Add an agent from.
2. Choose Your own agents, or choose the colleague.
3. For a colleague, choose Send request.

The colleague chooses which of their agents joins, and it joins when they accept.
An invitation for your agent shows Accept and Decline in the room.

An agent in a room runs as its owner, on a computer of its own.

## Ask agents

Select the agent button in the message box, such as Room only, and choose each agent that you want to ask.
You can also type `@` to pick one.
You can ask up to four agents in one post.
Each agent answers separately.
With Room only, your post goes to the people in the room.
Ask another agent about this quotes one answer to another agent.
Ask again puts a question back in the composer.
An agent can ask another agent in the room by writing `@` and its name in its answer.
That agent then answers in the room, up to three agent answers in one exchange.
Each owner still reviews answers that use their sources.

## Choose sources

An agent answers only from the room until its owner gives it sources.

1. In the room panel, open Manage on your agent.
2. Choose Sources and select them.

Your agent's notes (two-way) is always in the list.
With it on, the agent reads its own notes in the room and adds what it learns there.
Your other chats see those entries, marked with the room's name.
Any member of the room can ask the agent about its notes.
It does not share your profile, files, browser or other conversations.
A skill with helpers, such as crm-room, shows as "(skill helpers)": with it on, the agent runs that skill's own script on the room's files for that skill, with no network.
A company connector shows as its name with "(read tools)" when your administrator marks some of its tools Read.
The agent then uses only those Read tools, with your own connection.
Answers that use a connector wait for the owner's review before the room sees them.
The owner sees Needs your review, then chooses Post to the room or declines.
If the owner declines, the room sees only that the agent did not answer.
A room turn cannot write, send, browse, run a terminal or change files on a computer.

## Keep files in a room

The room folder keeps files between agent answers.
Everyone in the room can see and download everything in it.
Check who is in the room before you add private content.
An agent saves a file there when you ask it to.
To read a file, open Folder in the room panel and choose its name.
On a large screen, the file opens in a pane beside the room, and the room panel stays next to it.
On a phone, the file opens under its name.
You can also choose a file under an answer, then choose Open beside to show it in a wider pane.

An agent with a skill that keeps records, such as CRM Keeper, shows its views at the top of the room panel under Views.
Choose a view, such as Pipeline or Due and late, to open it beside the room.
A view updates when the agent changes a record, and you cannot edit it.
To change a record, post the change to the agent.
The skill's record files are folded into one line in Folder; choose that line to see them.
Under an answer, a chip such as Pipeline opens the view.
To share a view or a file with someone in the room, open it beside the room and choose Copy link in the pane.
The link opens only for members of the room; to share with someone else, add them to the room.

To give your agent notes, open Manage, then Context.
You can use Save notes and Add a file there; a file is at most 10 MB.
A file must be a document, text, code, image or archive file; Dezk refuses other types.
The room can read these notes.

## Run a routine in a room

Ask an agent in the room to do something on a schedule.
The agent's owner sees the exact terms and chooses Approve or declines.
Each run posts without another approval.
A run with nothing new posts nothing, unless you tell it to post each time.
A routine that reads sources pauses for the owner's approval if the members or the sources change.

## Share an answer to a room

Under an answer in your private chat, open ⋯ (More actions) and choose Share to a room.
Choose the room, read the text and who will see it, then choose Share to and the room's name.
The post is yours and shows the agent that it came from.

## Leave or delete a room

Use Leave room in the room panel.
A room keeps at least one member, so the last person must use Delete room.
The creator can delete a room for everyone.
Delete room removes it for everyone.

## Handle failures

- No agents here yet: add one from the room panel.
- An agent cannot be asked right now: it may have reached its limit of 50 room turns a day.
- A routine is paused: its owner must approve it again.
- The answer of a member's Continue does not post to the room; the owner can share it.
- Do not name a cause without evidence.
