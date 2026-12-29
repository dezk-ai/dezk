# ADR 0317: An Agent's Memory Learns Lasting Facts from the Member's Own Messages

- Status: Proposed on 2026-12-28; the product owner has not accepted it. The setting is off for each agent until a member turns it on
- Date: 2026-12-28
- Decision owners: Product owner, model and agent lane, security lane
- Issue: An internal issue
- Builds on: [ADR 0243](0243-agentic-loop-on-the-host.md) section 5, [ADR 0290](0290-conversation-compaction.md)
- Related: ADR 0254 (not in this repository)

## Scope

This record adds one way to write an agent's own note.
After some answers, the host reads the member's latest messages to that agent and saves the lasting facts in them.
The member sees each saved fact and can undo it.

This record does not change what an agent reads, the `memory` tool, the limits of a note or the retention of a conversation.
It does not write the profile, which all agents of the member share, or the shared note.

## Context

An agent keeps a lasting fact only when it calls the `memory` tool.
It often answers and does not call it, so a member says the same thing again in a later conversation.

Turns use the host notes of ADR 0243 section 5.
Each note is in the content service, encrypted with the member's key, with a date and a conversation for each entry.
The topic memory in `guest/hermes/memory_v2.py` is not used: only tests write its inbox, and a turn with host notes never reads its topics.
This record does not build on it and does not remove it.

A note is permanent, and the agent reads it in later turns.
So a text that reaches a note from a web page, a tool result or a connector can steer the agent for a long time.

## Decision

### 1. The member turns it on for one agent

Edit agent has the choice "Save lasting facts from my messages", with a short tooltip explaining it.
It is off by default.
The choice belongs to the member who uses the agent, because the notes are that member's.
So a person who gets a shared agent makes their own choice, and the owner of the agent cannot make it for them.
No model and no run effect can read or change the choice.

### 2. Only the member's own words are read

- Only a turn that the member started adds a message. The content service reads the stored origin of the turn. A routine, a job, a job report, an agent message, an agent reply and a room turn add nothing.
- The call gets the text of these messages, their dates, and the entries that the note and the profile already hold. It gets no answer, no tool result, no file, no web page and no connector content.
- The host leaves out fenced code, quoted lines, the text after the header of a forwarded message, and each message over 2,000 characters, which is most likely pasted text.
- The host leaves out a message that holds a secret or a threat pattern, by the checks of the `memory` tool.
- Each fact must name a message and quote it. The host keeps the fact only when the quote is in that message.

These are application guards, not a security boundary.
A member can paste a foreign text as if it were their own.
The host cannot always see that, so the member's view and the undo of section 5 stay necessary.

### 3. One call for a batch, after an answer

A call after each turn costs too much, and most messages hold no lasting fact.
So the host keeps the names of the waiting messages per conversation, up to 32 total across the member's conversations with that agent.
A batch is due when 4 messages wait in the current conversation, or when the oldest one in that conversation waited 12 hours.
The next turn that the member starts in that conversation then makes one call, after its finish is recorded as `completed`.
If a steering note turns that finish into `continuation_required`, the call is skipped.
An agent makes at most one call for each 4 messages in a conversation, and at most two more in a day per active conversation.
Other conversations' waiting messages stay queued.
With the setting off there is no call.

ADR 0290 (amendment of 2026-11-18) refused a run that no member message admits.
So the call is not a run of its own: it uses the grant, the model, the policy decision, the spend limits and the audit reservation of the turn that makes it, as the summary call does.
Its input is at most 4 messages of 2,000 characters and the note, and its output is at most 1,024 tokens.
It has no tools.
It ends after 45 seconds, and a turn with less than one minute left makes no call.

A batch is taken once.
A refused, failed or unclear call saves nothing and is not repeated, and the turn stays completed.
When `agent.memory.save` writes facts, the content service emits a conversation change notice so open pages refresh to show the saved facts.

An edition whose model route is decided for the content of one turn makes no call.

### 4. The facts go to the agent's own note

The content service adds each fact under the rules of the `memory` tool: no secret, no threat pattern, no repeat, and the limit of 2,200 characters.
It removes no entry to make room, so a full note gets no new fact.
A batch saves at most 5 facts of at most 200 characters.
Each entry starts with `[learned]`, as an entry from a room starts with `[room: name]`, and it has the date and the conversation of the turn that saved it.

Nothing is saved while the member shares the agent's note with a room.
The members of that room would else read what the member said in a private chat.

### 5. The member sees each save and can undo it

The turn that saved facts lists them under its answer, with one Undo.
Undo removes exactly these entries.
Undo leaves an entry that the agent changed or removed itself since then as it is, and the page says so.
The model has no action for the undo.
Member `/memory` and `/remember` reading host notes is handled in a companion PR on `main`.

### 6. Storage, deletion and replay

The choice and the names of the waiting messages are one record for each member and agent.
It is a `bot` note of a fixed identifier that names no agent, as the dates of a note are, so there is no migration.
It holds no message text.
A message that was deleted or expired while it waited is not read.
The list under the answer is a content row of kind `remembered` of its turn, so it expires with that turn.
Deletion of the agent removes the owner's choice and waiting-names record without needing the member's key.
On a shared agent, other recipients' choice and waiting-names records remain unused because the deleted agent takes no turns, and are deleted with their workspace notes.
Deletion of the member's notes deletes the choice, the waiting names and the entries.
Deletion or expiry of a conversation does not delete an entry that came from it, as for an entry of the `memory` tool.

The call is not a round.
It changes no request of the turn, so a replayed round builds the same request.

## Consequences

- An agent remembers preferences, corrections, decisions, names, dates and commitments that the agent itself did not save.
- A saved fact can be wrong, because a model writes it. The member sees it and can undo it.
- Each agent with the setting on costs up to one short call for each 4 messages in a conversation, on the agent's model.
- A failed call loses its batch.

## Alternatives

- **A call after each turn.** Refused: it is about eight times the calls for the same facts.
- **Only with compaction.** Refused: most conversations never reach the threshold, so their facts are lost.
- **A run after the conversation goes quiet.** Refused by ADR 0290: no member message admits it.
- **The topic memory of the guest.** Refused: no turn uses it.

## Open decisions for the product owner

1. Accept this record, and decide whether the setting is on for new agents.
2. Whether a preference goes to the profile, which all agents read.
3. Whether a fact that the agent wrote and the member confirmed ("yes, do that") counts as the member's words.
4. Whether a company administrator gets a switch for all members.
5. Whether deletion of a conversation also deletes the entries that came from it.

## Not in this slice

- Replacing an old entry that a new fact corrects; the agent does that with the `memory` tool.
- A steering note, and the message of a turn that did not complete.
- A list of all learned entries in one place.
