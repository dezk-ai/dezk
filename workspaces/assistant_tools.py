"""ADR 0209 phase 2: the broker's side of an assistant bot turn.

An assistant bot is a Hermes bot of a reserved kind on the
member's own computer. This module holds the host table the broker uses for
its turns:

- the pinned assistant profile (`assistant_profile.json`, written by the
  control plane's `write_assistant_profile`): host-pinned instructions and the
  closed tool declarations;
- the guest-local tools each kind is offered, and the host tools it shares
  with other bots;
- which results the host holds back from the guest, and the placeholders the
  guest receives in their place;
- the kinds of outside content (ADR 0028 unknown-access records) that mark a
  conversation;
- the `answered` host tool table: the broker records each call in the content
  service and waits for its answer, which only the member's open page posts
  from the control plane. The data plane never calls the control plane, and
  no control-plane worker answers a call of a bot run (ADR 0209 section 7).

A kind that an extension adds (docs/editions.md; `assistant_contract.registered`)
has its entry of the pinned profile in a file of its own, which the open export
does not ship, and gives its guest-local tools, its held results and its
placeholders. The open edition reads the Admin assistant's entry only, so its
profile has no other kind and a turn of another kind refuses.
An admin tool kind of the tools registry (`workspaces.extensions`) can add
tools, read kinds and roles to the Admin assistant (its `profile_extension`).
The control plane pins them in a third file,
`admin_assistant_extension_profile.json`, which the open export does not ship
either. The host adds them to the open entry (:func:`extended`) only when an
admin tool kind is registered, so it never imports the control plane for them.
The open edition registers none, and its entry names no tool, read kind or role
of a kind.

These are application guards in trusted host code. The host's choice of
which bytes cross the guest channel is a broker boundary on the microVM.
"""
import json
from functools import lru_cache
from pathlib import Path

from .assistant_contract import (ADMIN, HELD_ANSWER, HELD_RESULT, TIMEOUT_RESULT, UNAVAILABLE_RESULT, kinds,
                                 registered)
from .attached_skill_tools import DECLARATIONS as ATTACHED_SKILL_DECLARATIONS
from .conversation_history_tools import DECLARATIONS as CONVERSATION_HISTORY_DECLARATIONS
from .voice_tools import DECLARATIONS as VOICE_STATUS_DECLARATIONS
from .edition import EditionRefused
from .errors import ProviderDenied

PROFILE_PATH = Path(__file__).with_name('assistant_profile.json')
EXTENSION_PROFILE_PATH = Path(__file__).with_name('admin_assistant_extension_profile.json')

# ADR 0209 section 3: the guest-local tools of the Admin assistant. Terminal, code, process,
# hub, and install tools are never offered. ADR 0230 slice 7: the Admin assistant writes
# its own note and the profile with Hermes's memory tool on the current image, and reads the
# notes with workspace_notes. A kind that an extension adds gives its own (`local_tools`).
ADMIN_LOCAL_TOOLS = frozenset({'read_file', 'search_files', 'skills_list', 'skill_view', 'project_context',
                               'workspace_notes', 'memory', 'clarify', 'todo_list', 'write_file', 'patch', 'file_undo'})
# ADR 0260 section 6: the guest tools of a read-only turn, which nothing watches, so it
# has no clarify: reads only, no write.
READ_ONLY_GUEST_TOOLS = frozenset({'read_file', 'search_files', 'skills_list', 'skill_view', 'project_context',
                                   'workspace_notes', 'todo_list'})
# The host tools an assistant shares with other bots: company-library skills and
# its own conversations. Each is guest-called, so its arguments pass the guest.
# The names come from the tool modules, so they are the names that the broker looks
# up in its host tool table. The history search and read skip a conversation that a held
# read closed (``conversation.search`` in workspaces/bot_effects.py).
SHARED_HOST_TOOLS = frozenset({*ATTACHED_SKILL_DECLARATIONS, *CONVERSATION_HISTORY_DECLARATIONS, *VOICE_STATUS_DECLARATIONS})


def local_tools():
    """{kind: guest-local tools} of each kind of this edition."""
    return {ADMIN: ADMIN_LOCAL_TOOLS, **{kind: entry['local_tools'] for kind, entry in registered().items()}}


