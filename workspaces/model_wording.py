"""The slots of the model guidance and notices that an edition may fill with its own words (docs/editions.md).

Open guidance names no service of another edition. Each slot of :data:`WORDING` has the open words. An edition
that registers the named part ``guidance`` (``workspaces.extensions.provided``) gives a mapping from slot to words,
and the guidance uses them in place of the open words of that slot. So an edition keeps its own guidance unchanged,
and the open guidance stays generic.
The schedule tools, the room notes of a turn, the clock line, the publication note, the no-text note of a
connector read, and a refusal of an assistant turn use the slots.
This is model guidance, not a security boundary.
"""
from types import MappingProxyType

WORDING = MappingProxyType({
    # "A room is not {chat_space}."
    'chat_space': 'a space in another chat service',
    # "do not look for the room in {chat_services}"
    'chat_services': 'any other service',
    # "Pass that zone as time_zone to {calendar_tools}."
    'calendar_tools': 'calendar tools',
    # "The platform supports built-in app publishing, but {publish_limits} may prevent its use."
    'publish_limits': "current company/group policy or this agent's tool restrictions",
    # "No text was read from this item: it is not {text_files}, a PDF with a text layer, ..."
    'text_files': 'a document, spreadsheet or presentation of the connector',
    # "Tools on the computer are closed in this conversation after {closing_read}."
    'closing_read': 'a held read',
    # "Nothing ran. {closed_next}" (the same refusal): who can read from the computer again, and how.
    'closed_next': 'A new conversation can read from the computer.',
})


def wording(slot):
    """The words of the guidance slot ``slot``: those that the edition gives, else the open words. An unknown slot
    is a programming error (``KeyError``)."""
    from .extensions import provided
    words = WORDING[slot]
    given = provided('guidance')
    return given.get(slot, words) if given is not None else words
