# ADR 0071: The Person's Time Zone

- Status: Accepted on 2026-10-23 by the product owner (status review)
- Date: 2026-09-17
- Decision owners: Product, control-plane, and runtime maintainers

## Status review — 2026-10-23

The product owner accepted this record because time zone handling is built as written.
[ADR 0042](0042-scheduled-turns.md) later added weekday calendar rules.

## Scope

This record gives the platform one source for a person's time zone and routes it to the three places that interpret time on their behalf: the clock the model is told, the reading of a due time with no offset, and the re-arming of a repeating schedule.
It resolves the timezone half of the ADR 0066 (not in this repository) recurring-work obligation.
It does not add calendar recurrence rules beyond whole-day intervals.

## Context

The product owner observed on 2026-09-17 that nothing in the system knows a person's time zone, so scheduled tasks cannot run at the time the person meant.
The runtime told the model the host's local zone and asserted it was the user's; the code said so in a comment left for exactly this change.
A due time with no offset was read as UTC.
A repeating schedule was a fixed number of seconds, so a daily reminder drifted by an hour across a daylight-saving change.
The page already rendered schedule times in the browser's zone, which hid the drift from the person who made the schedule while showing it to anyone who travelled.

The content session already carries per-login derived fields, re-read at every publication.
That is the seam a zone needs: signed, per login, refreshed each cycle, and visible to the content service, the bot effects, and schedule wakes without a new channel.

## Decision

### The browser reports, the person keeps

Each chat authorization carries the browser's IANA zone name.
A name the host's zone database knows is stored on the person; anything else changes nothing, and an unknown zone never fails an authorization.
The Account drawer shows the stored zone and says where it came from.

### The zone travels with the login

The signed content session names the person's zone when one is known and omits the field otherwise.
A consumer accepts the field as optional.
Because the publisher refreshes every eligibility each cycle, a changed zone lands under a later eligibility revision and never conflicts with an earlier publication.
A schedule's login-less eligibility carries the zone the same way, so a wake sees it.

### Three uses, one fallback

The clock the model is told names the person's zone and the current time in it, and asks for due times with an explicit offset.
A due time with no offset is read in the person's zone.
A repeating schedule keeps the zone it was proposed in; an interval of whole days re-arms at the same local time in that zone, so it survives a daylight-saving change, while any other interval remains a fixed number of seconds.
Without a known zone all three fall back to what they did before: the host's zone for the clock, UTC for a naive time, seconds for a repeat.

### The Calendar connector's day is the person's day

Dezk Enterprise covers this part; it is not in this repository.

### The page shows the schedule's zone

A schedule's list entry names its zone, and the page renders its time in that zone, labelling it when it differs from the browser's, so the person sees the hour it will fire at.

## Consequences

- "Tomorrow at 9" becomes 9 in the person's zone once their browser has connected to chat at least once.
- A daily or weekly reminder keeps its hour across daylight-saving changes.
- A person who moves zones sees their older schedules labelled with the zone they were made in; they can cancel and re-ask.
- A wrong browser zone yields a wrong hour, not an error; an explicit setting on the Account drawer is the natural next step if that happens in practice.

## Rejected defaults

- A tenant-wide zone: refused; members of one company sit in several zones.
- Carrying the zone in the bot dispatch grant: refused; the grant is a closed binding and the session behind its digest already reaches every consumer.
- Storing due times as local wall-clock strings: refused; the epoch stays the stored value and the zone sits beside it, so the wake ticker needs no zone arithmetic.
- Cron expressions: deferred; whole-day intervals cover daily and weekly reminders, which are the common recurring work.

## Required behavioral tests

1. A known zone in the authorization body is kept on the person and shown; an unknown or missing one changes nothing; any other body field is refused.
2. The content session names the zone only when known, and a change lands under a later eligibility revision.
3. The model's clock names the session's zone and the local time in it, and falls back to the host's zone without one.
4. A naive due time is read in the owner's zone, else UTC; an explicit offset is never re-read.
5. A daily or weekly repeat re-arms at the same local hour across a daylight-saving change, skipping missed periods; a sub-day interval stays fixed seconds.
6. A schedule proposed under a session with a zone stores and lists it; an older store gains the column on open.
7. Dezk Enterprise covers this part; it is not in this repository.

## Acceptance

On a test install, a member whose browser is in a non-UTC zone asks for a reminder "tomorrow at 9", the schedule lists at 09:00 in that zone, and the wake fires at that hour.

## Clock location in model context — 2026-10-19

The v2 broker receives the trusted clock through the ADR 0024 `host_clock` context field.
It places the clock in its final host runtime notice instead of the static system prefix.
The source, first reading per turn, published session zone, and fallback rules above are unchanged.
The legacy model context keeps the clock in its instructions.
No schedule interpretation or recurrence rule changes.
