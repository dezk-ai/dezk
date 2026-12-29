# ADR 0106: Member Conversation List

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-09-25
- Decision owners: Product, runtime and security maintainers
- Builds on: [ADR 0052](0052-multiple-bots-per-owner.md) for bots, ADR 0065 (not in this repository) for the tenant listing it does not change, and ADR 0084 (not in this repository) for the clients that use it

In the open edition each audit reservation and outcome that this record names goes to the null audit sink, which keeps no record ([docs/editions.md](../editions.md), decision 5).

## Status review — 2026-10-24

The product owner accepted this record because the conversation list, `active`, `ensure`, paging, and rename are built.
The 2026-09-30 amendment lists the current conversation even when it is empty.
Entries also carry `renamed`.
An internal change moves the content store.

## Past conversations — 2026-11-03

The product owner decided on 2026-11-03 that a member can reopen a conversation that New chat replaced.
This amendment changes the 2026-09-30 rule that retired contexts leave the member's page.
The `past_conversations` action lists the owner's earlier conversations with one bot, newest first, with titles.
It reads each one under the owner's history authorization and the owner's key, as the `conversations` action reads the current one.
It does not list the current context, an empty context, a room turn's record, or another member's conversation.
It pages with an opaque cursor that it returns.
The `reopen_conversation` action makes one of those conversations the bot's current context again.
The context it replaces stays the owner's record and appears among the past conversations.
Pending routines and the bot's selected skills move to the reopened context, as a reset moves them.
The audit records each reopen with the conversation identifier and never the title.
Retention, ownership and tenant standing do not change.
Search (ADR 0204) still reads only current contexts.
Every past conversation can be reopened, not only a named one; the owner can narrow this later.

## One current chat per bot — 2026-09-30

The server now selects one current conversation for each owner and bot.
The `conversations` action returns only those current contexts, including a newly created empty context.
The old member-facing history list, paging, titles for retired chats, and browser pointer fallback no longer select chat.
The `active` action returns owner-scoped bot and current-conversation identifiers without decrypting history.
The `ensure` action returns an existing current context or atomically creates the first one for that bot.
An open client uses that lightweight action to follow a reset made by another client.
An explicit link to a retired context opens the bot's current context instead.
Dezk Enterprise covers this part; it is not in this repository.
This amendment supersedes the conflicting member history-list behavior below.
Pending routines move to the new context on reset while their timing and identity remain stable.
It does not change transcript ownership.

## Conversation rename — 2026-10-21

ADR 0202, section "Conversation rename — 2026-10-21", adds a title that the owner stores for a conversation.
Each `conversations` entry now also has `renamed`.
`title` is the owner's title when one is stored, and the first-message title otherwise.
This changes the Scope line below that says the record does not add renaming.

## Member search — 2026-10-21

ADR 0204 adds a search of the member's own current contexts, which this list shows.
The search box of the list starts it, and a result opens its conversation as the list does.
The search does not read retired contexts.
This changes the Scope line below that says the record does not add search.

## Cross-session convergence and paging — 2026-09-28

The same signed-in member saw different active conversations in two clients because each client preferred its own saved pointer.
The synthetic member also had more than 7,000 saved conversations while the page exposed only the newest 50.
With no explicit conversation link, the page opens the newest conversation in the server list, including when this browser remembers an older one.
Choosing a bot opens that bot's newest server-listed conversation before a browser-local pointer.
An explicit conversation link remains authoritative and is still checked by the chat edge.
The browser-local pointer is a recovery fallback only when the server successfully returns an empty list.
If the list is temporarily unavailable during login publication or restart, the root page waits and retries before it opens or creates a conversation.
An explicit conversation link can still open while the list is unavailable.
The `conversations` action accepts `{}`, `{"before": "<conversation UUID>"}`, `{"bot": "<bot UUID>"}`, or both fields and returns the same array of up to 50 entries.
The bot filter includes only this member's conversations bound to that bot, including default-bot conversations created without an explicit bot identifier.
The selected bot's rail and initial bot choice use that filtered list, so another busy bot cannot hide its chats.
`before` names the last conversation in the previous page and must belong to the authenticated member.
The content service pages by the last turn's durable row order, so a newly active conversation does not shift the next page.
An invalid or foreign cursor fails closed and reveals no other member's conversation.
The page offers Load older chats when a full page is returned and preserves earlier loaded rows when a newer page refreshes.
The list remains a discovery application guard; a listed identifier never authorizes a history read.
This amendment does not combine different memberships, merge bot contexts, or change encrypted conversation ownership.

