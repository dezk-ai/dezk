# ADR 0204: Member search of their own conversations

- Status: Accepted on 2026-10-24 by the product owner (status review)
- Date: 2026-10-21
- Decision owners: Product owner
- Issue: An internal issue. Related: An internal issue (`/search`) and ADR 0202.
- Product request: the product owner asked for this work on 2026-10-21.
- Proposed amendment: 2026-12-28, a match on words, not accepted yet (last section)
- Builds on: ADR 0021 (encrypted content), ADR 0106 (member conversation list), ADR 0198 (PostgreSQL service stores), and ADR 0202 (chat commands and conversation rename).

## Status review — 2026-10-24

The product owner accepted this record because the owner-bound `conversation_search` chat action with `private_chat`, the scan in the content service with a read snapshot, the limits and budgets, the cursor, the rail results, and `/search` are built.
The text limits and the context selection are application guards.
The open decision on rooms names an internal issue, which is closed; defers rooms.
An internal change moves the conversation store to PostgreSQL, so the SQLite measurements and the WAL read snapshot (`read_snapshot` in `workspaces/conversations.py`) will change.

## Scope

This record lets a signed-in member search the text of their own conversations and open a result.
It adds an owner-bound chat action `conversation_search`, a search in the content service under the owner's key, results under the search box of the conversation list, and `/search <text>`.
It completes the `/search` row of ADR 0202, which deferred it to an internal issue.

This record does not cover these items.

- It does not search rooms, also rooms that the member is in. That is a later decision.
- It does not search retired contexts. ADR 0106 (2026-09-30) keeps them out of the member's page.
- It does not search attachments, file contents, tool records, or sources.
- It does not add an index, a clear copy, or a new store.
- It does not change the model's conversation-history search of ADR 0081 (amendment of 2026-09-22).
- It does not publish a security guarantee.

## Context

A member had no search.

The content service keeps each content record encrypted with AES-GCM under the owner's conversation key.
The additional data of each record names the tenant, the subject, the conversation, the message, the kind, and the sequence.
The host keeps no clear text at rest.
A title that the owner chooses is a content record of kind `title` (ADR 0202).

The member's page opens only the member's current context of each bot (ADR 0106, 2026-09-30).
A reset retires the earlier context, and the member's page does not read it.
Retention deletes an old turn together with its content rows.

The model's conversation-history search already scans the owner's conversations under the owner's key with a turn budget.
There is no index.

PostgreSQL is planned for the service stores (ADR 0198).

## Decision

### What the search reads

The search reads only the signed-in member's own current private contexts.
These are the contexts that the member's conversation list shows: one for each bot that the member owns or that another member shares with them.
A conversation of a deleted bot or of a share that ended is not read.
A retired context, a room record, another member's conversation, and another company's store are never read.
The content service selects the contexts from the owner of the login.
The request cannot name a conversation, a member, a company, or a list.

The search finds text in these places.

- The member's message text.
- The bot's answer text, as the page shows it: the answer ends where its next-steps block starts.
- The title that the owner stored. The default title is the first message, and the search reads it as a message.

The search does not read attachments, file contents, tool records, sources, or skill drafts.

### Where the search runs

The search runs in the content service on demand, under the owner's key.
The service authorizes each conversation as a `history` read, as the conversation list does.
It resolves the owner's key one time for each request.
Clear text exists only in the content service process during the request.
The service writes nothing: no index, no clear copy, and no row.

The service reads the conversations in a stable order: the newest context first.
In each conversation it reads the turns newest first, in batches of 100 turns.
Each batch is one query for the turn identifiers and one query for their encrypted rows.
The read uses a read-only snapshot that does not take the write lock, so a long search does not stop other writers of the company.

The match is a case-folded substring match on the text with its white space collapsed.
Each turn gives a maximum of one result: the member's text first, then the bot's text.

### Limits

- The search text has 2 to 200 characters after its white space is collapsed.
- The text has only printable characters. Control, format, surrogate, private-use, and unassigned characters are refused.
- The input has a maximum of 4,096 characters before it is collapsed.
- One request gives a maximum of 20 results.
- One request also stops before its answer can pass 64 KiB, when its text is escaped in JSON. Thus text with many symbols can give fewer results for each page.
- One request reads a maximum of 2,000 turns and runs for a maximum of 2 seconds.
- A snippet has approximately 240 characters around the first match, with an ellipsis where it is cut.

The page, the edge, the gateway, and the content service check the text limits.

### Pagination

The answer is exactly `results` and `cursor`.
`cursor` is null when the search read all the turns.
Otherwise it names the exact place where the next request continues: `<conversation>:<turn position>`.
A position of 0 means that the named conversation is complete.
The request is exactly `query`, or `query` and `cursor`.
A cursor that names a conversation that the member cannot search now is not found.
The search stops at 20 results, at the turn budget, or at the time budget.
Thus a page can have fewer than 20 results and also a cursor.