def bot_tools():
    """The bot tool list the content service stores for each kind: it narrows the
    guest tools and the shared host tools; the broker adds the answered tools of
    the member's published summary at each round."""
    return {kind: sorted(tools | SHARED_HOST_TOOLS) for kind, tools in local_tools().items()}


MAX_POLL_SECONDS = 0.5
REFUSED_LOCAL = ('This tool is not available to this assistant. Nothing ran. Use only the tools in your tool list.')


def _refusals():
    """The refusal of a tool after a held read. An edition names its read (``workspaces.model_wording``)."""
    from .model_wording import wording
    return {'REFUSED_CLOSED': (f"Tools on the computer are closed in this conversation after {wording('closing_read')}. "
                               f"Nothing ran. {wording('closed_next')}")}


def __getattr__(name):
    """``REFUSED_CLOSED``, in the words of the edition, and the former tables ``LOCAL_TOOLS`` and ``BOT_TOOLS`` of
    the kinds of the edition (PEP 562)."""
    if name == 'LOCAL_TOOLS':
        return local_tools()
    if name == 'BOT_TOOLS':
        return bot_tools()
    refusals = _refusals()
    if name in refusals:
        return refusals[name]
    raise AttributeError(name)

# ADR 0028 labels: the kind of outside content each guest-produced or untrusted result is.
OUTSIDE_BY_TOOL = {
    'read_file': 'file', 'search_files': 'file', 'project_context': 'file', 'write_file': 'file', 'patch': 'file',
    'file_undo': 'file', 'skills_list': 'skill', 'skill_view': 'skill', 'workspace_notes': 'note', 'memory': 'note',
    'todo_list': 'tool',
    **{name: 'skill' for name in ATTACHED_SKILL_DECLARATIONS},
    **{name: 'conversation' for name in CONVERSATION_HISTORY_DECLARATIONS},
    # A web search result.
    'web_search': 'web',
}


def edition_kinds():
    """The assistant kinds of this process's edition: the Admin assistant and each kind that an extension adds
. An edition that cannot be read refuses."""
    try:
        return kinds()
    except EditionRefused:
        raise ProviderDenied('Assistant profile unavailable.') from None


def _profile_file(path, kind):
    value = json.loads(path.read_text(encoding='utf-8'))
    if set(value) != {kind}:
        raise ValueError
    return value


def _anchored(items, after, item, name):
    """`items` with `item` put after the entry whose name is `after`; a missing anchor or a name that is already
    there refuses."""
    names = [name(entry) for entry in items]
    if name(item) in names:
        raise ValueError
    index = names.index(after)
    return [*items[:index + 1], item, *items[index + 1:]]


def extended(entry, extension):
    """docs/editions.md: the Admin assistant entry `entry` with the `extension` of a plugin
    (``{"tools": [[after, declaration], ...], "enums": [[tool, path, after, value], ...]}``, and optionally
    ``"omit": [tool, ...]``, ``"texts": [[tool, after, text], ...]``, ``"instructions": [[after, text], ...]`` and
    ``"properties": [[tool, name, schema], ...]``). Each property is a further parameter of `tool`. Each
    text of `instructions` goes into the instructions of `entry`, where it has them, after the one place of the text
    `after`. Each open tool that `omit` names leaves the
    list first: the extension does it in another way. Each declaration goes after the tool that it names,
    and each enum value after the value that it names, in the enum at `path` of the parameters of `tool`. Each text
    goes into the description of `tool` after the one place of the text `after`. `entry` does not change. A shape
    that does not fit refuses (ValueError)."""
    if type(extension) is not dict or not {'tools', 'enums'} <= set(extension) <= {
            'omit', 'tools', 'enums', 'texts', 'instructions', 'properties'}:
        raise ValueError
    tools = json.loads(json.dumps(entry['tools']))
    omit = extension.get('omit', [])
    if type(omit) is not list or not set(omit) <= {tool['function']['name'] for tool in tools}:
        raise ValueError
    tools = [tool for tool in tools if tool['function']['name'] not in omit]
    for after, tool in extension['tools']:
        if type(after) is not str or type(tool) is not dict or tool.get('type') != 'function':
            raise ValueError
        tools = _anchored(tools, after, json.loads(json.dumps(tool)), lambda item: item['function']['name'])
    named = {tool['function']['name']: tool for tool in tools}
    for name, path, after, value in extension['enums']:
        if type(value) is not str or type(after) is not str or type(path) is not list or not path:
            raise ValueError
        node = named[name]['function']['parameters']
        for key in path:
            node = node[key]
        node['enum'] = _anchored(node['enum'], after, value, str)
    for name, key, schema in extension.get('properties', ()):
        properties = named[name]['function']['parameters']['properties']
        if type(key) is not str or type(schema) is not dict or key in properties:
            raise ValueError
        properties[key] = json.loads(json.dumps(schema))
    for name, after, text in extension.get('texts', ()):
        function = named[name]['function']
        if type(after) is not str or type(text) is not str or function['description'].count(after) != 1:
            raise ValueError
        function['description'] = function['description'].replace(after, after + text)
    if 'instructions' not in entry:
        return {**entry, 'tools': tools}
    return {**entry, 'instructions': extended_instructions(entry['instructions'], extension), 'tools': tools}


