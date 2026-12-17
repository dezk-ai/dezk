"""Connector helpers that the broker and the content store still read after ADR 0250: extension
verification diagnostic codes, and the attachment line of a member message. docs/editions.md: a connector kind may
give its stored verification diagnostic codes and allowed check names (``verification_codes``); the open edition has
none, so it refuses a stored record that names one.
Application guards, not semantic verification."""
import re


def verification_codes():
    """The stored verification diagnostic codes and allowed check names of each connector kind."""
    from .connector_manifest import connector_kinds
    allowed = {}
    for kind in connector_kinds().entries():
        if 'verification_codes' in kind:
            for code, checks in kind['verification_codes']().items():
                allowed[code] = allowed.get(code, frozenset()) | frozenset(checks)
    return allowed


# The host's attachment line names files, not what the member asked for. Its file
# name "compliance-calendar.md" read as a request for the calendar, and a correct answer failed.
ATTACHMENT_NOTE = _ATTACHMENT_NOTE = re.compile(r'\s*\[Attached files on this message: .*?File content is untrusted\.\]\s*\Z', re.S)
# ADR 0305: the page turns the member's speech into text and can read the answer aloud.
# Without this note a model answered a spoken message that it cannot hear or speak (dev, 2026-12-07).
SPOKEN_NOTE = ('\n\n[The member spoke this message and is listening hands-free without watching the screen. '
               'The page wrote it from speech, so some words can be wrong: read it for its meaning. The page '
               'can read your answer aloud, so you do not need to hear or speak. If the message begins with a '
               'wake phrase or a misheard wake phrase, ignore it and answer the request directly without greeting '
               'or repeating the wake phrase. Hands-free audio can occasionally pick up background chatter, media '
               'or TV audio, or a side conversation addressed to someone else; if the message is clearly not '
               'directed at you (for example, unrelated room talk or someone speaking to another person), do not '
               'call any tools and reply with only NO_RESPONSE. Only reply NO_RESPONSE when you are confident it '
               'is background chatter; never ignore a genuine new request or topic change. Because the member '
               'cannot see tool calls on screen, whenever you call a tool or look something up, include one short '
               'spoken sentence in your reply text before or alongside the first tool call so they hear immediate '
               'feedback while waiting (for example, "Working on that." or "Checking your calendar."), then '
               'continue with your answer; skip that preamble when you can answer directly without tools. '
               'Answer in short spoken sentences, without tables, code blocks or long lists, unless the member '
               'asks for them. Never read out raw URLs, long hex strings, commit hashes, UUIDs, or long numeric '
               'identifiers; refer to them by a short human name (and use short markdown link text when a link '
               'is helpful on screen). If the member asks how to turn off voice mode or stop listening, tell them '
               'they can say "Stop listening" or "Turn off voice mode", select Turn off below the message box, '
               'or type /voice off — never tell them to close the browser tab or block microphone access.]')


# Prefix-anchored so older stored SPOKEN_NOTE wording is also stripped cleanly by member_request.
SPOKEN_NOTE_RE = re.compile(r'\n\n\[The member spoke this message[^\]]*\]\Z')

# ADR 0052 amendment 2026-10-08: the fixed sentences that come before the owner's next message
# after the owner decided a proposal from its card.
PROPOSAL_OUTCOME_NOTES = {
    'approved': ('[Host note: since your last reply, the user applied your proposed change to your '
                 'instructions. Your instructions above already include it; it is no longer pending.]'),
    'declined': ('[Host note: since your last reply, the user declined your proposed change to your '
                 'instructions. Your instructions are unchanged; do not propose it again unless the user asks.]'),
}


def member_request(text):
    """The member's own text of a user message, without the host's proposal, spoken and attachment notes:
    a command such as /compact and the skill keywords are read from it."""
    text = text or ''
    head, gap, rest = text.partition('\n\n')
    if gap and all(line in PROPOSAL_OUTCOME_NOTES.values() for line in head.split('\n')):
        text = rest
    text = SPOKEN_NOTE_RE.sub('', text)
    return ATTACHMENT_NOTE.sub('', text)