### Results

Each result has exactly these fields.

- `conversation`: the conversation identifier.
- `message` and `turn`: the matching turn and its position, or null for a title match.
- `part`: `title`, `you`, or `bot`.
- `snippet` and `match`: the bounded snippet, and the offset and length of the match in it.
- `title` and `renamed`: the conversation title, as the conversation list shows it.
- `at`: when the member sent the turn, in whole seconds, or the latest activity of the conversation for a title match.
- `bot` and `bot_name`: the bot of the conversation and its current name.

The snippet comes only from the owner's own content, and it goes only to the owner through the authenticated edge.

### Audit

A member's own search has no audit record.
The search reads only the member's own content and gives it only to the member.
The member's other reads of their own content, such as history and the conversation list, also have no audit record.
No accepted record requires an audit record for an owner's read of their own content.
Dezk Enterprise covers this part; it is not in this repository.

### Chat action

The chat edge has the action `conversation_search` with the `private_chat` capability.
Its body is exactly `{query}` or `{query, cursor}`.
The edge and the gateway check the limits and the cursor shape before the content service.
The edge answers a refused value, or a cursor for a conversation that the member cannot search, as not found.
The content service answers with a maximum of 64 KiB, as other owner reads do.

### Page

The search box at the top of the conversation list (the "Search bots and rooms" box of the rail) still filters the bots.
Enter in the box, or the row "Search conversations for" under the bots, searches the member's conversations.
The results show under the box, with the title, the name of the bot, the date, the part that matched, and the snippet with the match marked.
The mark is bold and underlined, so it does not depend on colour.
"No conversations match." shows when nothing matches.
When a page has a cursor, "Show more results" (or "Search older messages" when nothing matched yet) reads the next page.
A polite status tells a screen reader the number of matches.
Clear (×) or Escape in the box removes the results.
A result opens its conversation, as the row of the bot in the list does.
The page then loads older history pages until it shows the matching turn.
It scrolls to the turn, marks it for some seconds, and moves the focus to it.
On a phone and in the Focus layout the list is a sheet: `/search` opens it, and a result closes it.
Amendment of 2026-11-03: the owner retired the Focus layout (an internal issue); on a wide screen the list is a sheet only in the split layout.
Each control on a phone is a minimum of 44 px high.

### `/search`

`/search <text>` calls the same function as the search box, with the remaining text.
It shows the Bots view of the list, puts the text in the box, and shows the same results.
`/search` with no text keeps the text and shows "Type /search and the words to find."
`/search` with text outside the limits shows the plain reason and searches nothing.
`/help` lists `/search`.
The rules of ADR 0202 apply: a proposed next step, Retry, a queued message, a restored draft, and text from the server never run `/search`.

### Claim discipline

The text limits in the page, the edge, the gateway, and the content service are application guards.
The selection of the owner's own contexts in the content service is an application guard.
The encryption of the content uses the existing conversation key handling, unchanged.
This record adds no boundary.

## Consequences

A member finds their own words and the bot's answers and opens the conversation at the match.
The host keeps no new copy of conversation text, and the encryption and tenancy rules do not change.
The search reads a long history in pages of a maximum of 2,000 turns, so a search for a rare phrase can need more than one page.

Measured on 2026-10-21 on the development host, with SQLite, for one member with 200 conversations of 50 turns (10,000 turns):

| Content | Search | Time | Queries | Key resolves |
| --- | --- | --- | --- | --- |
| 4 answer chunks of approximately 500 characters each | A phrase that is not there, no budget | 355 ms | 1,200 | 1 |
| 20 answer chunks of approximately 650 characters each (228 MB store) | A phrase that is not there, no budget | 1.5 s | 1,200 | 1 |
| The two sets above | A phrase that is not there, default budget (2,000 turns) | 70 ms and 300 ms | 240 | 1 |
| The two sets above | A common word (20 results) | 2 ms to 6 ms | 11 | 1 |

The query count is approximately 6 for each conversation: the snapshot start and end, the conversation record, the title record, the turn batch, and the content batch.
It does not change with the number of turns in a batch.
With PostgreSQL each query is a round trip, so the budget keeps a page at approximately 240 queries or fewer.
The queries use only standard SQL on the existing primary keys and the existing `conversation_order` unique key.
They use no feature that only SQLite has.

## Rejected defaults

- An index on the host, for example SQLite FTS5 for each member or each company. It keeps a clear or tokenized copy of the text at rest on the host. That breaks the rule that the host keeps no clear text, and FTS5 has no PostgreSQL equivalent with the same behavior.
- An encrypted index for each owner. A useful encrypted index needs a clear token list in memory for each search, or a searchable encryption scheme. It adds a second copy of the content that must follow rename, reset, retention, and deletion. The measured scan is sufficiently fast for the expected histories, so the index adds risk and no necessary function.
- A search of retired contexts. The member's page cannot open them (ADR 0106), so a result could not open. The change also makes the member's reads wider without a product decision.
- An audit record for each search. See "Audit".
- A search by a model or by the skill hub. The search is a plain text match in the content service.