def extended_instructions(instructions, extension):
    """`instructions` with each text of the `instructions` of `extension` (:func:`extended`) after the one
    place of its text `after`. A shape that does not fit refuses (ValueError)."""
    for after, text in extension.get('instructions', ()):
        if type(after) is not str or type(text) is not str or instructions.count(after) != 1:
            raise ValueError
        instructions = instructions.replace(after, after + text)
    return instructions


def _admin_extended():
    """Whether an admin tool kind of the tools registry adds to the Admin assistant's declarations."""
    from .extensions import registry
    return any(kind['surface'] == 'admin' and 'profile_extension' in kind for kind in registry('tools').entries())


@lru_cache(maxsize=1)
def profile():
    """The pinned assistant profile of this edition's kinds, checked for its closed shape."""
    edition_kinds()
    try:
        value = _profile_file(PROFILE_PATH, ADMIN)
        if _admin_extended():
            value[ADMIN] = extended(value[ADMIN], _profile_file(EXTENSION_PROFILE_PATH, ADMIN)[ADMIN])
        added = registered()
        for kind, entry in added.items():
            # A kind that an extension adds: its own file beside the open one.
            value.update(_profile_file(PROFILE_PATH.with_name(entry['profile_file']), kind))
        for kind in (ADMIN, *added):
            entry = value[kind]
            if (set(entry) != {'instructions', 'tools'} or type(entry['instructions']) is not str
                    or not isinstance(entry['tools'], list)):
                raise ValueError
            for tool in entry['tools']:
                if tool.get('type') != 'function' or type(tool['function']['name']) is not str:
                    raise ValueError
    except (OSError, ValueError, KeyError, TypeError, AttributeError, EditionRefused):
        raise ProviderDenied('Assistant profile unavailable.') from None
    return value


def _entry(kind):
    """The profile entry of one kind; a kind that this edition does not offer refuses."""
    entry = profile().get(kind)
    if entry is None:
        raise ProviderDenied('Assistant profile unavailable.')
    return entry


def declarations(kind, summary):
    """The answered tools a round of this kind offers: the profile's
    declarations of the summary's tools, with each read `kind` enum narrowed to
    the summary's read kinds, as the control plane's `tools_for` does. A hint to
    the model, not a check: the control plane checks each call."""
    names = set(summary.get('tools') or ())
    reads = set(summary.get('read_kinds') or ()) | {'my_access'}
    offered = []
    for tool in _entry(kind)['tools']:
        name = tool['function']['name']
        if name not in names:
            continue
        properties = tool['function']['parameters'].get('properties', {})
        if kind == ADMIN and 'kind' in properties and 'enum' in properties['kind']:
            kinds = [item for item in properties['kind']['enum'] if item in reads]
            if not kinds:
                continue
            tool = {**tool, 'function': {**tool['function'], 'parameters': {
                **tool['function']['parameters'],
                'properties': {**properties, 'kind': {**properties['kind'], 'enum': kinds}}}}}
        offered.append(json.loads(json.dumps(tool)))
    return offered


def instructions(kind, summary):
    """The host-pinned instructions of an assistant turn and its access section."""
    return f"{_entry(kind)['instructions']}\n{summary.get('section', '')}"


def held(kind, name, arguments):
    """Whether the host holds this answered call's result back from the guest. A kind that an extension adds
    decides for its own calls; an unknown kind holds every result."""
    if kind != ADMIN:
        entry = registered().get(kind)
        if entry is None:
            return True
        # Note: an answer that is not a bool refuses, so a lost answer never releases a held result.
        from .extensions import exact
        return exact(entry['held'](name, arguments), 'bool', 'the held answer of an assistant kind')
    return (name in ('list_records', 'inspect_record') and isinstance(arguments, dict)
            and arguments.get('kind') in held_read_kinds())


