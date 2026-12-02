"""Connector tool names, fixed read sentences and the result bound (ADR 0030, ADR 0035).

This module keeps the `connector.` name prefix of a remote MCP tool, the fixed text of a stored read
outcome, and the bound of a tool result (ADR 0266).

This is an application guard. It grants no provider access.
"""

from .firecracker import ProviderDenied

TOOL_PREFIX = "connector."
# A failed read reached the model as a bare outcome, and nothing
# in it said the item went unread. Each failed read now carries one fixed host
# sentence, so the model is told plainly that it has no contents to describe.
# It is host text, never provider text, and grants nothing.
NOT_READ = " Nothing was read: do not describe or summarize its contents; tell the user it was not read and why."
READ_DETAILS = {
    "credential-expired": "The connected account has expired or was revoked." + NOT_READ,
    "throttled": "The provider is limiting requests right now." + NOT_READ,
    "not-found": "The provider did not find this item for the connected account." + NOT_READ,
}


def no_text_note():
    """The fixed note of a read with no text, as stored turns hold it. An edition names its file kinds
    (``workspaces.model_wording``)."""
    from .model_wording import wording
    return (f"No text was read from this item: it is not {wording('text_files')}, a PDF with a "
            "text layer, or a plain text file, or it has no text. Do not describe its contents.")


class ConnectorArgumentsDenied(ProviderDenied):
    """The family call failed closed before the connector service ran."""


def canonical(value):
    import json
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def fit_result(shaped, limit):
    """``shaped`` encoded within ``limit`` bytes: halve the longest text field,
    then drop trailing list items; never cut the citation or other keys."""
    encoded = canonical(shaped)
    while len(encoded.encode("utf-8")) > limit:
        strings = {k: v for k, v in shaped["fields"].items() if isinstance(v, str) and len(v) > 64}
        lists = {k: v for k, v in shaped["fields"].items() if isinstance(v, list) and v}
        if strings:
            key = max(strings, key=lambda k: len(strings[k]))
            shaped["fields"][key] = shaped["fields"][key][:len(shaped["fields"][key]) // 2]
        elif lists:
            key = max(lists, key=lambda k: len(lists[k]))
            shaped["fields"][key].pop()
        else:
            raise ProviderDenied("Connector tool result too large.")
        shaped["truncated"] = True
        encoded = canonical(shaped)
    return encoded