## Open implementation decisions

- Whether the search includes the rooms that the member is in. The product owner decides later.
- Whether retired contexts become readable and searchable for their owner. That needs a change to ADR 0106.
- Whether a later version searches the names of attachments.
- A visible mark of the matching words in the opened turn. Version 1 marks the full turn.

## Required behavioral tests

1. The owner finds a phrase from their own message, from the bot's answer, and from a title that they chose, folded for case, newest turn first, with a bounded snippet.
2. A phrase that is only in another member's conversation gives no result, also when the store of another company has the same member identifier and phrase.
3. The search does not read a retired context, a room record, or the conversation of a deleted bot.
4. The search does not find an expired turn.
5. The search writes no row, and the phrase is not in clear text in the store files after a search.
6. The service resolves the key one time for each request, and a refused authorization or key stops the search.
7. The search refuses text outside the limits and a malformed or foreign cursor.
8. Pages continue at the exact place where the last page stopped after a full page, a turn budget, and a time budget, with no repeat and no gap.
9. The edge action needs `private_chat`, has a closed body, and writes no audit record.
10. The page shows the results under the list search, shows "No conversations match." when nothing matches, loads more results from the cursor, and opens a result at its turn after it loads an older page.
11. `/search <text>` gives the same results; `/search` alone and short text show a plain message; `/help` lists it; Retry of a turn whose text is `/search` sends the text.
12. On a phone, `/search` opens the list sheet, targets are a minimum of 44 px, there is no sideways scroll, and a result closes the sheet.
13. The results operate with the keyboard and a screen reader, and the text keeps a contrast of 4.5:1 or more in each of the six colour schemes.

## Proposed amendment — 2026-12-28: a match on words

This amendment is Proposed. The product owner has not accepted it.

### Why

Both searches found only one unbroken piece of text.
A search for `acme contract renewal` did not find "the renewal of the contract with Acme".
The agent's search also returned the newest matches and not the best ones, gave no date, and could not open a match.

### The match

It replaces the case-folded substring match, for the member's search and for the agent's `conversation_history.search`.
One module, `workspaces/search_words.py`, holds it for both.

- A text matches when it holds all the words of the search, in any order.
- One text is one message, one answer, or one title. The words of one match do not come from two texts.
- Case and accents do not count, in the search and in the text.
- Text in double quotes matches only as written together. Typographic quotes operate the same.
- A word can match inside a longer word.
- A word of one letter only narrows the search. It must start a word of the text, and the page does not mark it. If a search has only such words, they are the search. A two-character word (for example `AI` or `Q3`) must also start a word of the text, and it is marked and centered.
- A sign around a word does not count.

### The member's search

The order, the limits, the budgets, and the cursor do not change: the newest turn is first.
Each result has one more field, `matches`: the offset and length of each matching word in the snippet, in order.
`match` stays, and it is the first of them.
The offsets count Unicode characters. The page counts the same way, so an emoji before a match does not move the mark.
The snippet shows the place where the words are closest. No more than 60 characters come before it, so a phone shows it.

### The agent's search

The budget of turns and the choice of conversations do not change.
The search stopped at the first matches. Now it reads on inside that budget, ranks the matches, and returns the best.
It stops early only when no older text can be better.
Whole words are before parts of words, words that are close together are before words that are apart, and then the newest is first.
If no text has all the words, the search returns the texts with some of them. A rare word counts more than a common one, and the answer says `some words`.
Each match has the date of its turn in UTC.
The message that the agent answers now is not a match of its own search.

`conversation_history.read` opens the turn of a match.
It gives the message and the answer in parts of 4,000 characters, the work log entry, and the identifiers of the turns before and after.
The model names the conversation and the turn, so the content service checks them again, as an application guard.
The turn must be in a conversation of the same owner with the same agent, and not in one that a held read closed.
Any other turn is "not found", with no reason.
A failed or unfinished answer stays with the host, as in the search.
An agent that has the search also has the read, also when its stored tool list names only the search.

### What does not change

There is no index, no clear copy, and no new row. The rejected defaults stay rejected.
The match and the rank are a pure function of the search and the stored text.

Measured on 2026-12-28 on a development computer with PostgreSQL, for 1,000 turns with 3 million characters: 0.1 s to read the turns and 0.1 s to 0.25 s to match them.

### Changed behavioral tests

Test 1 also covers words in any order, accents, quotes, and several marks.
Test 10 also covers several marks after an emoji, and offsets that are not valid.
