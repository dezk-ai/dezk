"""Tool discovery, host/guest/MCP catalogs, declarations, guidance, and tool-search resolution."""

from . import _mb


class ToolsAndGuidanceMixin:
    """Domain mixin for host/guest/MCP tool tables, declarations, guidance, and routing."""

    @staticmethod
    def _host_tools_checked(host_tools):
        """Validate the closed host tool table; the guest never supplies it."""
        mb = _mb()
        if host_tools is None:
            return None
        if not isinstance(host_tools, dict) or not host_tools:
            raise mb.ProviderDenied('Invalid host tool table.')
        from ..tool_catalog import CatalogDenied, MAX_REGISTRY_ENTRIES, validate_registry
        if len(host_tools) > MAX_REGISTRY_ENTRIES:
            # The catalog, not a round's table: the bridge defers it and a
            # round without the bridge is refused where it is assembled.
            raise CatalogDenied('catalog-registry-capacity')
        from ..attached_skill_tools import AttachedSkillToolExecutor
        from ..chat_attachments import AttachmentToolExecutor
        declarations = []
        for name, entry in host_tools.items():
            if (not isinstance(entry, dict)
                    or set(entry) - {'declaration', 'execute', 'action_class', 'observation_class',
                                     'execution', 'programmatic_read', 'concurrent_read', 'review',
                                     'recover_invalid_arguments', 'result_file'}
                    or not {'declaration', 'execute'} <= set(entry)
                    or not callable(entry['execute'])
                    or 'result_file' in entry and not callable(entry['result_file'])
                    or entry.get('action_class', 'computer-use') not in mb.ACTION_CLASSES
                    or entry.get('observation_class', 'host-read') not in mb.OBSERVATION_CLASSES
                    or entry.get('execution', 'in-round') not in mb.TABLE_EXECUTION_MODES
                    or type(entry.get('programmatic_read', False)) is not bool
                    or type(entry.get('concurrent_read', False)) is not bool
                    or entry.get('concurrent_read', False) and (
                        entry.get('execution') != 'guest-called'
                        or entry.get('review', 'broker') == 'executor'
                        or 'result_file' in entry)
                    or type(entry.get('recover_invalid_arguments', False)) is not bool
                    or entry.get('recover_invalid_arguments', False) and (
                        entry.get('action_class') != 'connector'
                        or entry.get('execution') != 'guest-called'
                        or not entry.get('programmatic_read', False)
                        # The executors whose argument refusals run nothing.
                        or getattr(entry.get('execute'), '__func__', None)
                        not in (AttachedSkillToolExecutor.execute,
                                AttachmentToolExecutor.execute))
                    or entry.get('review', 'broker') not in ('broker', 'executor')
                    # Only the browser console reviews its own exact relay
                    # command (ADR 0030 step 4); every other host tool is
                    # reviewed here, before its call is persisted.
                    or entry.get('review') == 'executor' and entry.get('execution') != mb.ANSWERED and (
                        entry.get('action_class') != 'computer-use'
                        or entry.get('execution', 'in-round') != 'in-round'
                        or entry.get('programmatic_read', False))
                    # ADR 0209: an answered tool's executor is the control plane, under the
                    # member's current authority and confirmation; it has no in-round effect.
                    or entry.get('execution') == mb.ANSWERED and (
                        entry.get('review') != 'executor' or entry.get('programmatic_read', False))):
                raise mb.ProviderDenied('Invalid host tool table.')
            declaration = entry['declaration']
            try:
                if declaration['function']['name'] != name:
                    raise mb.ProviderDenied('Host tool declaration name conflicts.')
            except (KeyError, TypeError):
                raise mb.ProviderDenied('Invalid host tool declaration.') from None
            declarations.append(declaration)
        validate_registry(declarations)
        # Every host tool is a reviewed action; browser tools default to the
        # computer-use class under ADR 0030. An in-round tool runs as soon as its
        # call is durable; a guest-called tool waits for the guest's own
        # ``tool.call``, so the guest's loop, not the host's, decides to run it.
        return {name: {'declaration': mb.deepcopy(entry['declaration']), 'execute': entry['execute'],
                       'action_class': entry.get('action_class', 'computer-use'),
                       'observation_class': entry.get('observation_class', 'host-read'),
                       'execution': entry.get('execution', 'in-round'),
                       'review': entry.get('review', 'broker'),
                       **({'programmatic_read': True} if entry.get('programmatic_read') else {}),
                       **({'concurrent_read': True} if entry.get('concurrent_read') else {}),
                       **({'recover_invalid_arguments': True}
                          if entry.get('recover_invalid_arguments') else {}),
                       # ADR 0129: dropping this lost every live result file
                       # (iteration 571); the unit tests used a fake broker.
                       **({'result_file': entry['result_file']} if 'result_file' in entry else {})}
                for name, entry in host_tools.items()}

    def _turn_host_tools(self, context):
        """The table for this turn's rounds. ADR 0260: only a turn with a roster declares message_agent."""
        mb = _mb()
        view = getattr(self, '_proxy_view', None)
        full = getattr(self, '_host_tools_all', None) if view is not None and self.host_tools is view else self.host_tools
        self._host_tools_all, self.host_tools, self._proxy_view = full, full, None
        if full is None:
            return
        absent = set() if context.get('agent_roster') else {mb.AGENT_MESSAGE_TOOL} & set(full)
        if not context.get('scheduled_turn'):
            absent |= {mb.ROUTINE_PROBLEM_TOOL} & set(full)
        # ADR 0316 section 8: a goal's run reports, a member's own turn proposes, and no other turn has the tool.
        proposes = mb.GOAL_TOOL in full and not context.get('goal_run') and context.get('member_turn') is True
        if not context.get('goal_run') and not proposes:
            absent |= {mb.GOAL_TOOL} & set(full)
        if absent or proposes:
            table = {name: entry for name, entry in full.items() if name not in absent}
            self.host_tools = self._proxy_view = mb.proposing_goal(table) if proposes else table

    @staticmethod
    def _without_provider_tools(table):
        from ..connector_manifest import provider_tool_names
        names = provider_tool_names()
        return table if table is None else {name: entry for name, entry in table.items() if name not in names}

    def _proxy_skill_hints(self, context):
        """The tool search hints of the turn's host tools of a connector kind (its ``answers``). docs/editions.md:
        the open edition has no such tool, so it has no hint."""
        from ..connector_manifest import turn_answers
        answers = turn_answers()
        return () if answers is None else answers.proxy_skill_hints(self.host_tools)

    @staticmethod
    def _turn_key(grant):
        return grant['run'], grant['generation'], grant['message']

    def _keep_turn_base(self, grant, context):
        """Keep what a turn's whole context gave from the earlier turns: the prefix, the base cursor and
        the earlier-tools note. The owner decided on 2026-11-13 that a turn reads them once."""
        mb = _mb()
        self._turn_base = (self._turn_key(grant), mb.deepcopy({
            name: context[name] for name in ('prefix', 'base_cursor', 'earlier_tools', 'compaction', 'carried', 'plan')
            if name in context}))
        self._turn_records = (self._turn_key(grant), mb.json_copy(context['records']))
        return context

    def _turn_context(self, grant):
        """The turn's context for a round or a tool step after the turn's first read.

        The content service gives the turn's records and each field that can change inside a turn
        (``agent.round``); the earlier turns come from the turn's first read. With no narrow read, or
        with no first read of this turn in this process, the whole context is read as before."""
        mb = _mb()
        base = self._turn_base
        if not callable(self.agent_round) or base is None or base[0] != self._turn_key(grant):
            return self._keep_turn_base(grant, self.agent_context(grant))
        # The read sends only the records after the ones that this turn's reads gave. A stored
        # record does not change after its append, so the kept ones and the new ones are the transcript.
        kept = self._turn_records
        held = kept[1] if kept is not None and kept[0] == base[0] else []
        value = self.agent_round(grant, len(held))
        if value['transcript_start'] != len(held):
            raise mb.ProviderDenied('Agent context acknowledgment conflicts.')
        records = held + mb.json_copy(value['records'])
        self._turn_records = (base[0], records)
        return {**value, 'records': mb.json_copy(records), 'transcript_start': 0, **mb.deepcopy(base[1])}

    def _bot_record(self, context):
        """The turn's bot record. A room profile (ADR 0133) names connector
        services; the turn's tools are then exactly those services' host tools.
        A read-only turn (ADR 0260) narrows the list to its reads, and each path that
        runs a host tool reads this record first, so ``_execute_host_tool`` refuses."""
        mb = _mb()
        bot = context.get('bot') if isinstance(context, dict) else None
        if isinstance(bot, dict) and 'families' in bot:
            # A room that shares the agent's own note adds to it with the memory tool.
            bot = {**bot, 'tools': mb.room_profile_tools(self.host_tools, bot['families'], getattr(self, 'native_mcp_tools', None))
                   + (['memory'] if isinstance(bot.get('room_notes'), str) else [])}
        self._scheduled_turn = isinstance(context, dict) and context.get('scheduled_turn') is True
        self._read_only_turn = isinstance(bot, dict) and bot.get('read_only') is True
        self._agent_reply_turn = isinstance(bot, dict) and bot.get('agent_reply') is True  # An internal issue
        # ADR 0260 amendment 2026-11-12: a reply turn that the host gave a roster can send one more message.
        self._read_only_messages = self._read_only_turn and bool(context.get('agent_roster'))
        if self._read_only_turn:
            bot = {**bot, 'tools': mb.read_only_tools(self.host_tools, self.native_mcp_tools, mb._bot_tools(bot))
                   + ([mb.AGENT_MESSAGE_TOOL] if self._read_only_messages else [])}
        if (isinstance(context, dict) and context.get('goal_run') is True and mb._bot_tools(bot) is not None):
            # ADR 0316 section 8: the report is part of the run and not a capability that the agent's list gives.
            bot = {**bot, 'tools': [*bot['tools'], mb.GOAL_TOOL]}
        return bot

    def guest_called_tools(self, bot_tools=None):
        """The declarations of the host tools the guest registers: its tool
        search catalog. A guest-called tool is run through the guest's own
        ``tool.call``; an in-round tool (the browser, whose console reviews each
        command) is listed so ``tool_search`` and ``tool_describe`` can find it,
        and a bridge call to it is resolved and run by the host in the round
        (``_resolve_tool_search_call``). The guest never runs either itself, and
        ``call_tool`` refuses an in-round tool. Without it here a world with
        guest tools, the only kind that can carry the browser, could not reach
        the browser at all (ADR 0030 order 3, 2026-09-24)."""
        mb = _mb()
        if self.host_tools is None:
            return []
        allowed = None if bot_tools is None else set(bot_tools)
        return [mb.deepcopy(entry['declaration']) for name, entry in sorted(self.host_tools.items())
                if entry['execution'] in mb.EXECUTION_MODES
                and (allowed is None or name in allowed)]

    def _bot_admits_host_tool(self, name, allowed):
        """Whether ``allowed`` (None or a set of names) admits host tool ``name``,
        matching a remote MCP tool by its Hermes name or its ``connector.<label>.<tool>`` host name."""
        if allowed is None or name in allowed:
            return True
        mcp = self.native_mcp_tools.get(name)
        return mcp is not None and mcp.get('host_name') in allowed

    def programmatic_read_tools(self, bot_tools=None):
        """Names of this bot's explicitly selected read-only host operations."""
        if self.host_tools is None:
            return []
        allowed = None if bot_tools is None else set(bot_tools)
        return sorted(name for name, entry in self.host_tools.items()
                      if entry.get('programmatic_read', False)
                      and entry['execution'] == 'guest-called'
                      and self._bot_admits_host_tool(name, allowed))

    @staticmethod
    def _tool_search_bridge(guest_tools):
        mb = _mb()
        names = {item['function']['name'] for item in guest_tools}
        bridge = {'tool_search', 'tool_describe', 'tool_call'}
        if names & bridge and not bridge <= names:
            raise mb.ProviderDenied('Incomplete tool search bridge.')
        return bridge <= names

    def _proxy_mcp_stub(self, declaration):
        """ADR 0230: whether a guest declaration is the closed stub of a tool its
        own MCP client registered for one of this turn's native MCP labels. Hermes registers
        every tool the server lists, so a stub may name an operation this subject is not offered;
        the round then does not declare it."""
        mb = _mb()
        name = declaration['function']['name']
        return (declaration == mb.proxy_mcp_stub(name)
                and any(name.startswith(mb.proxy_mcp_tool_name(label, '')) for label in self.native_mcp_labels))

    def turn_web_tools(self):
        """ADR 0259: the web tools that the host runs this turn. A room keeps its text-only surface."""
        return {} if getattr(self, '_room_turn', False) else self.native_web_tools

    def _proxy_mcp_stubs(self, guest_tools):
        """This round's proxy MCP tools: what the guest's own MCP client registered for a server that the
        launcher does not name as remote, and each remote tool that the host runs. ADR 0263 slice 4: a remote server has no
        guest stub. A room turn declares the host's remote tools as a chat does; its
        profile's tool list admits only the Read tools of its `mcp:<label>` sources. Behind search, a
        bridged call of a host-run tool did not match its outstanding call, and the turn failed."""
        hosted = self._host_mcp_names()
        return frozenset(item['function']['name'] for item in guest_tools
                         if isinstance(item, dict) and isinstance(item.get('function'), dict)
                         and isinstance(item['function'].get('name'), str)
                         and self._proxy_mcp_stub(item)) | frozenset(hosted)

    def _mcp_declaration(self, name):
        """The declaration of an MCP tool reached through tool_call: its proxy MCP tool, or the host
        tool. None for another tool, such as one of the guest's own local MCP servers."""
        mb = _mb()
        tool = self.native_mcp_tools.get(name) or (self.host_tools or {}).get(name)
        return None if tool is None else mb.deepcopy(tool['declaration'])

    def _host_mcp_names(self):
        """ADR 0263: the remote MCP tools that the host runs this turn."""
        return (name for name in self.native_mcp_tools if self.host_mcp_tool(name))

    def guest_mcp_labels(self):
        """ADR 0263 slice 4: the labels the guest's MCP client reaches: the servers that the launcher does not
        name as remote. A label the launcher names as remote never goes to the guest, with or without a host call."""
        return tuple(label for label in self.native_mcp_labels if label not in self.host_mcp_labels)

    def guest_mcp_tools(self):
        """The Hermes names of the tools that `guest_mcp_labels` offer, for a deferred turn's table."""
        return tuple(name for name, tool in self.native_mcp_tools.items()
                     if tool['label'] not in self.host_mcp_labels)

    def _proxy_mcp_admitted(self, bot_tools=None):
        """ADR 0230: the offered proxy MCP tools this bot admits. A bot tool list admits one
        by its own name or by its operation's host tool name (``connector.<label>.<tool>``)."""
        allowed = None if bot_tools is None else set(bot_tools)
        return {name: tool for name, tool in self.native_mcp_tools.items()
                if allowed is None or name in allowed or tool['host_name'] in allowed}

    def _proxy_mcp_label(self, name):
        """The native MCP label whose Hermes prefix names this tool, the longest first."""
        mb = _mb()
        prefixes = sorted(((mb.proxy_mcp_tool_name(label, ''), label) for label in self.native_mcp_labels),
                          key=lambda item: -len(item[0]))
        return next((label for prefix, label in prefixes if name.startswith(prefix)), None)

    def _proxy_mcp_direct(self, declared, stubs, bot_tools=None, by_task=False):
        """ADR 0230: the proxy MCP declarations this round declares directly.

        A server's admitted tools that the guest registered are declared together, in label
        order, while they fit ``PROXY_MCP_DIRECT_TOOLS`` and the round's tool and byte bounds
        beside ``declared``. Every other admitted proxy MCP tool stays in the turn's catalog:
        tool_search finds it, tool_describe returns this declaration, and tool_call sends it
        to the guest's own MCP client. The guest's tools are fixed for the turn, so every
        round of a turn makes the same choice.

        With ``by_task`` (a round with tool search) a server is declared only when the turn's
        message calls for it (owner, 2026-11-15): dev sent six Slack definitions, 7.9 KB, with
        every message of an agent that never used Slack. The catalog manifest still names the
        server, so the model can search for it on any turn."""
        mb = _mb()
        admitted = self._proxy_mcp_admitted(bot_tools)
        servers = {}
        for name in sorted(stubs & admitted.keys()):
            servers.setdefault(self._proxy_mcp_label(name), []).append(name)
        wanted = self._proxy_mcp_wanted() if by_task and self.delegated_child is None else None
        combined, budget = list(declared), mb.PROXY_MCP_DIRECT_TOOLS
        for label in sorted(servers, key=str):
            names = servers[label]
            if wanted is not None and not wanted(label, names):
                continue
            candidate = combined + [mb.deepcopy(admitted[name]['declaration']) for name in names]
            if len(names) > budget or len(candidate) > mb.MAX_DECLARED_TOOLS:
                continue
            try:
                mb.bounded_model_json(candidate, mb._round_tool_bytes())
            except mb.ProviderDenied:
                continue
            combined, budget = candidate, budget - len(names)
        # Slice 9b (dev 2026-11-02): a delegated child has one task and no history. Within the
        # same budget, its round also declares the tools of a larger server that its task matches,
        # in the catalog's order for that task. Without them a child told to use a server's tools
        # read the guest-local mcp_list_tools as its only MCP tools and did not search.
        catalog = getattr(self, '_catalog', None)
        if self.delegated_child is not None and catalog is not None and budget:
            chosen = {item['function']['name'] for item in combined}
            for name in catalog.preload(self._catalog_owner, self._catalog_task):
                if not budget:
                    break
                if name in chosen or name not in stubs or name not in admitted:
                    continue
                candidate = combined + [mb.deepcopy(admitted[name]['declaration'])]
                if len(candidate) > mb.MAX_DECLARED_TOOLS:
                    break
                try:
                    mb.bounded_model_json(candidate, mb._round_tool_bytes())
                except mb.ProviderDenied:
                    continue
                combined, budget = candidate, budget - 1
        return combined[len(declared):]

    def _model_instructions(self, instructions, has_web_search=False):
        """ADR 0289: the published instructions as this turn's model takes them: without Hermes's strict tool
        rules when its administrator turned them off, and with web_search adapted when offered."""
        mb = _mb()
        endpoint = getattr(self.profile, 'endpoint', None)
        if isinstance(endpoint, dict) and endpoint.get('strict_tools') is False:
            return mb.without_strict_tool_rules(instructions)
        return mb.adapt_web_search_guidance(instructions) if has_web_search else instructions

    def _skill_matches_only(self):
        """ADR 0289: whether this turn's model lists skills by name only, with the matches in the runtime block."""
        endpoint = getattr(self.profile, 'endpoint', None)
        return isinstance(endpoint, dict) and endpoint.get('skill_list') == 'matches'

    def _skill_suggestions(self):
        """Per-turn skill hints and unread-skill reminders for the tail runtime block.

        Keeping these out of system instructions preserves prompt-cache stability across turns."""
        from ..skill_index import commanded, matched, overflow_matches, suggested, suggestion_notice, unread_notice
        rows, request = getattr(self, '_skill_index', []), getattr(self, '_skill_request', '')
        names = getattr(self, '_skill_tool_names', set())
        parts = []
        unread = self._skills_to_read_first(names)
        if unread:
            parts.append(unread_notice(unread))
        read = (commanded(rows, request, names) + matched(rows, request, names)
                if unread is None else [])
        hint = (suggestion_notice(suggested(rows, request, names, exclude=read))
                if self._skill_matches_only()
                else suggestion_notice(overflow_matches(rows, request, names, exclude=read)))
        if hint:
            parts.append(hint)
        return '\n\n'.join(parts)

    def _proxy_mcp_wanted(self):
        """Whether the turn's message calls for a server: a word of its label or of one of its tool
        names is in the message, such as "slack", "channel" or "issues". A catalog keyword match is
        not enough: in a small catalog any common word ranks every tool (owner check, 2026-11-15).
        None without a catalog or a message: then nothing is filtered."""
        mb = _mb()
        task = getattr(self, '_catalog_task', None)
        if getattr(self, '_catalog', None) is None or not isinstance(task, str):
            return None
        # The member's own words, without the host's attachment line, whose file names and
        # "this message" are not a request for a server (as in an internal issue).
        said = mb._mcp_words(mb.message_text(task))

        def wanted(label, names):
            prefix = mb.proxy_mcp_tool_name(label, '')
            return bool(said & mb._mcp_words(str(label), *(name[len(prefix):] for name in names)))
        return wanted

    def _proxy_mcp_catalog(self, bot_tools=None, beside=()):
        """ADR 0230: the catalog definitions of this turn's admitted proxy MCP tools: the
        declarations the host built from the offered operations, never the server's own text.
        A definition over the catalog's schema bound is left out; it can still be direct. So are
        the definitions past the catalog's entry and byte bounds beside the host tools
        ``beside`` (every discovered tool is on by default)."""
        mb = _mb()
        from ..tool_catalog import (CatalogDenied, MAX_REGISTRY_BYTES, MAX_REGISTRY_ENTRIES, canonical,
                                    validate_registry)
        definitions, count = [], len(beside)
        total = sum(len(canonical(item)) for item in beside)
        for _name, tool in sorted(self._proxy_mcp_admitted(bot_tools).items()):
            try:
                size = validate_registry([tool['declaration']])
            except CatalogDenied:
                continue
            if count + 1 > MAX_REGISTRY_ENTRIES or total + size > MAX_REGISTRY_BYTES:
                continue
            definitions.append(mb.deepcopy(tool['declaration']))
            count, total = count + 1, total + size
        return definitions

    def _guest_tools_checked(self, guest_tools):
        """Refuse a guest declaration outside the pinned table, before any narrowing."""
        mb = _mb()
        for declaration in guest_tools:
            name = declaration['function']['name']
            if self._proxy_mcp_stub(declaration):
                continue
            if name in mb.TOOL_SEARCH_BRIDGE_NAMES:
                if getattr(self, '_catalog', None) is not None:
                    from guest.hermes.catalog import BRIDGE_BY_NAME
                    if declaration != BRIDGE_BY_NAME[name]:
                        raise mb.ProviderDenied('Guest tool declaration changed.')
                continue
            if self.host_tools is not None and name in self.host_tools:
                raise mb.ProviderDenied('Guest declared a host tool name.')
            if self.delegated_child is not None and name in mb.CHILD_REFUSED_TOOLS:
                raise mb.ProviderDenied('A delegated task declared a blocked tool.')
            if name == mb.DELEGATE_TASK and self.delegation and self.delegated_child is None:
                # ADR 0230: the closed declaration, never Hermes's text.
                if declaration != mb.delegate_task_declaration(self.background_jobs, self.background_default):
                    raise mb.ProviderDenied('Guest tool declaration changed.')
                continue
            pinned = mb.PINNED_GUEST_TOOLS.get(name)
            if pinned is None and name in self._turn_plugin_tools:
                pinned = self._turn_plugin_tools[name][0]
            if pinned is None:
                raise mb.ProviderDenied('Guest declared an unknown tool.')
            if name == 'workspace_notes':
                mb.workspace_notes_generation([declaration])
                continue
            if declaration != pinned and declaration != mb.HASHLINE_GUEST_TOOLS.get(name):
                raise mb.ProviderDenied('Guest tool declaration changed.')

    @staticmethod
    def _single_call_declaration(declaration):
        """Publish the supported wrapper, not Hermes' connector-batch contract."""
        if declaration['function']['name'] != 'tool_call':
            return declaration
        array = 'calls' in declaration['function']['parameters'].get('properties', {})
        invocation = {
            'type': 'object', 'additionalProperties': False,
            'properties': {
                'name': {'type': 'string', 'description': 'Exact deferred tool name from tool_search.'},
                'arguments': {'type': 'object', 'additionalProperties': True,
                              'description': 'Use the exact target parameters schema returned by tool_search or tool_describe.'},
            },
            'required': ['name', 'arguments'],
        }
        parameters = ({'type': 'object', 'additionalProperties': False,
                       'properties': {'calls': {'type': 'array', 'minItems': 1, 'maxItems': 1,
                                                'items': invocation}}, 'required': ['calls']}
                      if array else invocation)
        return {'type': 'function', 'function': {
            'name': 'tool_call',
            'description': ('Invoke exactly one deferred tool per tool_call. '
                            'Batching is not supported, including connector batches. '
                            'If tool_search already returned the tool\'s parameters, call tool_call directly '
                            'without tool_describe; otherwise read its schema with tool_describe first and pass '
                            'only its declared arguments. '
                            + ('Use calls with exactly one {name, arguments} entry.' if array
                               else 'Use the name and arguments fields.')),
            'parameters': parameters,
        }}

    def _with_kept_runtime(self, grant, messages, turn_messages, wanted):
        """The runtime blocks of this turn's earlier rounds, kept where they were sent.

        Each round's request then extends the one before it exactly, so a server that resumes a cached
        prompt only from a checkpoint near its end (llama.cpp with a sliding-window model such as Gemma)
        reuses it. Replacing the block made every round on dev read 13,800 tokens again. Claude also refuses
        its own signed thinking when a block before it is gone. A block is kept
        in memory for this turn only; after a restart, or when the window has cut into this turn, none is
        sent, which only costs the cache. Returns the messages and whether this round's block is kept."""
        mb = _mb()
        key = (grant['run'], grant['message'])
        if getattr(self, '_kept_runtime', (None,))[0] != key:
            self._kept_runtime = (key, [])
        kept = self._kept_runtime[1]
        if not wanted or (turn_messages and messages[len(messages) - len(turn_messages):] != turn_messages):
            kept.clear()
            return messages, False
        # The kept blocks count against the window too; a 42-round turn on dev sent more than the
        # transport's 128 messages. Starting again costs one cache miss.
        if any(count > len(turn_messages) for count, _ in kept) or len(messages) + len(kept) + 1 > mb.MESSAGE_WINDOW:
            kept.clear()
            return messages, True
        combined = list(messages[:len(messages) - len(turn_messages)])
        position = 0
        for count, block in kept:
            combined += turn_messages[position:count] + [mb.deepcopy(block)]
            position = count
        return combined + turn_messages[position:], True

    def _stable_prefix(self):
        """Whether every round of a turn keeps the system text and its message window the same: for an
        Anthropic prompt cache that the host enabled, and for a server that caches a matching prefix by
        itself (``stable_prefix`` on its profile)."""
        return bool(getattr(self.profile, 'prompt_cache', False) or getattr(self.profile, 'stable_prefix', False))

    def _public_facts_guidance(self, declared):
        """ADR 0259: how a round finds current public facts. The terminal's news steps are sent only
        to a round that has a terminal and no web_search, not in every round's platform text."""
        mb = _mb()
        if self._web_search_offered(declared):
            return mb.ASSISTANT_WEB_SEARCH_GUIDANCE if getattr(self, 'assistant', None) else mb.WEB_SEARCH_GUIDANCE
        return mb.NEWS_WITHOUT_SEARCH if any(tool['function']['name'] == 'terminal' for tool in declared) else ''

    def _declared_tools(self, guest_tools, bot_tools=None):
        """Merge guest-declared and host-declared tools under the same bounds.
        ADR 0052: a bot's tool list only narrows the table the owner's policy
        admits — the host tools it names are declared, the rest are not; a bot
        listing nothing declares all of them. Guest-local tools stay the
        guest's declaration and the bot's list narrows those too.
        Public hub search and install are declared only where the
        company turned them on, and the model reads the host's skills_list text."""
        mb = _mb()
        self._guest_tools_checked(guest_tools)
        # ADR 0230: the current guest's workspace_notes only reads (inspect_all).
        # It stays declared, because the turn's preloaded read is in every later round's history.
        # ADR 0230: a proxy MCP stub is declared from the offered operation,
        # within the direct budget (``_proxy_mcp_direct``), or not at all.
        stubs = self._proxy_mcp_stubs(guest_tools)
        guest_tools = [item for item in guest_tools if item['function']['name'] not in stubs]
        # ADR 0259: the web tools come from the host's own table, and a guest never declares them.
        guest_tools = [*guest_tools, *(mb.deepcopy(self.turn_web_tools()[name]['declaration'])
                                       for name in sorted(self.turn_web_tools()))]
        if not getattr(self, '_hub_install', False):
            guest_tools = [item for item in guest_tools if item['function']['name'] not in mb.HUB_INSTALL_TOOLS]
        guest_tools = [mb._host_described(item) for item in guest_tools]
        if self.asks_member():
            from .. import background_questions
            guest_tools = [background_questions.declaration(item) for item in guest_tools]
        search_bridge = self._tool_search_bridge(guest_tools)
        # The first model round of a turn has the image's table, without the member's own local MCP
        # tools, and the computer adds them when it starts. With tool search they stay in the catalog and are
        # never declared directly, so the table, and the cached prompt after it, does not change mid-turn.
        # Without tool search they go last, so their arrival does not move the tools after them.
        guest_tools = ([item for item in guest_tools if item['function']['name'] not in mb.LOCAL_MCP_TOOL_NAMES]
                       if search_bridge else
                       sorted(guest_tools, key=lambda item: item['function']['name'] in mb.LOCAL_MCP_TOOL_NAMES))
        if search_bridge:
            guest_tools = [self._single_call_declaration(item) for item in guest_tools]
            mb.bounded_model_json(guest_tools, mb.MAX_TOOL_BYTES)
        if bot_tools is not None:
            allowed = set(bot_tools)
            guest_tools = [declaration for declaration in guest_tools
                           if declaration['function']['name'] in allowed
                           or search_bridge and declaration['function']['name'] in {
                               'tool_search', 'tool_describe', 'tool_call'}
                           # A bot that may use web_search may use the turn's web_extract too.
                           or self.turn_web_tools().get(declaration['function']['name'], {}).get(
                               'host_name') in allowed]
        if self.host_tools is None:
            return guest_tools + self._proxy_mcp_direct(guest_tools, stubs, bot_tools, by_task=search_bridge)
        for declaration in guest_tools:
            if declaration['function']['name'] in self.host_tools:
                raise mb.ProviderDenied('Guest declared a host tool name.')
        host_names = sorted(name for name in self.host_tools if (bot_tools is None or name in set(bot_tools))
                            and self.host_tools[name].get('execution') != mb.ANSWERED)
        if search_bridge:
            return guest_tools + self._proxy_mcp_direct(guest_tools, stubs, bot_tools, by_task=True)
        declared = list(guest_tools) + [mb.deepcopy(self.host_tools[name]['declaration']) for name in host_names]
        # ADR 0263: a remote MCP tool that the host runs has a host table entry and a guest stub.
        present = {item['function']['name'] for item in declared}
        declared += [item for item in self._proxy_mcp_direct(declared, stubs, bot_tools)
                     if item['function']['name'] not in present]
        if len(declared) > mb.MAX_DECLARED_TOOLS:
            raise mb.ProviderDenied('Declared tools exceed the round limit.')
        mb.bounded_model_json(declared, mb._round_tool_bytes())
        return declared

    def _bridged_host_tools(self, guest_tools, bot_tools=None):
        """The admitted guest-called host tools a search-bridge round reaches
        only through tool_search, by name. The round declares none of them, so
        without this the model reads its three bridge tools as its whole
        surface: on iteration 191 it answered twice that no GitLab tool was
        present and never searched (2026-09-23)."""
        mb = _mb()
        if self.host_tools is None or not self._tool_search_bridge(guest_tools):
            return []
        allowed = None if bot_tools is None else set(bot_tools)
        return sorted(name for name, entry in self.host_tools.items()
                      if entry['execution'] in mb.EXECUTION_MODES
                      and (allowed is None or name in allowed))

    def _direct_preload_policy(self, bridged):
        """Return ``(presentation, preload_count)`` for direct presentation, or ``None`` when disabled."""
        presentation = getattr(self.profile, 'presentation', None)
        preload_count = getattr(presentation, 'host_preload_count', None)
        direct_all = bool(getattr(presentation, 'direct_host_tools', False))
        thinking = bool(getattr(self.profile, 'preserves_thinking', False))
        # Unlisted self-hosted / OpenAI-compatible models (openai-chat dialect with neutral presentation,
        # revision == 0, non-thinking) default to preloading up to 5 relevant host tools (ADR 0119).
        if (preload_count is None and not direct_all and not thinking
                and (presentation is None or getattr(presentation, 'revision', 0) == 0)
                and getattr(self.profile, 'dialect', None) == 'openai-chat'
                and getattr(self, '_catalog', None) is not None):
            preload_count = 5
        if not bridged or (preload_count is None and (not direct_all or thinking)):
            return None
        return presentation, preload_count

    def _direct_candidate_order(self, bridged, preload_count, presentation):
        """Order bridged host tool names for direct presentation, returning ``(ordered, asked)`` or ``None``."""
        mb = _mb()
        ranked = sorted(bridged)
        catalog = getattr(self, '_catalog', None)
        if preload_count is not None:
            if catalog is None:
                return None
            ranked = catalog.preload(
                self._catalog_owner, self._catalog_task,
                hints=getattr(self, '_catalog_hints', ()),
                frequent=presentation.frequent_host_tools)
        elif catalog is not None:
            # A full table puts the tools the task names or matches first, then
            # the rest in sorted order. Sorted alone, the browser and earlier
            # connectors filled the bound and connector.gitlab was left out of
            # a GitLab review; Qwen answered without searching (iteration 541).
            ranked = list(dict.fromkeys([*catalog.preload(
                self._catalog_owner, self._catalog_task,
                hints=getattr(self, '_catalog_hints', ()),
                frequent=presentation.frequent_host_tools), *ranked]))
        # ADR 0266: a question often names no provider, and a model that cannot see the tool of a host-run
        # provider writes the call out as text (dev, 2026-11-06).
        # ADR 0260: the roster note names message_agent, and behind tool search Haiku 5.5 called it without
        # its schema, as {"agent": <name>}, and every send was refused (dev, 2026-11-12).
        from ..tool_provenance import provider_host_entry
        providers = [name for name in bridged
                     if name == mb.AGENT_MESSAGE_TOOL or provider_host_entry(self.host_tools[name])]
        # The reader of the skills that this turn's index lists comes first.
        reads = {row.get('read') for row in getattr(self, '_skill_index', ())}
        readers = [name for read, name in (('catalog', 'catalog_skills.view'), ('attached', 'attached_skills.view'),
                                           ('platform', 'attached_skills.view'))
                   if read in reads and name in bridged]
        # The tools of a family that the task names come before the providers.
        named = mb._task_families(getattr(self, '_catalog_task', None))
        asked = [name for name in dict.fromkeys([*ranked, *sorted(bridged)]) if mb._tool_family(name) in named]
        # app.run comes before app.publish, which sorts first.
        private = [name for name in ('app.run',) if name in bridged]
        # A goal's run that cannot see its report tool would end as a run with no progress.
        report = [name for name in (mb.GOAL_TOOL,) if name in bridged]
        return list(dict.fromkeys([*report, *readers, *private, *asked, *providers, *ranked])), asked

    @staticmethod
    def _fit_direct_declaration(combined, full_decl):
        """Fit ``full_decl`` or its compact copy into ``combined`` within the round bounds."""
        mb = _mb()
        candidate = combined + [full_decl]
        if len(candidate) > mb.MAX_DECLARED_TOOLS:
            return None, True
        try:
            mb.bounded_model_json(candidate, mb._round_tool_bytes())
            return (candidate, full_decl), False
        except mb.ProviderDenied:
            compact = mb._compact_declaration(full_decl)
            if compact is full_decl:
                return None, False
            candidate = combined + [compact]
            try:
                mb.bounded_model_json(candidate, mb._round_tool_bytes())
            except mb.ProviderDenied:
                return None, False
            return (candidate, compact), False

    def _directly_presented(self, declared, bridged):
        """ADR 0111 direct presentation: the bridged host tools a family's
        model is shown by their own declarations.

        The guest still reaches them only through its tool_call wrapper, so a
        direct call is rewritten to that exact wrapper before review. When the
        whole table exceeds the declaration bounds, the tools that fit are
        declared in their sorted order and the rest stay reachable through
        tool_search; an all-or-nothing rule deferred every host tool for a
        member with a larger connector table (iteration280).
        """
        mb = _mb()
        policy = self._direct_preload_policy(bridged)
        if policy is None:
            self._direct_declarations = {}
            return frozenset()
        presentation, preload_count = policy
        combined, presented, chosen_decls = list(declared), [], {}
        # ADR 0263: a remote MCP tool on the host table can already be declared from its guest stub.
        bridged = [name for name in bridged if name not in {item['function']['name'] for item in declared}]
        if not bridged:
            return frozenset()
        ordered_info = self._direct_candidate_order(bridged, preload_count, presentation)
        if ordered_info is None:
            return frozenset()
        ordered, asked = ordered_info
        # Explicitly named connector families may extend past preload_count by up to asked_overflow_limit.
        asked_overflow_limit = 6
        asked_overflow = 0
        for name in ordered:
            over_count = preload_count is not None and len(presented) >= preload_count
            is_connector = name.startswith(('connector.', mb.PROXY_MCP_PREFIX))
            if over_count:
                if preload_count == 0 or name not in asked:
                    continue
                if is_connector:
                    if asked_overflow >= asked_overflow_limit:
                        continue
                elif mb._tool_family(name) != 'browser':
                    continue
            if name not in bridged:
                continue
            fitted, at_limit = self._fit_direct_declaration(combined, self.host_tools[name]['declaration'])
            if at_limit:
                break
            if fitted is None:
                continue
            combined, chosen = fitted
            presented.append(name)
            chosen_decls[name] = chosen
            if over_count and is_connector:
                asked_overflow += 1
        self._direct_declarations = chosen_decls
        return frozenset(presented)

    @staticmethod
    def _wrapped_direct_call(call, declared):
        """The guest's tool_call wrapper for one directly presented host tool."""
        mb = _mb()
        wrapper = next(item for item in declared if item['function']['name'] == 'tool_call')
        entry = {'name': call['name'], 'arguments': mb.deepcopy(call['arguments'])}
        array = 'calls' in wrapper['function']['parameters'].get('properties', {})
        return {'type': 'tool_call', 'id': call['id'], 'name': 'tool_call',
                'arguments': {'calls': [entry]} if array else entry}

    def host_web_tool(self, channel, call, *, cancelled=None):
        """ADR 0259: one web tool of a host-loop turn, with no computer. The reply is the tool result."""
        mb = _mb()
        if cancelled is not None and cancelled.is_set():
            return ''
        grant = self.check(channel)
        if self.host_web_tools_factory is None:
            raise mb.ProviderDenied('Web search is not available in this turn.')
        lock = getattr(self, '_host_web_tools_lock', None)
        if lock is None:
            tools = self._host_web_tools
            if tools is None:
                tools = self._host_web_tools = self.host_web_tools_factory()
        else:
            with lock:
                tools = self._host_web_tools
                if tools is None:
                    tools = self._host_web_tools = self.host_web_tools_factory()
        return tools.run(grant, call['name'], call['arguments'], cancelled=cancelled)

    def _web_search_offered(self, declared):
        """ADR 0080: whether this round offers web_search, declared or through the catalog."""
        catalog = getattr(self, '_catalog', None)
        return (any(tool['function']['name'] == 'web_search' for tool in declared)
                or catalog is not None and catalog.offers('web_search'))

    def _note_correction(self, entry):
        """Count every follow-through finding; the run report lists the first 8."""
        self.follow_through_count += 1
        self.follow_through_kinds.add(entry['kind'])
        if len(self.follow_through_corrections) < 8:
            self.follow_through_corrections.append(entry)

    def _model_corrections_spent(self, grant, round_number):
        """Whether this turn took as many corrections as its model's administrator allows.
        Read from the ledger, so a reconnected worker decides the same way."""
        limit = getattr(self, 'model_correction_limit', None)
        if limit is None:
            return False
        return self.ledger.correction_count(grant, round_number) >= limit

    def _file_show_offered(self, declared, bridged):
        """ADR 0145: whether this round offers file.show, declared, bridged or through the catalog."""
        mb = _mb()
        catalog = getattr(self, '_catalog', None)
        return (mb.FILE_SHOW in bridged or any(tool['function']['name'] == mb.FILE_SHOW for tool in declared)
                or catalog is not None and catalog.offers(mb.FILE_SHOW))

    def _bridged_tool_guidance(self, names):
        """Names and one-line summaries only; the schemas stay deferred."""
        mb = _mb()
        if getattr(self, '_catalog', None) is not None:
            issues = getattr(self, '_catalog_hint_issues', 0)
            publication = (
                'To run a workspace web server for the member alone, use the built-in app.run tool; nothing is '
                'shared and no approval is needed. To share one with other people, use app.publish. '
                'Describe its schema and submit the exact restart command, working folder, and port. '
                'It creates a pending request, not a public app; the user must approve its card. '
                'Do not invent a public URL. Guest DNS, outbound access, and installed tunnel programs '
                'do not determine this inbound publication capability.\n'
                # An interactive page needs no server; its own request names the page.
                + ('An interactive page (a .page.json shown with file.show) needs no server: to publish one, '
                   'call page.publish with its path, and the user confirms under your reply.\n'
                   if self._catalog.offers('page.publish') else '')
                if self._catalog.offers('app.publish') else
                'App publication is not offered for this turn. The platform supports built-in app '
                f"publishing, but {mb.wording('publish_limits')} may prevent its use. "
                'Report the current limitation and ask an administrator to check it; do not claim the '
                'platform has no publishing feature or suggest external tunnels as a way around the restriction.\n')
            return ('\n\n# Available host capabilities\n'
                    'Use tool_search and tool_call for deferred tools; skip tool_describe when tool_search '
                    'already returned parameters (or call tool_describe directly if you already know an exact '
                    'tool name from the manifest). '
                    'Search the eligible catalog before declaring a host capability unavailable; '
                    'guest shell checks cannot establish which host tools are offered.\n'
                    + self._catalog.manifest(self._catalog_owner)
                    + '\n' + publication
                    + (f'\nIgnored {issues} unavailable or invalid preload hints.\n' if issues else ''))
        if not names:
            return ''
        lines = []
        for name in names:
            function = self.host_tools[name]['declaration'].get('function', {})
            summary = ' '.join(str(function.get('description', '')).split())
            summary = summary.split('. ')[0].rstrip('.')
            if len(summary) > mb.BRIDGED_SUMMARY_CHARS:
                summary = summary[:mb.BRIDGED_SUMMARY_CHARS - 3].rstrip() + '...'
            lines.append(f'- {name}' + (f': {summary}.' if summary else ''))
        return ('\n\n# Tools reachable through tool_search\n'
                'These host tools are connected for this turn but are not attached directly. '
                'Find one with tool_search (and call tool_describe only if parameters were omitted), '
                'then run it with tool_call. '
                'Never say one of them is unavailable without searching for it first.\n'
                + '\n'.join(lines))

    def _skill_discovery_guidance(self, declared, bridged, bot_tools):
        mb = _mb()
        names = {tool['function']['name'] for tool in declared} | set(bridged)
        catalog = getattr(self, '_catalog', None)
        if catalog is not None:
            names.update(name for name in ('attached_skills.list', 'attached_skills.view',
                                            'catalog_skills.search', 'catalog_skills.view')
                         if catalog.offers(name))
        # The pinned bridge defers these native tools; the turn's catalog holds them.
        # Match the existing local-surface and bot checks.
        if mb.TOOL_SEARCH_BRIDGE_NAMES <= names and names.intersection(mb.PINNED_GUEST_TOOLS):
            names.update(name for name in mb.HUB_INSTALL_TOOLS
                         if bot_tools is None or name in bot_tools)
        if not getattr(self, '_hub_install', False):
            names.difference_update(mb.HUB_INSTALL_TOOLS)
        from ..skill_index import guidance
        from ..workspace_note_tools import folder_guidance
        self._skill_tool_names = names
        host_reads = (bool(getattr(self, 'context_preload', False))
                      and not getattr(self.profile, 'preserves_thinking', False))
        return (guidance(getattr(self, '_skill_index', []), names,
                         local={'skills_list', 'skill_view'} <= names,
                         public={'skills_search', 'skill_install', 'skill_view'} <= names,
                         unread=None if host_reads else (), request='',
                         names_only=self._skill_matches_only())
                + self._provider_guidance()
                + folder_guidance(*getattr(self, '_folders', ((), True))))

    def _skills_to_read_first(self, names):
        """A model that keeps its thinking has no host opening round, so no commanded or
        matched skill is read for it. Name them in the instructions; None where the host reads them."""
        if not getattr(self.profile, 'preserves_thinking', False):
            return None
        if self.context_preload and self.assistant is None:
            return None  # The host reads them in its opening round, and the model gets their text.
        from ..skill_index import commanded, matched
        rows = getattr(self, '_skill_index', [])
        chosen = commanded(rows, getattr(self, '_skill_request', ''), names)
        chosen += [row for row in matched(rows, getattr(self, '_skill_request', ''), names) if row not in chosen]
        return [row['name'] for row in chosen]

    def _provider_guidance(self):
        """The provider guidance of the ``answers`` of a connector kind; none without one."""
        from ..connector_manifest import turn_answers
        answers = turn_answers()
        if answers is None:
            return ''
        return answers.provider_guidance(self._answer_providers(set(self._proxy_families)),
                                         getattr(self, '_skill_index', []), self.host_tools or (),
                                         getattr(self, '_source_choice', None))

    def _turn_source_choice(self, grant, context):
        """The source choice of the ``answers`` of a connector kind; None without one."""
        from ..connector_manifest import turn_answers
        answers = turn_answers()
        return None if answers is None else answers.source_choice(self, grant, context)

    def _own_note(self, grant):
        """The agent's own note on the host, read once for the turn's opening choices."""
        if getattr(self, '_own_note_text', None) is None:
            self._own_note_text = self.note_session.note_read(grant, 'memory') or ''
        return self._own_note_text

    def _note_folders(self, grant, bot):
        """The turn's folders, and whether the host read the agent's own note for them.
        A room turn has a fresh computer with none of the member's files, so it gets none."""
        mb = _mb()
        from ..workspace_note_tools import note_folders, turn_folders
        if self._room_turn or not isinstance(bot, dict) or not isinstance(bot.get('memory'), str):
            return (), True
        noted, known = (), False
        if self.host_notes:
            try:
                noted, known = note_folders(self._own_note(grant)), True
            except mb.ProviderDenied:
                pass
        return turn_folders(noted, bot['memory'], bot.get('name') or ''), known

    def _answer_providers(self, families):
        """The providers of a turn that the ``answers`` of a connector kind name; none without one."""
        from ..connector_manifest import turn_answers
        answers = turn_answers()
        return () if answers is None else answers.turn_providers(
            self.host_tools, families, getattr(self, '_skill_index', []), getattr(self, '_catalog', None),
            self._provider_connected)

    def _resolve_tool_search_call(self, call, bot_tools=None, direct_tools=(), proxy_stubs=frozenset()):
        """Resolve the generic bridge call or return a safe local-tool correction.

        ADR 0230: a tool_call naming an admitted proxy MCP tool that the guest registered
        this turn (``proxy_stubs``) resolves to that tool, directly declared or not; the guest's
        own MCP client runs it, and the route proxy guards it."""
        mb = _mb()
        if call['name'] != 'tool_call':
            return call, None
        arguments = mb.single_tool_search_call(call['arguments'])
        if arguments is None:
            return call, (
                'Tool routing error: this invocation ran nothing. Call exactly one deferred tool '
                'at a time using the declared tool_call schema. Use name and an arguments object; '
                'when the schema has calls, put exactly one {name, arguments} entry in that array. '
                'Do not add other wrapper fields. Read the target schema with tool_describe if needed.')
        name = arguments['name']
        if name in proxy_stubs and name in self._proxy_mcp_admitted(bot_tools):
            return ({'type': 'tool_call', 'id': call['id'], 'name': name,
                     'arguments': mb.deepcopy(arguments['arguments'])}, None)
        direct_tools = set(direct_tools)
        allowed = None if bot_tools is None else set(bot_tools)
        host_tools = self.host_tools or {}
        deferred_local = mb.DEFERRED_LOCAL_GUEST_TOOLS
        # tool_call nested inside tool_call names no tool; it is corrected
        # like an unknown name rather than failing the turn.
        if name == 'tool_call' or (name not in host_tools and name not in deferred_local
                                   and name not in direct_tools):
            # An unknown name runs nothing either way. A correction the model
            # can read lets it look the tool up; failing the turn ended a
            # member's browser turn after its navigate had run (iteration 337,
            # 2026-09-27). The text never echoes the name.
            self.tool_routing_reasons.append('unknown-name')
            return call, (
                'Tool routing error: no tool with that name is available through tool_call. '
                'Nothing ran. Call a tool in your tool list directly by its listed name; '
                'use tool_search only for a tool that is not listed.'
                + self._listed_spelling(name, host_tools, deferred_local, direct_tools, allowed))
        if name != 'tool_call' and name in direct_tools:
            return call, (
                f'Tool routing error: {name} is already available directly. '
                f'Call {name} directly instead of tool_call. Nothing ran.')
        if name in mb.HUB_INSTALL_TOOLS and not getattr(self, '_hub_install', False):
            # Off unless the company turned it on; nothing ran, and the
            # model is pointed at the skills the platform offers instead.
            self.tool_routing_reasons.append('hub-install-off')
            return call, mb.HUB_INSTALL_OFF
        local_surface = bool(direct_tools - mb.TOOL_SEARCH_BRIDGE_NAMES)
        if (name in deferred_local
                and (allowed is None and local_surface
                     or allowed is not None and name in allowed)):
            return ({'type': 'tool_call', 'id': call['id'], 'name': name,
                     'arguments': mb.deepcopy(arguments['arguments'])}, None)
        entry = host_tools.get(name)
        # Either execution mode: a guest-called tool waits for the guest's
        # ``tool.call``; an in-round one runs in this round under its own
        # executor's review, exactly as a directly declared call would.
        if (entry is None or entry['execution'] not in mb.EXECUTION_MODES
                or allowed is not None and name not in allowed):
            from ..denials import NoEffectDiagnosticDenied
            # A tool this bot excludes, or one the bridge cannot run, still
            # fails the turn; the closed reason says which.
            self.tool_routing_reasons.append(
                'bot-excluded' if allowed is not None and name not in allowed
                and (entry is not None or name in deferred_local) else 'not-executable')
            raise NoEffectDiagnosticDenied('tool-not-admitted')
        return ({'type': 'tool_call', 'id': call['id'], 'name': name,
                 'arguments': mb.deepcopy(arguments['arguments'])}, None)

    @staticmethod
    def _listed_spelling(name, host_tools, deferred_local, direct_tools, allowed):
        """Name the one tool this agent may call whose name differs from ``name``
        only by ``_`` for ``.``. A model called ``app_run`` for ``app.run``, was
        told only that no such tool exists, and asked to publish the member's
        private page instead. The text names the listed tool, never the
        model's own string, and the call still runs nothing."""
        if not isinstance(name, str) or len(name) > 128:
            return ''
        listed = set(host_tools) | set(deferred_local) | set(direct_tools)
        if allowed is not None:
            listed &= set(allowed) | set(direct_tools)
        key = name.replace('.', '_')
        near = [tool for tool in listed if tool != name and tool.replace('.', '_') == key]
        return f' Did you mean {near[0]}?' if len(near) == 1 else ''

    @staticmethod
    def _semantic_call(call):
        """The closed call an executor is served: the operation the host
        resolved, without the bridge bookkeeping a deferred call is stored
        with. A strict executor refuses an unknown key, and the write lanes
        are strict by design (iteration 182, 2026-09-23)."""
        return {key: value for key, value in call.items()
                if key not in ('bridge_name', 'bridge_arguments')}

    def _argument_correction(self, name, exc):
        """The no-effect result for connector arguments the family executor refused."""
        mb = _mb()
        guidance = getattr(exc, 'guidance', None)
        correction = {'ran': False, 'refused': 'tool-arguments-invalid',
                      'guidance': guidance if isinstance(guidance, str) and guidance else
                                  'Nothing ran. Call this connector again with operation and only '
                                  'the arguments accepted by that operation.'}
        operations = getattr(exc, 'operations', None)
        if operations:
            # Closed operation names from the connector manifest, never a value.
            correction['operations'] = list(operations)
        names = getattr(exc, 'arguments', None)
        if names:
            # Closed argument names from the connector manifest, never a value.
            correction.update({key: list(value) for key, value in names.items()})
        elif name in (self.host_tools or {}):
            # Include closed schema keys from the tool declaration so the model can recover in one round.
            params = (self.host_tools[name].get('declaration') or {}).get('function', {}).get('parameters') or {}
            props = sorted(params.get('properties') or ())
            if props:
                correction['accepted'] = props
            req = list(params.get('required') or ())
            if req:
                correction['required'] = req
        detail = getattr(exc, 'detail', None)
        if isinstance(detail, str) and detail:
            correction['detail'] = detail
        # Names only, for the worker report: a refused read never reaches
        # the connector's call log, so a turn that gave up on calendar
        # reads left no trace of why (iteration 515).
        self.argument_refusals.append({'tool': name[:128],
                                       **{key: [str(item)[:64] for item in list(value)[:16]]
                                          for key, value in (names or {}).items()
                                          if key in ('missing', 'not_taken')}})
        return mb.json.dumps(correction, sort_keys=True, separators=(',', ':'))

    def _note_refused_result(self, name, content):
        """Record a tool's own no-effect refusal for the run report.

        A Luna meeting brief said the mail write tool refused its operation
        and the run report held nothing about it (iteration 596). Only the
        closed code, a closed attachment reason and the validator's fixed
        sentence are kept; none carries a supplied value.
        """
        mb = _mb()
        refusals = getattr(self, 'argument_refusals', None)
        if refusals is None or len(refusals) >= 32 or '"outcome":"denied"' not in content:
            return
        try:
            value = mb.json.loads(content)
        except ValueError:
            return
        if not isinstance(value, dict) or value.get('code') not in ('invalid-arguments', 'attachment-refused'):
            return
        note = {'tool': name[:128], 'refused': value['code']}
        for key, limit in (('reason', 48), ('detail', 160)):
            if isinstance(value.get(key), str) and value[key].isascii():
                note[key] = value[key][:limit]
        if isinstance(value.get('operations'), list):
            note['operations'] = [str(item)[:64] for item in value['operations'][:16]]
        refusals.append(note)
