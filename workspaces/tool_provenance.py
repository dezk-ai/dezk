"""Labels for host-executed personal connector reads, not arbitrary MCP tools."""
import functools
import json
import re


# Host browser tools whose results can carry page content (ADR 0030):
# each non-refusal result gets an ADR 0028 source record before it
# enters the transcript. The browser console declares the tools.
_EARLIER_PAGE_CONTENT_TOOLS = frozenset({'browser.read', 'browser.find', 'browser.press',
                                         'browser.scroll', 'browser.snapshot', 'browser.click',
                                         'browser.type', 'browser.select', 'browser.back',
                                         'browser.reload', 'browser.tabs', 'browser.tab',
                                         'browser.dialog'})
# ADR 0230 slice 10: on an image with browser-hermes-names-v1 the host declares these
# browser tools by the names of Hermes's own browser tools (Hermes tools/browser_tool.py and
# tools/browser_dialog_tool.py). The other browser tools have no Hermes equivalent and keep
# their names. Stored conversations and earlier images keep the earlier names, so both count.
# Hermes has no read tool, but browser.read is browser_read here too: with one dotted name among
# browser_* tools, Claude Haiku 5.5 called browser_read and the call had no tool.
# The same holds for the other tools without a Hermes equivalent: in a live run (2026-11-13) Haiku 5.5
# called browser_tabs three times and browser.tabs once, and never listed the tabs.
BROWSER_HERMES_NAMES = {
    'browser.navigate': 'browser_navigate', 'browser.read': 'browser_read',
    'browser.snapshot': 'browser_snapshot',
    'browser.click': 'browser_click', 'browser.type': 'browser_type',
    'browser.scroll': 'browser_scroll', 'browser.back': 'browser_back',
    'browser.press': 'browser_press', 'browser.dialog': 'browser_dialog',
    'browser.find': 'browser_find', 'browser.select': 'browser_select',
    'browser.reload': 'browser_reload', 'browser.tabs': 'browser_tabs', 'browser.tab': 'browser_tab',
}
BROWSER_OPERATIONS = {name: operation for operation, name in BROWSER_HERMES_NAMES.items()}
# ADR 0296: browser_vision has only Hermes's name. Its result holds the page's address and title,
# and its screenshot is page content, so a reply that uses it needs the page as its source.
BROWSER_VISION_TOOL = 'browser_vision'
BROWSER_PAGE_CONTENT_TOOLS = _EARLIER_PAGE_CONTENT_TOOLS | frozenset(
    BROWSER_HERMES_NAMES[name] for name in _EARLIER_PAGE_CONTENT_TOOLS if name in BROWSER_HERMES_NAMES) | {
    BROWSER_VISION_TOOL}


def _extension_tools():
    """docs/editions.md: the browser tools of the tool kinds of an extension (their ``browser_tools``); their results
    hold no page content. The open edition has none."""
    from .extensions import registry
    return frozenset(name for kind in registry('tools').entries() for name in kind.get('browser_tools', ()))


# Every host browser tool name, earlier and current.
BROWSER_TOOL_NAMES = BROWSER_PAGE_CONTENT_TOOLS | {'browser.navigate', 'browser_navigate'} | {
    # browser_upload; its result names the member's own file and holds no page content.
    'browser_upload'} | _extension_tools()


# A navigation whose result holds part 1 of the loaded page carries page content as a
# read does, and gets a source; a navigation result without page text holds none.
BROWSER_NAVIGATE_TOOLS = frozenset({'browser.navigate', 'browser_navigate'})


def browser_page_result(name, content):
    """Whether one browser tool result carries page content and so needs an exact source.

    A host refusal carries none; callers that see one check it separately."""
    if name in BROWSER_PAGE_CONTENT_TOOLS:
        return True
    if name not in BROWSER_NAVIGATE_TOOLS or not isinstance(content, str):
        return False
    try:
        value = json.loads(content)
    except ValueError:
        return False
    return isinstance(value, dict) and 'text' in value


def browser_tool_aliases(names):
    """A bot's tool list with each renamed browser tool under both of its names (ADR 0052)."""
    names = set(names)
    return (names | {BROWSER_HERMES_NAMES[name] for name in names if name in BROWSER_HERMES_NAMES}
            | {BROWSER_OPERATIONS[name] for name in names if name in BROWSER_OPERATIONS})


def provider_read_tools():
    """ADR 0266: the names of the provider model tools of the connector kinds (``connector_manifest.connector_tools``),
    whose results label a read of the member's own accounts. Empty in the open edition."""
    from .connector_manifest import connector_kinds
    return _provider_read_tools(connector_kinds())


@functools.cache
def _provider_read_tools(kinds):
    from .connector_manifest import _tools
    return frozenset(tool.NAME for tool in _tools(kinds).values())


# The account segment of a connector tool name: the connection label, which
# may hold dots (``jane.doe``, the default label from an address). A parser reads the family from the end of the name, never
# from a fixed segment (2026-10-21).
ACCOUNT_SEGMENT = r'[\w-]+(?:\.[\w-]+)*'