Required behavioral checks add same-member cross-client root and bot selection, paging across more than 50 conversations, a foreign cursor refusal, and direct reopening of an older linked conversation.

## Last bot on refresh and sign-in — 2026-10-16

The browser remembers the last bot whose conversation it successfully opens.
The preference uses the existing opaque membership scope from `/chat/authorize`.
It stores one bot identifier and no conversation text or authority.
It persists across refresh and sign-in in the same browser.
It does not synchronize a bot choice across devices.
An explicit conversation link takes priority.
Without a link, an available remembered bot takes priority over another bot's newer activity.
This amends the cross-session rule above only for the initial bot choice.
The server still selects the current conversation for that bot.
The client reads the bot-filtered list when the general list does not contain it.
It uses `ensure` for that bot only after the server confirms no current context.
A missing, suspended, or malformed saved bot falls back to the existing server selection.
An unavailable bot list is retried before a remembered choice is replaced.
Missing membership scope or unavailable browser storage keeps the existing default behavior.
The saved identifier is a display preference and never authorizes a read.

Tests cover refresh, sign-in return, membership isolation, unavailable bots, explicit links, filtered lookup, publication delay, and unavailable storage.

## Unsent text on refresh — 2026-12-28 (Proposed)

This amendment is Proposed. Only the product owner accepts it.

The page keeps the unsent text of each conversation in the tab's session storage, so a refresh does not lose it.
The key holds the membership scope from `/chat/authorize` and the conversation. The value holds the text, whether dictation wrote it, and, for an unconfirmed send, the client request identifier so a reload neither sends it twice nor drops it.
Without a membership scope the page stores nothing.
The page does not put the text in `localStorage`, and it does not send the text to the server before Send.
The browser can write session storage to its own disk to restore a tab, and a duplicated tab gets a copy. The page cannot prevent either.
The page removes it when the message is accepted, when the member empties the field, and at sign-out or an ended session.
When a tab gets another membership scope, it removes the text of each other scope before it opens a conversation.
Attached files and the text of a room post are not kept.

Tests cover refresh, separate conversations, an accepted message, membership isolation, an ended session, and a missing scope.

## Scope

This record lets a member's own page list that member's conversations from the server.
It selects the chat action, what each entry carries, how titles are read, and how the page opens a conversation with it.
It does not add search, renaming, deletion, archiving, sharing, or any listing of another member's conversations.
It does not change what any read authorizes.

## Context

The server kept no member-facing list of conversations.
Each browser remembered only the conversation it last had open, in its own storage.
A second device, a private window or cleared site data therefore opened a new empty conversation, and the member's earlier chats looked lost.
A browser shared by two accounts reopened the other account's conversation, which the edge rightly answers as not found (2026-09-25).
The content store already records, per subject, each conversation's turns in order, its bot, and content-free activity rows with times.

## Decision

### Action

The chat edge offers `conversations` under the `private_chat` capability.
The session cookie names the member; the body may contain only the optional `before` and `bot` fields specified in the 2026-09-28 amendment.
The content service answers with the caller's up to 50 newest conversations that have at least one turn.
An empty conversation is not listed.

### Entries

Each entry is exactly `{conversation, bot, turns, updated, title}`.
`bot` is the conversation's bot, or the owner's default bot for one created without a choice.
`updated` is the time of the conversation's latest `tenant_activity` row, in whole seconds, or null.
`title` is the first user message with whitespace collapsed, cut to 80 characters.

### Reading titles

Each listed conversation is authorized as a `history` read of that conversation.
The owner's key is resolved once per list, not once per conversation.
A refused read fails the whole list rather than returning an untitled entry.
The title is the member's own text returned to the member through the authenticated edge.

### Opening

