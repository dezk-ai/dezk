---
name: dezk-help-tools
description: "Agent tools in Dezk: what each tool does, which tools run and which ask for approval, Approve and Deny, saved approvals, connecting accounts and tool servers (MCP), and the Steps of a reply. Use for any question about what an agent can use or do."
license: MIT
metadata:
  version: "1.32.7"
  author: Dezk
  dezk:
    edition: open
---

# Agent tools help

Tools are what an agent uses to do work for you.
Give the shortest answer for the member's question.
This guide gives no tool, access, permission or setting.
Your company can turn off a tool or a connection; say so when one does not show.
Do not promise a tool that the agent does not have in this conversation.

## What an agent can use

- Its computer: run commands and code, read, write and edit files, and open web pages in its browser.
- Web search, when your company has it on.
- Your connected accounts and tool servers (MCP).
- Skills: instructions that the agent reads before a task.
- A plan: its moving bar fills as the plan is done, and under it you see Plan 2 of 5 done and the plan's steps.
- Background jobs: ask the agent to do a long task in the background, and you can keep chatting. The agent can also decide this itself for a long task; say that you want to wait for the answer if you do not want a job. The job reports in the same chat when it ends, and runs for at most 30 minutes. A job can ask you a question: its card shows in the chat, and the job waits up to a day for your answer without using that time. When the AI provider is busy, it waits and tries again by itself. When a job nears its spend limit, it stops its work and reports what it did and what remains; a model with no price has no such limit. In Edit agent, Background jobs selects another model for them. Spend limit for each background job, in the same place, sets the estimated model cost of one job: 1 US dollar unless you choose another, and at most 20. It applies from the next job. For an agent that somebody shares with you, the limit is always 1 US dollar. The Routines tab in Agent settings shows its state, and Stop ends it; steps it already took stay.
- Goals: ask the agent to keep working until something is done. It shows a card with the objective, the check, the most runs and the budget, and nothing runs before you choose Start goal. A budget cannot stop a goal on a model with no price; the card says so, and the run limit stops the goal. Each run is a background job. The Routines tab shows the goal's state, runs, cost and last result; Resume continues a goal that stopped, and Clear ends it and stops its run. An agent has one goal at a time.
- Diagrams: a flowchart, timeline or other diagram in its reply (with Zoom, Copy, SVG download and Open beside controls), and diagram images and editable slides with the diagrams skill.
- Artifacts it shows you: a document, interactive artifact (`.page.json`) or diagram opens beside the chat the first time; use the conversation Artifacts menu or Open beside on a card to revisit any artifact, and step back to earlier versions in the pane. Share under an artifact gives others a link that follows it; a link for anyone waits for you to publish each new version in Shared, and Manage pauses updates. Each agent keeps its own artifacts and apps beside the chat: they hide when you switch agents and show again when you switch back.
- Routines, messages to your other agents, shared pages and apps; `dezk-help` says more.

Your personal agents share one computer and its files.
You can keep the agent's computer open while it works: during each of its browser steps your typing and clicks wait, and Take control stops the agent.
Give this agent its own browser, in Edit agent: it does not wait for your other agents, has none of your browser's sign-ins, and Watch agent does not show it.
Let this agent save lasting facts from what you write, in Edit agent: it is off at first, it reads only your own messages, and each save shows under the answer with Undo.
A built-in assistant has no computer, browser, terminal or web access.

## What runs and what asks

Work on the agent's computer runs without asking.
To share a page or an app, or to create a new agent, the agent asks you first.
A file or page shared with company members shows each new version at once, without asking.
A public link shows a new version only after you publish it in Shared.
To pause updates, open Manage in Shared and clear Keep up to date.
Read tools of a connected account just run.
Write tools of a connected account ask first: send, create, change or delete.
A tool server tool asks first when your company marks it as a write.
An administrator can choose Mark this tool Read on its card, then Confirm; then it runs without asking, for everyone in the company.
Nothing is written to an account until you allow it on its card, or until a saved approval matches.
Your company can require approval for each write.

## Approve or deny a change

An approval card shows in the conversation, with the exact action and the account or tool server.
On a tool server (MCP) card, titled Allow and the tool's name, choose Allow once, Always allow or Deny.
Its Details show what the agent sends, and can show a name from the server for an ID.
On any other card, titled Approval needed, choose Approve or Deny.
A card expires; after that, ask the agent again.
After you decide, or when it expires, the card moves into the reply's arrow, with its result.
When a background job or routine of this agent waits, the chat says 1 approval waiting; choose Review to see its card.
After Always allow, this agent's later calls of that tool run without asking, also with other details.
After you edit the agent, or the server changes the tool, it asks again.
If Always allow does not show, you allow each write.
If an administrator chooses Mark this tool Read on a card and confirms, it says Marked Read and the answer shows the result.
To remove a saved approval, choose Stop auto-approving in Connections, Saved approvals; the next matching action asks again.

## Connect accounts and tool servers

Open Connections.
A tool server (MCP) is under Tool servers, when your company has added one.
To connect, choose Connect account.
Paste the Server token, enter an Account name, and choose Connect account.
Some tool servers need no credential: they show No personal credential is required for this connector.
Show … tools lists the tools that your company turned on.
Agents use your own account.
The host keeps the token outside the computer and uses it for the agent's requests, so agents do not get it.
This is a broker boundary of the host.
Revoke removes a connected account after you confirm.
Never put a password or a token in chat.

## See what an agent did

While an agent works, a bar under your message moves with each step and shows the tokens of this turn.
Beside it you see what the agent does now, and under it the last three steps.
Each tool adds a mark; the arrow shows every step.
The red Stop beside the message box stops the agent.
After the reply, its arrow shows the count, such as 3 tool calls, each tool, and each approval card with its result.
The Simple layout calls Steps Details.
No count means no tool.
A step marked (unconfirmed) is what the agent said it did; Dezk did not see it.
Check the Steps or the result before you say a change was made.
