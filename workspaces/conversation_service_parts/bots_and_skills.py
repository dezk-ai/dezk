"""Agent lifecycle, skill catalogs, and personal/conversation skill handlers for ``ConversationService``."""

from . import _cs

_KIND_UNSET = object()


class BotAndSkillMixin:
    """Bot management, run bot selection, assistant calls, and skill attachments."""

    def catalog_for(self, owner, bot, *, kind=_KIND_UNSET, selections=None):
        """Bind locally published revisions to this owner's current selections."""
        cs = _cs()
        from ..skill_catalog_snapshot import SkillCatalogSnapshot
        if self.skill_catalog is None or self.skill_runtime_profile is None or self.skills is None:
            raise cs.ProviderDenied('Skill catalog unavailable.')
        catalog = self.skill_catalog(owner)
        if not isinstance(catalog, SkillCatalogSnapshot):
            raise cs.ProviderDenied('Skill catalog unavailable.')
        catalog = self.fresh_selections.merged(catalog)
        if kind is _KIND_UNSET:
            kind = self.bots.kind_of(owner, bot) if self.bots is not None else None
        if kind is not None:
            chosen = catalog.assistant_selections(bot, kind)
        elif selections is not None:
            chosen = selections
        else:
            chosen = self.skills.bot_catalog_refs(owner, bot)
        return catalog.with_selections(chosen)

    def _assistant_bot_skills(self, owner, bot):
        """The Skills tab of an assistant bot: what its member chose, for reading. The identifier
        names no revision, so the page offers no update here."""
        cs = _cs()
        from ..tool_catalog import RunOwner
        try:
            effective = self.catalog_for(owner, bot).effective_skills(
                RunOwner(owner['tenant'], owner['subject'], str(cs.uuid4())), bot, None, self.skill_runtime_profile)
        except (cs.ProviderDenied, OSError, ValueError, TypeError):
            return []
        return [{'name': item.name, 'description': item.description, 'identifier': f'assistant:{item.name}',
                 'source': item.scope, 'trust_level': 'verified', 'scan_verdict': 'safe', 'digest': item.digest,
                 'selected': 0.0, 'unavailable': False} for item in effective if item.available]

    def carry_skills(self, owner, store, previous, conversation, bot):
        """A context reset keeps the previous conversation's attachments (ADR
        0122, 2026-10-02). The source must be this owner's conversation with the
        same bot; any other source copies nothing, as a missing one does, so the
        reset reveals nothing about it. An application guard, not a boundary."""
        if self.skills is None or previous == conversation:
            return []
        if not store.owned(owner['subject'], previous):
            return []
        default = (self.default_bot(owner)
                   if self.bots is not None and self.platform_bot_version is not None else None)
        if (store.bot_of(owner['subject'], previous) or default) != (bot or default):
            return []
        return self.skills.carry(owner, previous, conversation)

    def default_bot(self, owner):
        """A member's default agent stays until ``erase_member_records`` deletes it, which
        forgets it here too, so its identifier is kept after the first answer. Later calls skip the
        bot store's write operation, which every request thread waited for. It grants nothing."""
        cs = _cs()
        if self.bots is None or self.platform_bot_version is None:
            raise cs.ProviderDenied('Agents unavailable.')
        key = (owner['tenant'], owner['subject'], self.platform_bot_version)
        found = self.default_bots.get(key)
        if found is None:
            # A miss and an erase take the lock, so a miss cannot keep an agent that an erase deleted.
            with self.default_bots_lock:
                found = self.default_bots.get(key)
                if found is None:
                    found = self.bots.default(owner, platform_version=self.platform_bot_version)
                    if len(self.default_bots) >= 65536:
                        self.default_bots.clear()
                    self.default_bots[key] = found
        return found

    def _default_bot_if_enabled(self, owner):
        if self.bots is not None and self.platform_bot_version is not None:
            return self.default_bot(owner)
        return None

    def conversation_bot(self, owner, conversation):
        """The bot a conversation runs under: its own, or the owner's default."""
        cs = _cs()
        key = (owner['tenant'], owner['subject'], conversation)
        store = self.open_conversation(owner['tenant'], authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            if not store.owned(owner['subject'], conversation):
                raise cs.ProviderDenied('Content access denied.')
            with self.versions_lock:
                bot = self.conversation_bots.get(key)
            if bot is None:
                bot = store.bot_of(owner['subject'], conversation)
                if bot is not None:
                    with self.versions_lock:
                        self.conversation_bots[key] = bot
                        if len(self.conversation_bots) > 4096:
                            self.conversation_bots = dict(list(self.conversation_bots.items())[-2048:])
        finally:
            store.close()
        return bot if bot is not None else self.default_bot(owner)

    def turn_bot_version(self, owner, conversation):
        """The version a new turn of this conversation runs under (ADR 0052): the
        bot's current version at admission. Refused while the bot is suspended."""
        bot = self.conversation_bot(owner, conversation)
        current = self.bots.current(owner, bot)
        return {'bot': bot, 'bot_version': current['bot_version'], 'name': current['name']}

    def suspend_bot(self, owner, bot, suspended=True):
        """The managed policy's bot-suspend (ADR 0052): dispatch of the bot's
        conversations stops (its versions are refused) and its pending schedules
        expire as bot-suspended; the definition and history remain."""
        cs = _cs()
        if self.bots is None:
            raise cs.ProviderDenied('Agents unavailable.')
        if suspended:
            self.bots.suspend(owner, bot)
            if self.schedules is not None:
                self.schedules.expire_bot(owner, bot, 'bot-suspended')
        else:
            self.bots.resume(owner, bot)
        return True

    def assistant_page_action(self, action, request, owner, content):
        """ADR 0209 phase 2: the run owner's page side of the answered calls.
        Only the owner's own calls are listed or answered; another member's
        call answers not found. A page call is answered with the control
        plane's signed answer, or failed when the control plane did not answer."""
        cs = _cs()
        from ..assistant_contract import AssistantContractError
        if self.bots is None:
            raise cs.ProviderDenied('Assistant calls unavailable.')
        try:
            if action == 'assistant_calls':
                result = {'calls': self.bots.assistant_pending(owner)}
            elif action == 'assistant_result':
                answer = self.bots.assistant_accept(owner, request['answer'])
                result = {'call': answer['call'], 'state': 'answered'}
            else:
                result = {'call': request['call'], 'state': self.bots.assistant_fail(owner, request['call'])}
        except AssistantContractError as error:
            result = {'refused': error.code}
        self.consumer.check(content)
        return result

    def grant_bot(self, owner, conversation, bot_version, run=None):
        """The bot a grant's version belongs to, which must be the conversation's;
        returns the version record (instructions, tools) for the prompt.

        With ``run``, the version is checked (belongs, state, version) at the run's first effect and
        kept for the run (ADR 0052 amendment of 2026-11-12): a suspension refuses the bot's next
        dispatch and does not end a running turn. Ownership is checked with the version, at the run's
        first effect (ADR 0052 amendment of 2026-11-12, ownership): it never moves to another member."""
        cs = _cs()
        if run is None:
            return self.bots.grant_version(owner, self.conversation_bot(owner, conversation), bot_version)
        key = (owner['tenant'], owner['subject'], conversation, run, bot_version)
        with self.versions_lock:
            granted = self.run_versions.get(key)
        if granted is None:
            granted = self.bots.grant_version(owner, self.conversation_bot(owner, conversation), bot_version)
            with self.versions_lock:
                self.run_versions[key] = granted
                if len(self.run_versions) > 4096:
                    self.run_versions = dict(list(self.run_versions.items())[-2048:])
        return cs.json_copy(granted)

    def _handle_run_bot(self, action, request):
        # ADR 0083 amendment 2026-10-11: the host reads the bot an
        # authorized run's conversation runs under, to select its model.
        cs = _cs()
        if set(request) != {'action', 'owner', 'conversation'}:
            raise cs.ProviderDenied('Content operation denied.')
        from ..admission_owner import owner_checked
        owner_checked(request['owner'])
        cs.identifier(request['conversation'])
        bot = self.conversation_bot(request['owner'], request['conversation'])
        # ADR 0209 phase 2: the host builds an assistant turn from the bot's reserved kind.
        # The same read of the bot's row gives the owner's choice of an own browser session.
        kind, own_browser, name = (self.bots.run_facts(request['owner'], bot)
                                   if self.bots is not None and bot is not None else (None, False, None))
        from ..skill_store import deferred_turn_selected
        deferred = bot is not None and deferred_turn_selected(self.consumer, request['owner'], bot)
        # An extension may add fields of its own from the same read of the bot (its display name); the open
        # edition adds none.
        from ..extensions import contribute
        added = contribute('run.bot', bot=bot, name=name)
        if set(added) & {'bot', 'kind', 'deferred', 'own_browser', 'job'}:
            raise cs.ProviderDenied('Content operation denied.')
        return {'bot': bot, **({'kind': kind} if kind is not None else {}),
                **({'deferred': True} if deferred else {}), **({'own_browser': True} if own_browser else {}),
                # ADR 0316: a background job's own conversation, so its run uses the model of the agent's jobs.
                **({'job': True} if self.schedules is not None and self.schedules.agent_job_conversation(
                    request['owner'], request['conversation']) else {}),
                **added}

    def _handle_skill_install_prepare(self, action, request, owner, content):
        cs = _cs()
        from ..skill_install_contract import install_identifier_checked, install_request_text
        from ..skill_store import hub_install_offered
        install_identifier_checked(request['identifier'])
        cs.identifier(request['conversation'])
        bot = self.conversation_bot(owner, request['conversation'])
        if self.bots is None:
            raise cs.ProviderDenied('Skill installation is unavailable for this agent.')
        self.bots.require_owner(owner, bot)
        current = self.bots.current(owner, bot)
        if (not {'tool:terminal', 'tool:file'} <= set(self.skill_runtime_tools)
                or not hub_install_offered(self.consumer, owner)):
            raise cs.ProviderDenied('Public skill installation is unavailable for this company or computer.')
        if current['tools'] is not None and 'skill_install' not in current['tools']:
            raise cs.ProviderDenied('This agent does not offer public skill installation.')
        self.consumer.check(content)
        return {'text': install_request_text(request['identifier'])}

    def _handle_bot_action(self, action, request, owner, content):
        # The owner's bots (ADR 0052): host records, no conversation key.
        cs = _cs()
        if (action in ('bot_share', 'bot_unshare') and self.capabilities is not None
                and not self.capabilities['shared_publication']):
            raise cs.ProviderDenied('Agent sharing is unavailable in this profile.')
        if self.bots is None:
            if action == 'turn_bot':
                # A service without bots: the pinned version is every turn's.
                # A refusal below (suspended, deleted, unshared) is a denial the
                # host must not confuse with this, so it is an answer, not an error.
                return {'bot': None, 'bot_version': None, 'name': None}
            raise cs.ProviderDenied('Agents unavailable.')
        self.default_bot(owner)
        if action == 'bots':
            # ADR 0209 phase 2: the trusted chat edge names the assistant kinds that the
            # control plane published for this member; each is created once, here.
            assistants = request.get('assistants', [])
            if assistants:
                self.bots.ensure_assistants(owner, assistants)
            result = self.bots.list(owner, assistants=tuple(assistants))
        elif action == 'bot_create':
            result = self.bots.create(owner, name=request['name'], instructions=request['instructions'],
                                      tools=request.get('tools'), icon=request.get('icon'))
        elif action == 'bot_update':
            result = self.bots.update(owner, request['bot'], name=request['name'], instructions=request['instructions'],
                                      **({'tools': request['tools']} if 'tools' in request else {}),
                                      **({'icon': request['icon']} if 'icon' in request else {}))
        elif action == 'bot_catalog_skills':
            # ADR 0270 amendment: a new version; its turns match unselected catalog skills.
            result = self.bots.update(owner, request['bot'], catalog_skills=request['on'])
        elif action == 'bot_own_browser':
            # ADR 0300 amendment, rule A4: the agent's later automated turns use its own session.
            result = self.bots.set_own_browser(owner, request['bot'], request['on'])
        elif action == 'bot_job_spend':
            # ADR 0316: the agent's later background jobs get this spend limit.
            result = self.bots.set_job_spend(owner, request['bot'], request['micros'])
        elif action == 'bot_delete':
            result = self.bots.delete(owner, request['bot'])
            if self.schedules is not None:
                self.schedules.expire_bot(owner, request['bot'], 'bot-deleted')
                self.remove_deleted_agent_jobs(owner, request['bot'])
            store = self.open_conversation(owner['tenant'], authorize=lambda *args: False,
                                           resolve_key=lambda *args: None)
            try:
                store.delete_memory_capture(owner['subject'], request['bot'])
            finally:
                store.close()
        elif action == 'bot_share':
            # ADR 0010 row 3: the definition only, with a named subject of the
            # tenant; the recipient runs it on their own computer.
            result = self.bots.share(owner, request['bot'], request['subject'])
        elif action == 'bot_unshare':
            result = self.bots.unshare(owner, request['bot'], request['subject'])
        elif action == 'bot_proposal':
            # ADR 0052 amendment 2026-10-08: only the bot's owner sees or applies it.
            result = self.bots.instruction_proposal(owner, request['proposal'])
        elif action == 'bot_proposal_decide':
            if request['decision'] not in ('approve', 'decline'):
                raise cs.ProviderDenied('Invalid proposal decision.')
            result = self.bots.decide_instruction_proposal(owner, request['proposal'],
                                                           request['decision'] == 'approve')
        else:
            cs.identifier(request['conversation'])
            result = self.turn_bot_version(owner, request['conversation'])
            from ..skill_store import deferred_turn_selected
            if deferred_turn_selected(self.consumer, owner, result['bot']):
                # ADR 0243: the page must not start this agent's computer while the member types.
                result = {**result, 'computer_on_demand': True}
        self.consumer.check(content)
        return result

    def _handle_bot_personal_skill_action(self, action, request, owner, content):
        # ADR 0202: personal skills are files on the owner's computer; the host keeps
        # only the owner's per-bot selection. They are allowed under every profile.
        cs = _cs()
        if self.skills is None or self.bots is None:
            raise cs.ProviderDenied('Skills unavailable.')
        if action == 'personal_skill_forget':
            result = {'removed': self.skills.personal_forget(owner, request['name'])}
        else:
            self.bots.require_owner(owner, request['bot'])
            if action == 'bot_personal_skills':
                result = self.skills.bot_personal_list(owner, request['bot'])
            elif action == 'bot_personal_select':
                try:
                    result = self.skills.bot_personal_select(owner, request['bot'], request['name'],
                                                             request['description'])
                except cs.SkillRefused as exc:
                    result = {'refused': str(exc)}
            else:
                result = self.skills.bot_personal_remove(owner, request['bot'], request['name'])
        self.consumer.check(content)
        return result

    def _handle_bot_skill_action(self, action, request, owner, content):
        cs = _cs()
        if self.skills is None or self.bots is None:
            raise cs.ProviderDenied('Skills unavailable.')
        self.bots.require_owner(owner, request['bot'])
        assistant = self.bots.kind_of(owner, request['bot'])
        if assistant is not None and action == 'bot_skills':
            result = self._assistant_bot_skills(owner, request['bot'])
        elif assistant is not None:
            # ADR 0241 amendment 2026-11-05: the assistant's Skills view holds these choices.
            result = {'refused': cs.ASSISTANT_SKILLS_REFUSED}
        elif action == 'bot_skills':
            result = self._list_bot_skills(owner, request['bot'])
        elif action == 'bot_skill_select':
            result = self._select_bot_skill(owner, request)
        elif action == 'bot_skill_catalog_select':
            result = self._select_bot_catalog_skill(owner, request)
        elif action == 'bot_skill_catalog_remove':
            result = self.skills.bot_catalog_remove(owner, request['bot'], request['name'])
        else:
            result = self.skills.bot_remove(owner, request['bot'], request['name'])
        self.consumer.check(content)
        return result

    def _list_bot_skills(self, owner, bot):
        cs = _cs()
        result = self.skills.bot_list(owner, bot)
        catalog_rows = self.skills.bot_catalog_list(owner, bot)
        if not catalog_rows:
            return result
        try:
            from ..skill_catalog_contract import BotSkillSelection
            from ..tool_catalog import RunOwner
            selections = [BotSkillSelection(bot=bot, scope=row['scope'], catalog_id=row['catalog_id'],
                                            revision=row['revision'], digest=row['digest'])
                          for row in catalog_rows]
            catalog = self.catalog_for(owner, bot, kind=None, selections=selections)
            effective = catalog.effective_skills(
                RunOwner(owner['tenant'], owner['subject'], str(cs.uuid4())), bot,
                None, self.skill_runtime_profile)
            available = {(item.scope, item.catalog_id, item.revision, item.digest): item
                         for item in effective if item.available}
            unread = False
            # A platform selection shows the newest revision it follows, so the page
            # offers no Update for it.

            def shown(row):
                stored = (row['scope'], row['catalog_id'], row['revision'], row['digest'])
                used = catalog.follow(BotSkillSelection(bot=bot, scope=row['scope'],
                    catalog_id=row['catalog_id'], revision=row['revision'], digest=row['digest']),
                    self.skill_runtime_profile)
                followed = (used.scope, used.catalog_id, used.revision, used.digest)
                return followed if followed in available else stored
        except (cs.ProviderDenied, OSError, ValueError, TypeError):
            # A failed read says nothing about a revision. Only a read that
            # marks a selection unavailable lets the page select the current revision.
            available, unread = {}, True

            def shown(row):
                return (row['scope'], row['catalog_id'], row['revision'], row['digest'])
        result += [{'name': row['name'], 'description': (
            available[key].description if key in available else
            'Skill details are temporarily unavailable.' if unread else 'Selected revision unavailable.'),
                    'identifier': f"{key[0]}:{key[1]}@{key[2]}",
                    'source': row['scope'], 'trust_level': 'verified' if key in available else 'unavailable',
                    'scan_verdict': 'safe' if key in available else 'unavailable',
                    'digest': key[3], 'selected': row['selected'],
                    'unavailable': key not in available and not unread}
                   for row in catalog_rows
                   for key in [shown(row)]]
        return result

    def _select_bot_skill(self, owner, request):
        cs = _cs()
        cs.identifier(request['conversation'])
        store = self.open_conversation(owner['tenant'], authorize=lambda *args: False,
                                       resolve_key=lambda *args: None)
        try:
            if not store.owned(owner['subject'], request['conversation']):
                raise cs.ProviderDenied('Content access denied.')
        finally:
            store.close()
        try:
            if not cs.hub_skills_offered(self.consumer, owner):
                # ADR 0157 item 4: no hub skill is selected for a bot under the profile.
                raise cs.SkillRefused(cs.HUB_SKILLS_OFF)
            return self.skills.bot_select(owner, request['bot'], request['conversation'], request['name'])
        except cs.SkillRefused as exc:
            return {'refused': str(exc)}

    def _select_bot_catalog_skill(self, owner, request):
        cs = _cs()
        if 'replace' in request and type(request['replace']) is not bool:
            raise cs.ProviderDenied('Invalid skill selection.')
        try:
            from ..tool_catalog import RunOwner
            catalog = (self.skill_catalog_authoring(owner, request['scope'], request['catalog_id'],
                                                     request['revision'])
                       if self.skill_catalog_authoring is not None
                       else self.catalog_for(owner, request['bot']))
            revision = catalog.available_revision(
                RunOwner(owner['tenant'], owner['subject'], str(cs.uuid4())), request['bot'],
                None, self.skill_runtime_profile,
                request['scope'], request['catalog_id'], request['revision'])
            result = self.skills.bot_catalog_select(owner, request['bot'], revision,
                                                    replace=request.get('replace', False))
            # Readable at once, until the publisher's next snapshot holds it.
            if self.skill_catalog_authoring is not None:
                self.fresh_selections.record(owner, revision)
            return result
        except (cs.ProviderDenied, cs.SkillRefused, OSError, ValueError, TypeError) as exc:
            return {'refused': str(exc) if isinstance(exc, cs.SkillRefused) else 'Skill not available.'}

    def _handle_personal_skill_attachment(self, action, request, owner, content):
        # ADR 0202 note 2026-10-21: a personal skill attached to the owner's own current
        # conversation with a bot that the owner created. The host keeps the name and the
        # description only; the bot reads the file with skill_view. An application guard.
        cs = _cs()
        cs.identifier(request['conversation'])
        if self.skills is None or self.bots is None:
            raise cs.ProviderDenied('Skills unavailable.')
        store = self.open_conversation(owner['tenant'], authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            if action == 'skill_personal_detach':
                if not store.owned(owner['subject'], request['conversation']):
                    raise cs.ProviderDenied('Content access denied.')
                bot = None
            else:
                # Only the owner's current private context: a retired context, a room
                # record, and another member's conversation are not found.
                default = (self.default_bot(owner) if self.platform_bot_version is not None else None)
                bot = next((current_bot for current_bot, current, _ in store.active_rows(
                    owner['subject'], default_bot=default) if current == request['conversation']), None)
                if bot is None:
                    raise cs.ProviderDenied('Conversation not found.')
        finally:
            store.close()
        if action == 'skill_personal_detach':
            result = self.skills.personal_detach(owner, request['conversation'], request['name'])
        else:
            # A shared bot's recipient is refused here as for a foreign bot.
            self.bots.require_owner(owner, bot)
            try:
                result = self.skills.personal_attach(owner, request['conversation'], bot,
                                                     request['name'], request['description'])
            except cs.SkillRefused as exc:
                result = {'refused': str(exc)}
        if not (isinstance(result, dict) and 'refused' in result):
            self.changed(owner, request['conversation'])
        self.consumer.check(content)
        return result

    def _handle_conversation_skill_action(self, action, request, owner, content):
        # The owner's attached skills (ADR 0091): host records, no
        # conversation key; a change moves the counter so the page refreshes.
        cs = _cs()
        cs.identifier(request['conversation'])
        if self.skills is None:
            raise cs.ProviderDenied('Skills unavailable.')
        store = self.open_conversation(owner['tenant'], authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            if not store.owned(owner['subject'], request['conversation']):
                raise cs.ProviderDenied('Content access denied.')
        finally:
            store.close()
        if action == 'skills':
            result = self.skills.list(owner, request['conversation'])
            # ADR 0202 note 2026-10-21: then the personal skills attached by a skill command.
            hub = {item['name'] for item in result}
            result += [{'id': '', 'name': item['name'], 'description': item['description'], 'identifier': '',
                        'source': 'personal', 'trust_level': '', 'scan_verdict': '', 'digest': '',
                        'attached': item['attached']}
                       for item in self.skills.personal_attached(owner, request['conversation'])
                       if item['name'] not in hub]
        elif action == 'skill_attach':
            try:
                if not cs.hub_skills_offered(self.consumer, owner):
                    # ADR 0157 item 4: no hub skill is attached under the profile.
                    raise cs.SkillRefused(cs.HUB_SKILLS_OFF)
                result = self.skills.attach(owner, request['conversation'], request['bundle'])
            except cs.SkillRefused as exc:
                # A bound (already attached, too many): the page's own
                # message, as a schedule proposal's refusal is the model's.
                result = {'refused': str(exc)}
            else:
                self.changed(owner, request['conversation'])
        else:
            result = self.skills.detach(owner, request['conversation'], request['name'])
            self.changed(owner, request['conversation'])
        self.consumer.check(content)
        return result
