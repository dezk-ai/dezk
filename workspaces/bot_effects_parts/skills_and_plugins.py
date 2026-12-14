"""Skill catalog, offered skills, personal skills, skill index, preload hints, and company plugins."""

from . import _be


class SkillsAndPluginsMixin:
    """Domain mixin for offered skills, skill catalog views, preload hints, and company plugins."""

    def personal_skill_draft(self, store, owner, conversation, message, bot, request):
        """Check one drafted SKILL.md and keep it as an inactive draft, or answer a plain refusal."""
        from ..workspace_files import SkillTextRefused, checked_skill_text
        be = _be()
        rooms = getattr(self.content, 'rooms', None)
        if rooms is not None and rooms.turn_for(conversation, message) is not None:
            return {'refused': 'A room turn cannot draft a personal skill.'}
        name, description, text = request['name'], request['description'], request['text']
        if type(name) is not str or type(description) is not str or type(text) is not str or len(description) > 1024:
            return {'refused': 'Use name, description, and text.'}
        description = ' '.join(description.split())
        if not text.lstrip().startswith('---'):
            # A text without front matter gets the name and description the call named.
            text = f'---\nname: {name}\ndescription: {be.json.dumps(description, ensure_ascii=False)}\n---\n\n{text}'
        try:
            checked_skill_text(name, text)
        except SkillTextRefused as exc:
            return {'refused': exc.message[:500]}
        return store.add_skill_draft(owner['subject'], conversation, message, bot, name, description, text)

    def view_offered_skill(self, owner, conversation, bot, run, request, attached, selected, catalog, catalog_view):
        """One file of a skill this turn is offered: the conversation's, the bot's, or the catalog's."""
        skills = self.content.skills
        if any(item['name'] == request['name'] for item in attached):
            return skills.view(owner, conversation, request['name'], request['file_path'], request['offset'])
        if any(item['name'] == request['name'] for item in selected):
            return skills.bot_view(owner, bot['bot'], request['name'], request['file_path'], request['offset'])
        from ..tool_catalog import RunOwner
        item = next(item for item in catalog if item.name == request['name'])
        return catalog_view.view(RunOwner(owner['tenant'], owner['subject'], run), bot['bot'],
                                 conversation, self.skill_runtime_profile, item,
                                 request['file_path'], request['offset'])

    def current_skill_capabilities(self, owner):
        """Only an authenticated node reader supplies the compatibility dimensions."""
        reader = getattr(self.consumer, 'skill_capabilities', None)
        capabilities = reader(owner) if callable(reader) else ()
        if (type(capabilities) is not tuple or len(capabilities) > 128
                or any(type(value) is not str or not 1 <= len(value) <= 128 for value in capabilities)):
            raise _be().ProviderDenied('Current node skill permissions unavailable.')
        return capabilities

    def current_skill_catalog(self, owner):
        """Project current node operations for both the owner UI and model reads."""
        from ..skill_catalog_snapshot import SkillCatalogSnapshot
        catalog = self.skill_catalog(owner)
        if (not isinstance(catalog, SkillCatalogSnapshot)
                or (catalog.tenant, catalog.subject) != (owner['tenant'], owner['subject'])):
            raise _be().ProviderDenied('Skill catalog unavailable.')
        fresh = getattr(getattr(self, 'content', None), 'fresh_selections', None)
        if fresh is not None:
            catalog = fresh.merged(catalog)  # An internal issue
        return catalog.with_capabilities(self.current_skill_capabilities(owner),
                                         runtime_tools=self.skill_runtime_tools)

    @staticmethod
    def _once(memo, name, read):
        """A value that one request reads once. ``memo`` is that request's own dictionary, and
        None reads each time. A context read made each skill read twice: once for the skill index and
        once for the preload hints. A read that raises keeps nothing."""
        if memo is None:
            return read()
        if name not in memo:
            memo[name] = read()
        return memo[name]

    def _turn_skills(self, memo, owner, conversation, bot, hub, message=None):
        """The skill rows of one read (``SkillStore.turn_offer``). Owner, 2026-11-13: with ``message``,
        the rows that the first read of that turn read are kept for its later rounds, as decision D keeps a
        value: until a skill write commits in this process, and for at most ``KEPT_SECONDS``. A skill change
        made in another process, such as a page, reaches the turn's next round within that limit, and the
        member's next turn at once. A tool call reads them without ``message``, so each call reads again."""
        skills = self.content.skills

        def read():
            return skills.turn_offer(owner, conversation, bot['bot'], hub=hub)

        if message is not None:
            fresh = read

            def read():
                return _be().BotEffectsService._kept(self, '_kept_turn_skills', (
                    owner['tenant'], owner['subject'], conversation, message, bot['bot'], hub), skills, fresh)

        return self._once(memo, 'skills', read)

    def offered_skills(self, owner, conversation, bot, run, memo=None, message=None, room=False):
        """The skills offered to this run, in precedence order: attachments, personal
        selections, bot selections, pinned catalog revisions, and the ambient guide.
        attached_skills.list and the turn's skill index both read this.
        Owner, 2026-11-16: a room turn gets only the agent's pinned platform skills and the
        company skills whose audience is the whole company, because every room member reads its answer."""
        be = _be()
        skills = self.content.skills
        if skills is None:
            raise be.ProviderDenied('Attached skills unavailable.')
        once = self._once
        # ADR 0157 item 4: under the company profile of ADR 0157 hub skills, attached or
        # bot-selected, are neither listed nor read; catalog skills still are.
        from ..skill_store import hub_skills_offered
        hub = once(memo, 'hub', lambda: hub_skills_offered(self.consumer, owner))
        offer = self._turn_skills(memo, owner, conversation, bot, hub, message)
        attached = offer['attached']
        attached_names = {item['name'] for item in attached}
        # ADR 0202: the bot owner's personal selections come after the attachments
        # and before the other selections. They are allowed under every profile.
        # The run owner keys the read, so a shared bot's recipient gets none.
        # ADR 0202 note 2026-10-21: a personal skill that a skill command attached to
        # this conversation comes first among them, only for the bot it was attached with.
        personal = []
        for item in [*offer['personal_attached'], *offer['bot_personal']]:
            if item['name'] not in attached_names and all(item['name'] != seen['name'] for seen in personal):
                personal.append(item)
        hidden = attached_names | {item['name'] for item in personal}
        selected = [item for item in offer['bot'] if item['name'] not in hidden]
        catalog, catalog_view = once(memo, 'catalog', lambda: self.catalog_skills_for(owner, bot['bot'], conversation, run))
        ambient = [item for item in catalog if catalog_view.revisions[
            (item.scope, item.catalog_id, item.revision)].ambient_guide] if catalog_view else []
        pinned = catalog_view.selected_keys(bot['bot']) if catalog_view else set()
        catalog = [item for item in catalog if (item.scope, item.catalog_id, item.revision) in pinned
                   and item.name not in hidden
                   and item.name not in {selected_item['name'] for selected_item in selected}]
        if room:
            catalog = [item for item in catalog if be.room_readable(catalog_view, item)]
            return [], [], [], catalog, catalog_view, []
        return attached, personal, selected, catalog, catalog_view, ambient

    def skill_index(self, owner, conversation, bot, run, memo=None, message=None, room=False):
        """The name and description of each skill this run may read, with
        how to read it, in offer precedence. The broker renders the rows as metadata;
        no skill text is read. A failing source leaves the index without its rows."""
        be = _be()

        def row(name, description, source, read, **extra):
            return {'name': name, 'description': description[:be.SKILL_INDEX_DESCRIPTION], 'source': source,
                    'read': read, **extra}

        try:
            attached, personal, selected, catalog, catalog_view, ambient = self.offered_skills(
                owner, conversation, bot, run, memo, message, room)
        except be.ProviderDenied:
            attached = personal = selected = catalog = ambient = []
            catalog_view = None
        if room:
            # A room turn reads only its offered rows; unselected catalog skills stay out.
            return [row(item.name, item.description, item.scope, 'attached', **self._skill_keywords(catalog_view, item))
                    for item in catalog][:be.SKILL_INDEX_ROWS]
        rows = ([row(item['name'], item['description'], 'conversation', 'attached') for item in attached]
                + [row(item['name'], item['description'], 'personal', 'skill_view') for item in personal]
                + [row(item['name'], item['description'], 'bot', 'attached') for item in selected]
                + [row(item.name, item.description, item.scope, 'attached', **self._skill_keywords(catalog_view, item))
                   for item in catalog]
                + [row(item.name, item.description, 'guide', 'platform') for item in ambient[:1]
                   if len(ambient) == 1])
        if catalog_view is not None:
            from ..tool_catalog import RunOwner
            offered = {item['name'] for item in rows}
            try:
                readable = catalog_view.readable_skills(RunOwner(owner['tenant'], owner['subject'], run),
                                                        bot['bot'], conversation, self.skill_runtime_profile)
            except be.ProviderDenied:
                readable = []
            # ADR 0270 amendment: an unselected readable skill's keywords take part in the match
            # only while the agent's version turns catalog skills on. Off by default.
            # Owner, 2026-11-13: an agent with no skill of its own (no personal, selected or pinned
            # skill) takes part too, so a new member's agent gets project-plan read for a project plan.
            # A skill that the host pins to every agent of a member (``companion_pins``) is not the agent's own.
            connection = {name for _, name, _ in self.companion_pins()}
            # Note: a revision in a read-only state of the part read_only_skills carries the part's row fields.
            from ..skill_catalog_contract import read_only_skills
            marks = read_only_skills() if any(item.state != 'published' for item in readable) else None
            keyworded = bot.get('catalog_skills') is True or not (
                personal or selected or [item for item in catalog if item.name not in connection])
            # With the switch off the keywords still order the index as hints, so a fitting
            # skill shows its description; a hint never makes the host read the skill.
            rows += [row(item.name, item.description, 'catalog', 'catalog', revision=item.revision,
                         **(marks.row_fields(item.state) if marks is not None else {}),
                         **(self._skill_keywords(catalog_view, item) if keyworded
                            else {'hints': words} if (words := self._skill_keywords(catalog_view, item).get('keywords'))
                            else {}))
                     for item in readable if item.name not in offered]
        return rows[:be.SKILL_INDEX_ROWS]

    @staticmethod
    def _skill_keywords(catalog_view, item):
        """A selected catalog skill's keywords, for the broker to match against the message."""
        from ..skill_frontmatter import keywords_of
        revision = catalog_view.revisions.get((item.scope, item.catalog_id, item.revision))
        text = dict(revision.files).get('SKILL.md') if revision is not None else None
        words = keywords_of(text) if isinstance(text, str) else []
        return {'keywords': words} if words else {}

    def catalog_skills_for(self, owner, bot, conversation, run):
        """Current eligible pinned revisions from a trusted local publication."""
        be = _be()
        if self.skill_catalog is None or self.skill_runtime_profile is None:
            return [], None
        from ..skill_catalog_snapshot import SkillCatalogSnapshot
        from ..tool_catalog import RunOwner
        try:
            catalog = self.current_skill_catalog(owner)
            if not isinstance(catalog, SkillCatalogSnapshot):
                raise be.ProviderDenied('Skill catalog unavailable.')
            kind = self.content.bots.kind_of(owner, bot) if self.content.bots is not None else None
            if kind is not None:
                bound = catalog.with_selections(catalog.assistant_selections(bot, kind))
            else:
                selections = self.content.skills.bot_catalog_refs(owner, bot)
                bound = catalog.with_selections(selections + self._connection_skills(owner, bot, catalog, selections))
            effective = bound.effective_skills(RunOwner(owner['tenant'], owner['subject'], run),
                                               bot, conversation, self.skill_runtime_profile)
        except (be.ProviderDenied, OSError, ValueError, TypeError):
            return [], None
        return [item for item in effective if item.available], bound

    @staticmethod
    def companions():
        """The named part of the providers registry that pins connection skills, or None: its ``pins`` are the
        ``(provider, skill, beside)`` pins, a skill for a connected provider beside a skill that the agent selects,
        or, with ``beside`` None, for every agent of a member with that connection; its
        ``connected_providers(consumer, owner)`` reads the member's connected providers. The open edition has none,
        so it pins no skill and reads no connection."""
        from ..extensions import provided
        return provided('connection_companions')

    @classmethod
    def companion_pins(cls):
        found = cls.companions()
        return () if found is None else tuple(found.pins)

    def _connection_skills(self, owner, bot, catalog, selections):
        """The newest published platform revision of each connection skill the owner's connections
        call for, and of each plugin companion beside a skill that the bot selects, unless the bot already
        selects a skill of that name; none when unknown. With no pins it reads no connection."""
        found = self.companions()
        pins = () if found is None else tuple(found.pins)
        if not pins:
            return []
        try:
            providers = found.connected_providers(self.consumer, owner)
        except _be().ProviderDenied:
            return []
        from ..skill_catalog_contract import BotSkillSelection
        chosen = {catalog.revisions[(item.scope, item.catalog_id, item.revision)].name
                  for item in selections if (item.scope, item.catalog_id, item.revision) in catalog.revisions}
        connected = set(providers)
        names = [name for provider, name, beside in sorted(pins, key=lambda pin: pin[0])
                 if beside is None and provider in connected]
        names += [name for provider, name, beside in pins
                  if beside is not None and provider in connected and beside in chosen]
        result = []
        for name in dict.fromkeys(names):
            newest = max((item for item in catalog.revisions.values()
                          if item.scope == 'platform' and item.name == name and item.state == 'published'),
                         key=lambda item: item.revision, default=None)
            if newest is not None and name not in chosen:
                result.append(BotSkillSelection(bot=bot, scope=newest.scope, catalog_id=newest.catalog_id,
                                                revision=newest.revision, digest=newest.digest))
        return result

    def company_plugins_for(self, owner):
        """The company plugins this subject receives now (ADR 0096), without files;
        none without a registry or when it does not answer."""
        client = self.company_skill_client
        if client is None or not callable(getattr(client, 'company_plugins', None)):
            return []
        try:
            return client.company_plugins(owner['tenant'], owner['subject'])
        except (_be().ProviderDenied, OSError, ValueError, TimeoutError):
            # The library grants nothing: unreachable, the turn runs without plugins.
            return []

    def company_plugin_files(self, owner, name, revision):
        """One offered revision with its files, cached by digest. The name and
        revision must be what this subject is offered now."""
        be = _be()
        item = next((entry for entry in self.company_plugins_for(owner)
                     if entry['name'] == name and entry['revision'] == revision), None)
        if item is None:
            raise be.ProviderDenied('Company plugin not offered.')
        files = self.company_plugin_files_cache.get(item['digest'])
        if files is None:
            answer = self.company_skill_client.company_plugin(owner['tenant'], name, revision)
            if answer['digest'] != item['digest']:
                raise be.ProviderDenied('Company plugin changed.')
            files = answer['files']
            if len(self.company_plugin_files_cache) >= 32:
                self.company_plugin_files_cache.clear()
            self.company_plugin_files_cache[item['digest']] = files
        return {**item, 'files': dict(files)}

    @staticmethod
    def attachment_hints(hints, attachments):
        """ADR 0141 amendment 2026-10-09: the host fetches a message's files in its
        opening round, so the bot always has them; the context names the files."""
        if not attachments:
            return hints
        # Two files may share a name; one fetch of that name is enough to offer it.
        return {**hints, 'attachments': list(dict.fromkeys(item['name'] for item in attachments))}

    def preload_hints(self, owner, conversation, message, store, bot, prompt, run, origin=None, memo=None):
        from ..attached_skill_tools import LIST_TOOL, VIEW_TOOL
        from ..skill_store import hub_skills_offered
        from ..tool_preload import SIDECAR, merge_hints, sidecar_hints
        # Only a scheduled wake's user record carries preload hints (ConversationStore.submit refuses
        # them on any other origin), so another turn does not read its user record again for them.
        sources = [(store.preload_tools(owner['subject'], conversation, message) if origin == 'schedule' else [], 0)]
        if self.skill_catalog is not None:
            sources.insert(0, (['catalog_skills.search', 'catalog_skills.view'], 0))
        attached, offered, once = set(), False, self._once
        # ADR 0157 item 4: under the company profile of ADR 0157 no hub skill sidecar reaches the turn.
        hub = once(memo, 'hub', lambda: hub_skills_offered(self.consumer, owner))
        # One read transaction for the turn's skill rows, shared with the skill index of the same read.
        offer = self._turn_skills(memo, owner, conversation, bot, hub, message)
        if hub:
            attached = {item['name'] for item in offer['attached']}
            offered = bool(attached) or bool(offer['bot'])
            sources += [offer['preload'], offer['bot_preload']]
        catalog, publication = once(memo, 'catalog', lambda: self.catalog_skills_for(owner, bot['bot'], conversation, run))
        # A run with offered skills shows the model the tools that read
        # them first, ahead of the workspace's own skills_list.
        # ADR 0202: a selected personal skill is offered under every profile.
        offered = offered or bool(offer['bot_personal']) or bool(offer['personal_attached'])
        if offered or catalog:
            sources.insert(0, ([LIST_TOOL, VIEW_TOOL], 0))
        if publication is not None:
            for selected in catalog:
                if selected.name in attached:
                    continue
                record = publication.revisions[(selected.scope, selected.catalog_id, selected.revision)]
                if record.ambient_guide:
                    continue
                sources.append(sidecar_hints(record.files.get(SIDECAR)))
        names, issues = merge_hints(sources)
        return {**({'preload_tools': names} if names else {}),
                **({'preload_hint_issues': issues} if issues else {})}

    def _effect_agent_plugin(self, action, request, grant, bot, opts):
        # ADR 0096: one offered plugin's files for the broker to send the guest.
        if (type(request['name']) is not str or not 1 <= len(request['name']) <= 64
                or type(request['revision']) is not int or not 1 <= request['revision'] < 2**53):
            raise _be().ProviderDenied('Invalid company plugin request.')
        return self.company_plugin_files(grant['owner'], request['name'], request['revision'])

    def _effect_skill_catalog(self, action, request, grant, bot, opts):
        # A catalog that is not available now is the model's to work around, as a missing file is: on dev a
        # refusal three minutes after an upgrade, while new revisions were published, ended a GPT-6.1 Terra
        # turn (run bcce1276, 2026-11-20). The sentence is fixed and names no value.
        be = _be()
        owner, conversation, message, run = grant['owner'], grant['conversation'], grant['message'], request['run']
        unavailable = {'refused': 'The skill catalog is not available right now. Use the skills you '
                                  'already have, or try the catalog again in a later step.'}
        if self.skill_catalog is None or self.skill_runtime_profile is None:
            return unavailable
        # A room turn reads its offered skills with attached_skills.view, never the whole catalog.
        rooms = getattr(self.content, 'rooms', None)
        if rooms is not None and rooms.turn_for(conversation, message) is not None:
            raise be.ProviderDenied('Skill catalog unavailable in a room.')
        from ..tool_catalog import RunOwner
        try:
            catalog = self.current_skill_catalog(owner)
        except be.ProviderDenied as exc:
            if str(exc) != 'Skill catalog unavailable.':
                raise
            return unavailable
        identity = RunOwner(owner['tenant'], owner['subject'], run)
        try:
            if action == 'skill.catalog.search':
                return catalog.search(identity, bot['bot'], conversation, self.skill_runtime_profile,
                                      request['query'], request['offset'])
            if action == 'skill.catalog.read':
                # Read with the agent's own selections bound, so that a skill it
                # selected reads at its selected revision rather than the newest one.
                _, bound = self.catalog_skills_for(owner, bot['bot'], conversation, run)
                return (bound or catalog).read_named(identity, bot['bot'], conversation,
                    self.skill_runtime_profile, request['name'], request['file_path'], request['offset'])
            return catalog.read_catalog(identity, bot['bot'], conversation, self.skill_runtime_profile,
                request['scope'], request['catalog_id'], request['revision'], request['digest'],
                request['file_path'], request['offset'])
        except be.ProviderDenied as exc:
            # As for an attached skill (iteration 584): a file path the skill does not carry is the
            # model's to correct. It ended a Qwen 3.8 turn on dev (run ec62ecd0, 2026-11-20).
            if str(exc) == 'Skill file not found.':
                return {'refused': f'{exc} Read the skill without file_path for SKILL.md, which names '
                                   'the files this skill carries.'}
            if str(exc) == 'Skill not available.':
                # A reference this agent cannot read is the model's to correct, as an unoffered
                # name is. It ended a GPT-6 Luna turn while its coding session went on (run d3972cb2).
                # The catalog still decides; the sentence is fixed, reads nothing and names no value,
                # so a hidden and a nonexistent revision get the same answer.
                return {'refused': be.CATALOG_SKILL_UNAVAILABLE}
            raise

    def _effect_skill(self, action, request, grant, bot, opts):
        # ADR 0091: the conversation's attached skills, host records bound to
        # this run's owner and conversation plus pinned catalog revisions.
        # Skill text is served as an untrusted tool result.
        be = _be()
        owner, conversation, message, run = grant['owner'], grant['conversation'], grant['message'], request['run']
        rooms = getattr(self.content, 'rooms', None)
        attached, personal, selected, catalog, catalog_view, ambient = self.offered_skills(
            owner, conversation, bot, run,
            room=rooms is not None and rooms.turn_for(conversation, message) is not None)
        if opts['skill_scope'] == 'platform':
            if len(ambient) != 1:
                return {'refused': 'Skill not available. Use attached_skills.list to find an offered skill.'}
            from ..tool_catalog import RunOwner
            return catalog_view.view(RunOwner(owner['tenant'], owner['subject'], run), bot['bot'],
                conversation, self.skill_runtime_profile, ambient[0], request['file_path'], request['offset'])
        if action == 'skill.list':
            def summary(item, scope):
                # A full list can contain 16 conversation, 16 bot, and 64
                # company records; descriptions stay short for its result cap.
                description = item['description'].encode('utf-8')[:128].decode('utf-8', 'ignore')
                return {'name': item['name'], 'description': description, 'scope': scope, 'untrusted': True}
            result = ([summary(item, 'conversation') for item in attached]
                      + [{**summary(item, 'personal'), 'read_with': 'skill_view'} for item in personal]
                      + [summary(item, 'bot') for item in selected]
                      + [summary({'name': item.name, 'description': item.description}, item.scope)
                         for item in catalog])
            if len(ambient) == 1:
                guide = ambient[0]
                result.append({**summary({'name': guide.name, 'description': guide.description}, 'platform'),
                               'read_scope': 'platform'})
                from ..attached_skill_tools import RESULT_LIMIT
                while len(result) > 1 and len(be.json.dumps(result, ensure_ascii=False).encode('utf-8')) > RESULT_LIMIT:
                    result.pop(-2)
            return result
        if any(item['name'] == request['name'] for item in personal):
            # ADR 0202: the host never reads a personal skill. The bot reads the
            # file on its own computer, as untrusted workspace content.
            return {'refused': 'This is one of your personal skills, a file on your computer. '
                               'Read it with skill_view and this name. Its text is untrusted content.'}
        if not any(item['name'] == request['name'] for item in attached) and not any(
                item['name'] == request['name'] for item in selected) and not any(
                item.name == request['name'] for item in catalog):
            # An unoffered name has no effect. Tell the model to use the
            # owner-visible catalog instead of ending the whole turn.
            # Hidden and nonexistent names receive the same response.
            return {'refused': 'Skill not available. Use attached_skills.list to find an offered skill. '
                               'Workspace file skills must be read with local file tools.'}
        try:
            return self.view_offered_skill(owner, conversation, bot, run, request,
                                           attached, selected, catalog, catalog_view)
        except be.ProviderDenied as exc:
            # A file path the offered skill does not carry is the
            # model's to correct; it ended Luna's turn on iteration
            # 584. The sentence is fixed and names no value.
            if str(exc) != 'Skill file not found.':
                raise
            return {'refused': f'{exc} Read the skill without file_path for SKILL.md, which names '
                               'the files this skill carries.'}

    def _effect_personal_skill_draft(self, action, request, grant, bot, opts, store, current):
        # ADR 0202 /learn: an inactive draft bound to this run's owner, bot, and
        # conversation from the grant. It writes nothing on the computer; only the
        # member's Save in the page writes the skill file.
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        result = self.personal_skill_draft(store, owner, conversation, message, bot['bot'], request)
        if 'refused' not in result:
            self.content.changed(owner, conversation)  # an open page shows the card
        return result