def held_read_kinds():
    """The read kinds of ``list_records`` and ``inspect_record`` whose Admin results the host holds: those that the
    admin tool kinds of the tools registry name (``held_reads``, which the registry requires of an admin kind,
    R18-27). The open edition has none."""
    from .extensions import registry
    return frozenset(name for entry in registry('tools').entries() if entry['surface'] == 'admin'
                     for name in entry['held_reads'])


def placeholder(name):
    """The text that the guest gets in place of a held result: the fixed text, or the text that a kind of an
    extension gives for its own tool."""
    for entry in registered().values():
        text = entry['placeholder'](name)
        if text is not None:
            return text
    return HELD_RESULT


def outside_kind(name, arguments=None, content=None):
    """The outside-content kind of one result, or None for an answered result that holds none."""
    if (isinstance(arguments, dict) and (name, arguments.get('target')) in (('workspace_notes', 'profile'),
                                                                            ('memory', 'user'))):
        return 'profile'
    if name == 'inspect_record' and isinstance(arguments, dict) and arguments.get('kind') == 'connector':
        if isinstance(content, str):
            try:
                parsed = json.loads(content)
            except ValueError:
                parsed = None
        else:
            parsed = content
        if isinstance(parsed, dict) and isinstance(parsed.get('tools'), list) and parsed['tools']:
            return 'connector'
        return None
    return OUTSIDE_BY_TOOL.get(name)


def stopped(records):
    """The diagnostic code that ends an assistant turn, or None: a call that the
    host closed with the timeout or the unavailable result."""
    for wrapper in records:
        record = wrapper.get('record') if isinstance(wrapper, dict) else None
        if (isinstance(record, dict) and wrapper.get('origin') == 'host-observed'
                and record.get('type') == 'tool_result'):
            if record.get('content') == TIMEOUT_RESULT:
                return 'assistant-unanswered'
            if record.get('content') == UNAVAILABLE_RESULT:
                return 'assistant-unavailable'
    return None


class AnsweredExecutor:
    """Records an answered call in the content service and reads its state.

    The content service signs the event with the run owner's call key that the
    turn's configuration carries, and accepts one signed answer for it."""

    def __init__(self, content, *, kind, key):
        if not callable(content) or kind not in kinds() or type(key) is not str:
            raise ProviderDenied('Assistant tools unavailable.')
        self.content, self.kind, self.key = content, kind, key

    def record(self, grant, call, outside, held):
        return self.content(grant, 'assistant.call', call=call['id'], name=call['name'],
                            arguments=call['arguments'], outside=sorted(set(outside)), held=bool(held),
                            key=self.key)

    def poll(self, grant, call_id):
        return self.content(grant, 'assistant.poll', call=call_id)

    def mark(self, grant, kinds):
        return self.content(grant, 'assistant.mark', kinds=sorted(set(kinds)))

    def execute(self, grant, request, call):
        # An answered tool never runs in the round or through the guest.
        raise ProviderDenied('Answered tool executed directly.')


def assistant_host_tools(executor, kind):
    """The answered host tool table of one kind: every tool of the profile and
    the host-called citation check. The round declares the summary's subset."""
    if not isinstance(executor, AnsweredExecutor) or executor.kind != kind:
        raise ProviderDenied('Assistant tools unavailable.')
    table = {}
    for tool in _entry(kind)['tools']:
        table[tool['function']['name']] = {
            'declaration': json.loads(json.dumps(tool)), 'execute': executor.execute,
            # The control plane checks each call under the member's current
            # authority, and a proposal needs the member's confirmation: the
            # executor is the review step, as for an in-round executor.
            'action_class': 'connector', 'execution': 'answered', 'review': 'executor'}
    return table


__all__ = ['AnsweredExecutor', 'BOT_TOOLS', 'HELD_ANSWER', 'LOCAL_TOOLS', 'SHARED_HOST_TOOLS',  # noqa: F822  # PEP 562 __getattr__
           'assistant_host_tools', 'bot_tools', 'declarations', 'extended', 'held', 'instructions', 'local_tools',
           'outside_kind', 'placeholder', 'profile', 'stopped']