With no link, the page opens the member's newest listed conversation instead of creating one.
Choosing a bot opens that bot's newest listed conversation.
A saved conversation is used only when the server successfully returns an empty list.
The rail shows the current bot's listed conversations, and choosing one opens it.
The browser's saved pointers stay per member, under the opaque scope `/chat/authorize` returns.

### Claims

The list is an application read behind the existing edge and content-service authorization.
It is not a new boundary.
Listing a conversation grants nothing; opening one is authorized as before.

## Consequences

Every device shows the same chats for one member.
A new device opens the member's latest conversation.
The member can load conversations beyond the newest 50 in bounded pages.

## Rejected defaults

- Titles from the model: they would add a model call and a second copy of content.
- Keeping the list only in browser storage: it cannot follow the member across devices.
- Listing empty conversations: every visit that created one would fill the list with blanks.

## Open implementation decisions

Search and renaming are deferred.
The page refreshes the list after authorization and after each sent message.

## Required behavioral tests

1. The store lists only the owner's conversations with a turn, newest first, with bounded titles.
2. One list resolves the owner's key once.
3. A refused read or an invalid limit fails the list.
4. The edge accepts only the closed optional cursor and bot fields and refuses a login without chat access.
5. A new device opens the newest listed conversation and lists the others.
6. A stale saved pointer never displaces the newest listed conversation.

## Where was I — amendment of 2026-12-28

Status: Proposed. The product owner has not accepted this amendment.

### The problem

An agent has one long chat with its member.
Routines, background jobs, goals and other agents add turns to it while the member is away.
A member who comes back must read upwards to find what happened and what waits for them.

### Decision of the amendment

1. After an absence, one line at the end of the chat says what waits for the member, what was done, and what they asked last.
   Waiting are an open question, an approval, a failed or paused run, a failed job, and a goal or a routine that needs the member.
2. The line uses only facts that the page already reads: the turns, the agent's jobs, goal and routines, and the waiting approvals.
   It makes no model call. It adds no chat action and no record on the host.
3. The page keeps one time for each conversation: the member's last input while that conversation was open.
   It keeps it in the browser, under the same opaque membership scope as the last bot.
   It holds no text, it grants nothing, and sign-out removes it.
   No existing signal has this time. An alert has a read time of its own, the acknowledgement of a failed run is an administrator's, and the session activity names no conversation.
4. The member's own last message also proves that they were there, on any device.
   The later of the two times starts the catch-up.
   After a sign-out, and on another device, only the message counts, so the line can repeat something that the member saw.
5. The line shows after an absence of one hour or more, and only when something happened.
   A meeting or a break is shorter, and the date line between turns already shows a gap of 15 minutes.
   A shorter time would bring the line back during one working session.
   A routine run with nothing to report is no news. The answer to the last message is at the end of the chat, so it brings no line by itself.
6. The line keeps one height and lies over the end of the list, which gets the same room. It moves no text.
   Each item opens its turn, or the Routines section, which also holds the jobs and the goal.
   Dismiss, a new message, or another conversation ends the line.
7. `/recap` shows the same line on demand ([ADR 0202](0202-chat-commands-and-personal-skills.md)).

### No sentence from a model

A short sentence from a model, only when the member asks for it, was part of the request.
This record rejected titles from the model because of the added call and the second copy of content.
A sentence that is asked for and never stored would respect both reasons.
It is not built, because the platform has no path for it:

- The summary call of [ADR 0290](0290-conversation-compaction.md) runs only inside an admitted turn.
  The grant, the model policy, the audit record and the cost record are of that turn, and one admitted message has at most one summary call.
- The text of a model call reaches the page only as stored content of a turn.
  So the sentence would be stored, and the conversation would get one more turn.

The product owner can choose one of these:

- A hidden run whose text the host deletes after the member reads it.
- A new class of model call outside a turn, with its own grant, key reason, audit record and cost record.
- No such sentence. This amendment proposes this one.

### Open decisions of the amendment

- Whether one hour is the right absence.
- Whether the time moves to the host, so that it follows the member across devices and sign-outs. That needs a stored record and a chat action.
- The line is in English, as the rest of the page. Only the quoted message is in the member's own language.

A browser test covers the line, its items, the dismissal, a reload soon after, and `/recap`.