# The logged read operations come from the registered connector kinds (``connector_manifest.read_operations``); the
# open edition registers none.
# They are built once per set of operations, and each check below reads them at most once, and only for a
# ``connector.`` name. The lookup reads no database.
@functools.cache
def _read_tables(operations):
    families = frozenset(operation.split('.')[0] for operation in operations)
    # ADR 0266 slice 6 removed the family tools (``connector.<family>``,
    # ``connector.<account>.<family>``) and per-operation tools (``connector.<family>.<operation>``).
    # A stored turn re-validates its provenance records on every read, so these names
    # stay readable there (ConversationStore.agent_record); no live check uses them.
    family_tool = re.compile(r'^connector\.(?:' + ACCOUNT_SEGMENT + r'\.)?(' + '|'.join(sorted(families))
                             + r')$') if families else None
    return operations, tuple(sorted(operations, key=len, reverse=True)), family_tool


def _tables():
    from .connector_manifest import read_operations
    return _read_tables(read_operations())


def read_operations():
    """The logged read operation names of the connector kinds; empty in the open edition."""
    return _tables()[0]


def _connector_name(name):
    return isinstance(name, str) and name.startswith('connector.')


def _operation(tables, name):
    suffix = name[len('connector.'):]
    for operation in tables[1]:
        if suffix == operation or suffix.endswith('.' + operation):
            return 'connector.' + operation
    return None


def _family(tables, name):
    match = tables[2].match(name) if tables[2] is not None else None
    return match.group(1) if match else None


def personal_connector_operation(name):
    return _operation(_tables(), name) if _connector_name(name) else None


def personal_connector_read(name):
    return personal_connector_operation(name) is not None or name in provider_read_tools()


def connector_family(name):
    """The family a family tool name serves, or None."""
    return _family(_tables(), name) if _connector_name(name) else None


def provider_read_operation(name, arguments):
    """ADR 0266: the read that one provider tool call names, or None. An action that the tool
    does not have read nothing, so it is no source."""
    from .connector_manifest import connector_tools
    action = arguments.get('action') if isinstance(arguments, dict) else None
    if not isinstance(action, str):
        return None
    # docs/editions.md: the open edition has no provider tool, so no such read. A tool with ``OPERATIONS``
    # names the logged read of each action; another tool's read is its key and the action.
    for key, tool in connector_tools().items():
        if name != tool.NAME:
            continue
        operations = getattr(tool, 'OPERATIONS', None)
        if operations is not None:
            return 'connector.' + operations[action] if action in operations else None
        return f'connector.{key}.{action}' if action in tool.READS else None
    return None


def personal_connector_call_operation(name, arguments):
    """The read one provider tool call performs (ADR 0266), or None."""
    return provider_read_operation(name, arguments) if name in provider_read_tools() else None


def connector_source_name(name, operation):
    """Whether a provenance record's tool name can carry this source operation; the
    family and per-operation names are for stored turns."""
    if name in provider_read_tools():
        return isinstance(operation, str) and operation.startswith('connector.')
    tables = _tables()
    if not isinstance(operation, str) or operation.removeprefix('connector.') not in tables[0]:
        return False
    family = _family(tables, name) if _connector_name(name) else None
    if family is not None:
        return operation.startswith(f'connector.{family}.')
    return (_operation(tables, name) if _connector_name(name) else None) == operation


def provider_entry_checks():
    """ADR 0266: the ``provider_entry`` checks of the host calls of the connector kinds, resolved before any effect
    (``worker_assembly.assemble`` asks when it composes a worker). An open tree has no provider tool, so none. A
    commercial tree refuses (``EditionRefused``) when no kind has host calls or when host calls have no callable
    check; it never takes the open answer. This is an application guard."""
    from .edition import open_tree
    if open_tree():
        return ()
    from .connector_manifest import host_calls
    checks = tuple(getattr(calls, 'provider_entry', None) for calls in host_calls())
    if not checks or not all(callable(check) for check in checks):
        from .edition import EditionRefused
        raise EditionRefused('The connector host calls part is malformed.')
    return checks


def provider_host_entry(entry):
    """ADR 0266: whether the broker host tool ``entry`` is the host's own entry of a provider tool, that is, whether
    the host calls of one of the connector kinds (:func:`provider_entry_checks`) say that they built it. An open tree
    has no such entry. A commercial tree refuses (``EditionRefused``) an answer that is not a bool."""
    found = False
    for check in provider_entry_checks():
        answer = check(entry)
        if type(answer) is not bool:
            from .edition import EditionRefused
            raise EditionRefused('The connector host calls part is malformed.')
        found = found or answer
    return found


def personal_connector_tool(name, entry, arguments=None):
    # A matching model-visible name does not establish the credential class.
    # Only the host's own provider tool entry supplies this label (provider_host_entry).
    # ADR 0266: a provider tool reads the member's own accounts too, so its read is
    # subject-private, and a later write or publication must see that (ADR 0028).
    return (name in provider_read_tools() and provider_host_entry(entry)
            and provider_read_operation(name, arguments) is not None)


# ADR 0080: the retired host-relayed web search (ADR 0230 slice 6). A stored
# result of it is a `public-source` read of the turn.
WEB_SEARCH_TOOL = 'web_search'
