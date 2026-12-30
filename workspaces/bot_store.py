"""Several bots for one owner (ADR 0052, issue 13): the bot record and its versions.

A bot is a personality and a context, not compute: every bot of an owner runs on
the owner's one computer and held generation. The record is private to the
content service, next to the conversations it binds; every edit is a new
immutable version, and the ``bot_version`` in grants, run records and audit sink
requests is that version's identifier, so history names the personality that answered
even after the owner edits the bot. The one exception is ``erase_member``,
which blanks the versions of a deleted member and keeps their identifiers.

Every owner's first bot is the platform's default, "Assistant". The platform's
pinned ``bot_version`` — the single bot of the earlier prototype — is the first
version of the first default bot created on the host and stands for every
owner's default: a grant, a record or a wake that carries it resolves to the
default bot of the owner it names.

Sharing (ADR 0006's visibility, ADR 0010's row 3) transfers only the definition:
the owner names subjects of the tenant who may invoke the bot; a recipient's
conversation under it is the recipient's own, on the recipient's computer, under
the recipient's authority, keys and accounts, and the owner sees nothing of it.
The recipient reads the definition and its versions and changes nothing;
revoking the share ends further turns, not the recipient's history.
"""
import json
import threading
import time
from uuid import uuid4

from .errors import ProviderDenied
from .identifiers import canonical_uuid, workspace_owner
from .synchronized import LeafLock, ThreadLeafLock, synchronized
from .bot_records import ASSISTANT_MARK_BATCH_LIMIT, BotConflict, BotOperation
from .content_store_operation import RefusedAfterCommit as _RefusedAfterCommit, stored_operation

NAME_LIMIT = 80
# The business icon set the page draws (an SVG symbol per slug); a bot's icon
# is cosmetic, not versioned, and one of these or none (its initial then).
ICONS = frozenset(('briefcase', 'inbox', 'calendar', 'chart', 'handshake', 'document', 'shield', 'megaphone',
                   'globe', 'wrench', 'bank', 'clock', 'users', 'scale', 'target', 'lightbulb', 'lock',
                   'idcard', 'trend', 'cart', 'plane', 'book', 'table', 'code', 'apps'))
INSTRUCTIONS_LIMIT = 8192  # bytes of UTF-8
# ADR 0052 amendment 2026-10-08: a bot's proposal of new instructions waits
# this long for its owner, and its reason is short.
PROPOSAL_SECONDS = 7 * 24 * 3600
REASON_LIMIT = 500
# A control-character prefix impossible in owner-authored instructions
# (rejected by _instructions) lets create proposals share
# bot_instruction_proposals with zero schema migration.
CREATE_PREFIX = '\x1f'
MAX_PENDING_CREATE_PROPOSALS = 16
TOOLS_LIMIT = 64
DEFAULT_NAME = 'Assistant'


ERASED_NAME = 'Deleted agent'


def _uuid(value, what):
    return canonical_uuid(value, ProviderDenied, f'Invalid agent {what}.')


def _owner(owner):
    return workspace_owner(owner, ProviderDenied, 'Invalid agent owner.')


def _name(value):
    if not isinstance(value, str) or not value.strip() or len(value) > NAME_LIMIT or any(ord(c) < 32 for c in value):
        raise ProviderDenied('Invalid agent name.')
    return value.strip()


def _icon(value):
    if value is None or value == '':
        return None
    if not isinstance(value, str) or value not in ICONS:
        raise ProviderDenied('Invalid agent icon.')
    return value


def _instructions(value):
    """Owner-authored text bounded like a prompt: stored as written, no control
    characters but newlines and tabs, at most 8 KiB of UTF-8."""
    if not isinstance(value, str) or len(value.encode('utf-8')) > INSTRUCTIONS_LIMIT:
        raise ProviderDenied('Agent instructions are too long.')
    if any(ord(c) < 32 and c not in '\n\t' for c in value) or '\x7f' in value:
        raise ProviderDenied('Agent instructions contain control characters.')
    return value


def _parse_create_payload(raw):
    if not isinstance(raw, str) or not raw.startswith(CREATE_PREFIX):
        return None
    value = json.loads(raw[1:])
    if not isinstance(value, dict) or set(value) != {'name', 'instructions', 'icon'}:
        raise ProviderDenied('Invalid agent proposal payload.')
    return {'name': value['name'], 'instructions': value['instructions'], 'icon': value['icon']}


def _dedup_name(name, taken):
    if name.casefold() not in taken:
        return name
    number = next(n for n in range(2, len(taken) + 3)
                  if f'{name[:NAME_LIMIT - 1 - len(str(n))]} {n}'.casefold() not in taken)
    return f'{name[:NAME_LIMIT - 1 - len(str(number))]} {number}'


def _reason(value):
    if (not isinstance(value, str) or len(value) > REASON_LIMIT
            or any(ord(c) < 32 and c not in '\n\t' for c in value)):
        raise ProviderDenied('Invalid proposal reason.')
    return value.strip()


def _tools(value):
    """None means every tool the owner's policy admits; a list narrows to those names."""
    if value is None:
        return None
    if (not isinstance(value, list) or len(value) > TOOLS_LIMIT
            or not all(isinstance(name, str) and 0 < len(name) <= 80 and name.isascii() and not name.isspace()
                       for name in value)):
        raise ProviderDenied('Invalid agent tool list.')
    return sorted(set(value))


def stored(*, readonly=False, tenant=None):
    return stored_operation(readonly=readonly, label='Bot', tenant=tenant)


def _owner_tenant(args, values):
    """The tenant of a write that changes only rows of the calling owner's tenant (ADR 0276)."""
    return _owner(args[0] if args else values.get('owner'))['tenant']

class BotStore:
    """Bots over checked content records (ADR 0198, an internal change: no SQLite store)."""

    @classmethod
    def from_records(cls, records, *, platform_version=None):
        """Use an explicit current backend without a historical file or fallback."""
        store = cls.__new__(cls)
        store.platform_version = _uuid(platform_version, 'version') if platform_version is not None else None
        # ADR 0276: records with a transaction for each thread let threads run at the same time.
        store.lock = (ThreadLeafLock if getattr(records, 'concurrent', False) else LeafLock)('bots')
        store.records, store._operation = records, threading.local()
        # Version rows by identifier. A row never changes after its insert, except by a member's
        # erase in this process, which clears them; the bot row and its state are still read each time.
        store.version_rows, store.version_rows_lock = {}, threading.Lock()
        store.write_mark = 0  # Decision D: counts the committed writes (stored_operation).
        return store

    @property
    def _records_active(self):
        return getattr(self._operation, 'active', False)

    @_records_active.setter
    def _records_active(self, value):
        self._operation.active = value

    @property
    def _records_readonly(self):
        return getattr(self._operation, 'readonly', False)

    @_records_readonly.setter
    def _records_readonly(self, value):
        self._operation.readonly = value

    @property
    def _records_tenant(self):
        return getattr(self._operation, 'tenant', None)

    @_records_tenant.setter
    def _records_tenant(self, value):
        self._operation.tenant = value

    @synchronized
    def close(self):
        self.records.close()

    # --- reading -----------------------------------------------------------

    def _bot(self, owner, bot, *, include_deleted=False, invoke=False):
        """The bot row as the caller may see it: the owner's own, or, when
        ``invoke`` is set, one shared with the caller by another subject of
        the same tenant. A deleted bot is gone for the recipient regardless;
        a revoked share is no share."""
        owner = _owner(owner)
        row = self.records.execute(BotOperation.BOT_SELECT,
                              (_uuid(bot, 'identifier'), owner['tenant'])).fetchone()
        if row is not None and row['subject'] != owner['subject']:
            shared = invoke and self.records.execute(
                BotOperation.BOT_SELECT_2,
                (row['id'], owner['subject'])).fetchone() is not None
            if not shared or row['deleted'] is not None:
                row = None
        if row is None or (row['deleted'] is not None and not include_deleted):
            raise ProviderDenied('Agent not found.')
        return row

    @staticmethod
    def _not_assistant(row):
        """ADR 0209: the bot authoring paths, the model, the guest, and the
        client cannot change an assistant bot: not its name, instructions, tools,
        model, kind, owner, or shares, and they cannot delete it."""
        if row['kind'] is not None:
            raise ProviderDenied('An assistant agent cannot be changed.')
        return row

    @stored(readonly=True)
    def kind_of(self, owner, bot):
        """The reserved kind of the owner's bot, or None for an ordinary bot."""
        return self._bot(owner, bot, invoke=True)['kind']

    @stored(readonly=True)
    def run_facts(self, owner, bot):
        """``(kind, own_browser, name)`` of a bot that the owner can run, from one read of its row.
        A share recipient gets the choice of the bot's owner; an assistant bot has no browser.
        The name is the current version's display text, never a key."""
        row = self._bot(owner, bot, invoke=True)
        return row['kind'], row['kind'] is None and bool(row['own_browser']), row['name']

    @stored()
    def set_own_browser(self, owner, bot, on):
        """ADR 0300 amendment, rule A4: whether an automated turn of this agent browses
        in the agent's own session. The choice is the bot's, not the version's, as the icon is: it
        changes in place. Only the bot's owner sets it."""
        row = self._not_assistant(self._bot(owner, bot))
        if type(on) is not bool:
            raise ProviderDenied('Invalid browser choice.')
        self.records.execute(BotOperation.OWN_BROWSER_UPDATE, (on, row['id']))
        return {'id': row['id'], 'own_browser': on}

    @stored()
    def set_job_spend(self, owner, bot, micros):
        """ADR 0316: the spend limit of each later background job of this agent, in millionths of a US dollar, or
        None for the default. A job that exists keeps its own limit. Only the bot's owner sets it."""
        from .dispatch_queue import JOB_SPEND_MICROS
        row = self._not_assistant(self._bot(owner, bot))
        if micros is not None and (type(micros) is not int or not 1 <= micros <= JOB_SPEND_MICROS):
            raise ProviderDenied('Invalid job spend limit.')
        self.records.execute(BotOperation.JOB_SPEND_UPDATE, (micros, row['id']))
        return {'id': row['id'], 'job_spend_micros': micros}

    @stored(readonly=True)
    def job_spend(self, owner, bot):
        """The owner's own spend limit for a job of this agent, or None for the default. A share recipient pays for
        their own jobs, so the choice of the bot's owner does not apply to them."""
        row = self._bot(owner, bot, invoke=True)
        return row['job_spend_micros'] if row['subject'] == _owner(owner)['subject'] else None

    @stored(readonly=True)
    def assistant_kinds(self, tenant):
        """ADR 0209 owner decision 6: {bot: kind} for every assistant bot of the
        tenant, deleted or not, so the retention job applies each kind's current
        period to all of their conversations."""
        return {row['id']: row['kind'] for row in self.records.execute(
            BotOperation.ASSISTANT_KINDS_SELECT, (_uuid(tenant, 'tenant'),))}

    @stored()
    def ensure_assistants(self, owner, kinds, now=None):
        """ADR 0209: the owner's assistant bots, one of each kind, created on
        first use with the fixed name, no member-written instructions, and the
        closed tool list. Only the trusted caller names the kinds, from the
        control plane's published summary; nothing here takes a kind from a
        request of the model, the guest, or the client."""
        from .assistant_contract import names
        from .assistant_tools import bot_tools
        owner = _owner(owner)
        fixed, tools = names(), bot_tools()
        if not isinstance(kinds, (list, tuple)) or any(kind not in fixed for kind in kinds):
            raise ProviderDenied('Invalid assistant kinds.')
        now = time.time() if now is None else now
        found = {}
        for kind in sorted(set(kinds)):
            row = self.records.execute(BotOperation.ENSURE_ASSISTANTS_SELECT, (owner['tenant'], owner['subject'], kind)).fetchone()
            if row is None:
                identifier, version = str(uuid4()), str(uuid4())
                try:
                    with self.records.transaction():
                        self.records.execute(BotOperation.ENSURE_ASSISTANTS_INSERT,
                                        (version, identifier, fixed[kind], '', json.dumps(tools[kind]), now))
                        self.records.execute(BotOperation.ENSURE_ASSISTANTS_INSERT_2,
                                        (identifier, owner['tenant'], owner['subject'], owner['workspace'], version,
                                         now, kind))
                except BotConflict:
                    row = self.records.execute(BotOperation.ENSURE_ASSISTANTS_SELECT,
                                          (owner['tenant'], owner['subject'], kind)).fetchone()
                    identifier = row['id']
                found[kind] = identifier
            else:
                found[kind] = row['id']
        # A page load of existing assistants writes nothing (finding 9).
        return found

    @stored(readonly=True)
    def name_of(self, tenant, bot):
        """A bot's current name by identifier within a tenant, deleted or not:
        for the tenant's own listings (ADR 0065), never for invocation."""
        row = self.records.execute(BotOperation.NAME_OF_SELECT,
                              (_uuid(bot, 'identifier'), _uuid(tenant, 'tenant'))).fetchone()
        return row['name'] if row is not None else None

    @stored(readonly=True)
    def activity_labels(self, tenant, bots):
        """ADR 0178: each bot's current name, model and icon within a tenant, for the
        company activity view and a room's tiles. Never its instructions or tools."""
        tenant = _uuid(tenant, 'tenant')
        if type(bots) is not list or len(bots) > 4096:
            raise ProviderDenied('Bot activity labels denied.')
        named = [_uuid(bot, 'identifier') for bot in bots]
        result = {}
        # One query for each 500 bots, not two for each bot (review).
        for start in range(0, len(named), 500):
            part = named[start:start + 500]
            for row in self.records.execute(BotOperation.ACTIVITY_LABELS_SELECT, (tenant, json.dumps(part))):
                result[row['id']] = {'name': row['name'], 'model': row['model'], 'icon': row['icon']}
        return result

    @stored(readonly=True)
    def version(self, version):
        """A version by identifier, regardless of its bot's state: history resolves it forever."""
        row = self.records.execute(BotOperation.VERSION_SELECT, (_uuid(version, 'version'),)).fetchone()
        if row is None:
            raise ProviderDenied('Agent version not found.')
        return self._version_view(row)

    @staticmethod
    def _version_view(row):
        return {'bot_version': row['id'], 'bot': row['bot'], 'name': row['name'], 'instructions': row['instructions'],
                'tools': json.loads(row['tools']) if row['tools'] is not None else None, 'model': row['model'],
                'created': row['created'],
                'catalog_skills': bool(row['catalog_skills'])}

    @stored(readonly=True)
    def current(self, owner, bot):
        """The bot's current version, for a new turn's grant, for the owner or a
        share recipient. Refused while suspended or deleted."""
        row = self._bot(owner, bot, invoke=True)
        if row['suspended'] is not None:
            raise ProviderDenied('Agent is suspended.')
        return self.version(row['current_version'])

    def _granted(self, owner, bot, version):
        """The bot row, the version row, and whether the version is one of this bot's, current or
        earlier; None when the caller cannot see the bot. The platform's pinned version is every
        default bot's. One read of each row, for ``belongs`` and ``grant_version`` alike."""
        try:
            row = self._bot(owner, bot, include_deleted=True, invoke=True)
        except ProviderDenied:
            return None
        pinned = row['is_default'] and self.platform_version is not None and version == self.platform_version
        return row, (found := self._version_row(version)), pinned or (found is not None and found['bot'] == row['id'])

    def _version_row(self, version):
        version = _uuid(version, 'version')
        kept = self.__dict__.get('version_rows')
        if kept is not None:
            with self.version_rows_lock:
                found = kept.get(version)
            if found is not None:
                return found
        found = self.records.execute(BotOperation.VERSION_SELECT, (version,)).fetchone()
        if found is not None and kept is not None:
            found = dict(found)
            with self.version_rows_lock:
                if len(kept) >= 4096:
                    kept.clear()
                kept[version] = found
        return found

    @staticmethod
    def _state(row):
        return 'deleted' if row['deleted'] is not None else 'suspended' if row['suspended'] is not None else 'active'

    @stored(readonly=True)
    def belongs(self, owner, bot, version):
        """Whether a version is one of this bot's (a grant's version must be)."""
        granted = self._granted(owner, bot, version)
        return granted is not None and granted[2]

    @stored(readonly=True)
    def state(self, owner, bot):
        return self._state(self._bot(owner, bot, include_deleted=True, invoke=True))

    @stored(readonly=True)
    def grant_version(self, owner, bot, version):
        """Resolve one admitted version with the existing bot invocation checks: the checks and
        their order of ``belongs``, ``state``, ``version`` and ``kind_of``, on one read of each row."""
        granted = self._granted(owner, bot, version)
        if granted is None or not granted[2]:
            raise ProviderDenied('Agent version unavailable.')
        row, found, _ = granted
        state = self._state(row)
        if state == 'suspended':
            raise ProviderDenied('Agent is suspended.')
        if found is None:
            raise ProviderDenied('Agent version not found.')
        if state == 'deleted':
            raise ProviderDenied('Agent not found.')
        value = self._version_view(found)
        return {**value, 'kind': row['kind']} if row['kind'] is not None else value

    @stored(readonly=True)
    def require_owner(self, owner, bot):
        """A bot-definition edit requires its creator, not a share recipient."""
        self._bot(owner, bot)
        return True

    @stored(readonly=True)
    def migration_inventory(self, tenant, subject):
        """Bounded identifiers of bots an active recipient could invoke."""
        tenant, subject = _uuid(tenant, 'tenant'), _uuid(subject, 'subject')
        rows = self.records.execute(BotOperation.MIGRATION_INVENTORY_SELECT, (subject, tenant, subject)).fetchall()
        return [{'id': row['id'], 'owner': row['subject']} for row in rows[:256]], len(rows) <= 256

    @stored(readonly=True)
    def list(self, owner, assistants=()):
        """The owner's bots, the default first, then the ones shared with the
        owner by other subjects of the tenant (marked ``shared`` with the
        sharer's subject; the recipient may invoke, not edit). ADR 0209: an
        assistant bot is listed, with its ``kind``, only while its kind is in
        ``assistants``, the kinds the owner qualifies for now."""
        owner = _owner(owner)
        rows = self.records.execute(BotOperation.LIST_SELECT,
                               (owner['tenant'], owner['subject'], owner['subject'], owner['tenant'])).fetchall()
        rows = [r for r in rows if r['kind'] is None or r['kind'] in assistants]
        return [{'id': r['id'], 'name': r['name'], 'icon': r['icon'], 'default': bool(r['is_default']) and not r['shared'],
                 **({'kind': r['kind']} if r['kind'] is not None else {}),
                 'suspended': r['suspended'] is not None, 'bot_version': r['current_version'], 'instructions': r['instructions'],
                 'tools': json.loads(r['tools']) if r['tools'] is not None else None,
                 'catalog_skills': bool(r['catalog_skills']), 'own_browser': bool(r['own_browser']),
                 'job_spend_micros': None if r['shared'] else r['job_spend_micros'],
                 'shared': bool(r['shared']), 'owner': r['subject'],
                 # The owner sees whom they share with; a recipient sees only that it is shared.
                 'shares': [] if r['shared'] else [x['subject'] for x in self.records.execute(
                     BotOperation.LIST_SELECT_2, (r['id'],))]}
                for r in rows]

    @stored(readonly=True)
    def shares(self, owner, bot):
        """The subjects the owner shares this bot with."""
        row = self._bot(owner, bot)
        return [r['subject'] for r in self.records.execute(
            BotOperation.LIST_SELECT_2, (row['id'],))]

    # --- writing -----------------------------------------------------------

    def default(self, owner, *, platform_version=None, now=None):
        """The owner's default bot, created on first use. The host's first default
        takes the platform's pinned version as its first version; every later
        owner's default gets a version of its own, and the pinned version still
        resolves for it (``belongs``), so every earlier grant and record stands.
        An existing default is read without a write operation."""
        found = self._default(owner)
        if found is not None:
            return found
        try:
            return self._create_default(owner, platform_version=platform_version, now=now)
        except BotConflict:
            # Another tenant's first default took the pinned version at the same time: take a version of its own.
            return self._create_default(owner, platform_version=platform_version, now=now)

    @stored(readonly=True)
    def _default(self, owner):
        owner = _owner(owner)
        row = self.records.execute(BotOperation.DEFAULT_SELECT, (owner['tenant'], owner['subject'])).fetchone()
        return None if row is None else row['id']

    @stored(tenant=_owner_tenant)
    def _create_default(self, owner, *, platform_version=None, now=None):
        # ADR 0276 amendment: this waits only for the owner's tenant. The bot_owner_default constraint
        # keeps one default for each owner, and the version key keeps one claim of the pinned version.
        owner = _owner(owner)
        now = time.time() if now is None else now
        platform_version = self.platform_version if platform_version is None else _uuid(platform_version, 'version')
        if platform_version is None:
            raise ProviderDenied('Platform agent version unavailable.')
        row = self.records.execute(BotOperation.DEFAULT_SELECT,
                              (owner['tenant'], owner['subject'])).fetchone()
        if row is not None:
            return row['id']
        identifier = str(uuid4())
        with self.records.transaction():
            claimed = self.records.execute(BotOperation.DEFAULT_SELECT_2, (platform_version,)).fetchone()
            version = str(uuid4()) if claimed else platform_version
            self.records.execute(BotOperation.DEFAULT_INSERT,
                            (version, identifier, DEFAULT_NAME, '', now))
            self.records.execute(BotOperation.DEFAULT_INSERT_2,
                            (identifier, owner['tenant'], owner['subject'], owner['workspace'], version, now))
        return identifier

    def _own_names(self, owner, *, other_than=None):
        """The names of the owner's own agents that are not deleted, case and outer spaces
        ignored; agents shared with the owner do not count. An application guard, not a constraint."""
        rows = self.records.execute(BotOperation.LIST_SELECT,
                                    (owner['tenant'], owner['subject'], owner['subject'], owner['tenant'])).fetchall()
        return {r['name'].strip().casefold() for r in rows if not r['shared'] and r['id'] != other_than}

    def _insert_new(self, owner, *, name, instructions, tools, model, icon, now):
        """Insert a new non-deleted agent row inside the caller's transaction."""
        identifier, version = str(uuid4()), str(uuid4())
        name = _dedup_name(name, self._own_names(owner))
        self.records.execute(BotOperation.CREATE_INSERT,
            (version, identifier, name, instructions, json.dumps(tools) if tools is not None else None, model, now,
             False))
        self.records.execute(BotOperation.CREATE_INSERT_2,
            (identifier, owner['tenant'], owner['subject'], owner['workspace'], version, now, icon))
        return {'id': identifier, 'bot_version': version, 'name': name, 'icon': icon}

    @stored()
    def create(self, owner, *, name, instructions='', tools=None, model=None, icon=None, now=None):
        """A new agent. A name that another of the owner's agents has gets the first free number,
        such as "Data Analyst 2"."""
        owner = _owner(owner)
        now = time.time() if now is None else now
        name, instructions, tools, icon = _name(name), _instructions(instructions), _tools(tools), _icon(icon)
        with self.records.transaction():
            return self._insert_new(owner, name=name, instructions=instructions, tools=tools, model=model,
                                    icon=icon, now=now)

    @stored()
    def update(self, owner, bot, *, name=None, instructions=None, tools=..., model=..., icon=..., catalog_skills=...,
               now=None):
        """Every edit is a new immutable version; the bot points at it. The
        icon is the bot's, not the version's: it changes in place."""
        now = time.time() if now is None else now
        row = self._not_assistant(self._bot(owner, bot))
        if icon is not ...:
            self.records.execute(BotOperation.UPDATE_UPDATE, (_icon(icon), row['id']))
        current = self.version(row['current_version'])
        name = current['name'] if name is None else _name(name)
        if name.casefold() != current['name'].strip().casefold() and name.casefold() in self._own_names(
                _owner(owner), other_than=row['id']):
            raise ProviderDenied(f'You already have an agent named {name}. Choose another name.')
        instructions = current['instructions'] if instructions is None else _instructions(instructions)
        tools = current['tools'] if tools is ... else _tools(tools)
        model = current['model'] if model is ... else model
        if catalog_skills is not ... and type(catalog_skills) is not bool:
            raise ProviderDenied('Invalid catalog skills choice.')
        catalog = current['catalog_skills'] if catalog_skills is ... else catalog_skills
        version = str(uuid4())
        with self.records.transaction():
            self.records.execute(BotOperation.CREATE_INSERT,
                            (version, row['id'], name, instructions, json.dumps(tools) if tools is not None else None, model, now,
                             catalog))
            self.records.execute(BotOperation.UPDATE_UPDATE_2, (version, row['id']))
        return {'id': row['id'], 'bot_version': version, 'name': name}

    @stored()
    def propose_instructions(self, owner, bot, base_version, instructions, reason, conversation, now=None,
                             mode='replace'):
        """A bot's proposal of new instructions for itself; nothing changes yet.

        ``mode`` append adds the text after the current instructions, which the
        bot cannot see verbatim among the platform guidance (it copied that
        guidance into a replacement on iteration 669); replace is the whole text.
        Only a bot the owner created takes proposals: a share recipient may run a
        bot but not edit it. A newer proposal for the same bot replaces a pending one.
        """
        now = time.time() if now is None else now
        row = self._not_assistant(self._bot(owner, bot))
        if row['suspended'] is not None:
            raise ProviderDenied('Agent not found.')
        if _uuid(base_version, 'version') != row['current_version']:
            raise ProviderDenied('Agent instructions changed since this turn began.')
        if mode not in ('append', 'replace'):
            raise ProviderDenied('Invalid proposal mode.')
        current = self.version(row['current_version'])['instructions']
        if mode == 'append' and isinstance(instructions, str):
            if not instructions.strip():
                raise ProviderDenied('Agent instructions are empty.')
            instructions = (current.rstrip() + '\n\n' if current.strip() else '') + instructions.strip()
        instructions = _instructions(instructions)
        if not instructions.strip():
            raise ProviderDenied('Agent instructions are empty.')
        if instructions == current:
            raise ProviderDenied('Agent instructions are unchanged.')
        reason = _reason(reason)
        owner = _owner(owner)
        identifier = str(uuid4())
        with self.records.transaction():
            self.records.execute(BotOperation.PROPOSE_INSTRUCTIONS_UPDATE, (now, row['id'], CREATE_PREFIX))
            self.records.execute(BotOperation.PROPOSE_INSTRUCTIONS_INSERT,
                (identifier, row['id'], owner['tenant'], owner['subject'], row['current_version'],
                 instructions, reason, _uuid(conversation, 'conversation'), now))
        return {'id': identifier, 'state': 'pending'}

    @stored()
    def propose_create(self, owner, bot, base_version, *, name, instructions='', icon=None, reason='',
                       conversation, now=None):
        """A bot's proposal to create a new agent for its owner; nothing changes until approved.

        Reuses ``bot_instruction_proposals`` with ``CREATE_PREFIX`` so no schema
        migration is required. Multiple create proposals may stay pending at once
        so a multi-agent import can present one card per agent.
        """
        now = time.time() if now is None else now
        row = self._not_assistant(self._bot(owner, bot))
        if row['suspended'] is not None:
            raise ProviderDenied('Agent not found.')
        if _uuid(base_version, 'version') != row['current_version']:
            raise ProviderDenied('Agent instructions changed since this turn began.')
        name, instructions, icon, reason = _name(name), _instructions(instructions), _icon(icon), _reason(reason)
        conversation = _uuid(conversation, 'conversation')
        owner = _owner(owner)
        payload = CREATE_PREFIX + json.dumps(
            {'name': name, 'instructions': instructions, 'icon': icon},
            sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        identifier = str(uuid4())
        with self.records.transaction():
            waiting = self.records.execute(
                BotOperation.PROPOSE_CREATE_COUNT_SELECT,
                (owner['tenant'], owner['subject'], CREATE_PREFIX, now - PROPOSAL_SECONDS)).fetchone()['count']
            if waiting >= MAX_PENDING_CREATE_PROPOSALS:
                raise ProviderDenied('Too many pending agent proposals.')
            self.records.execute(BotOperation.PROPOSE_INSTRUCTIONS_INSERT,
                (identifier, row['id'], owner['tenant'], owner['subject'], row['current_version'],
                 payload, reason, conversation, now))
        return {'id': identifier, 'state': 'pending'}

    def _proposal(self, owner, proposal, now):
        owner = _owner(owner)
        row = self.records.execute(BotOperation.PROPOSAL_SELECT,
                              (_uuid(proposal, 'proposal'), owner['tenant'], owner['subject'])).fetchone()
        if row is None:
            raise ProviderDenied('Proposal not found.')
        state = row['state']
        if state == 'pending' and now - row['created'] > PROPOSAL_SECONDS:
            state = 'expired'
        return row, state

    @stored(readonly=True)
    def instruction_proposal(self, owner, proposal, now=None):
        """The owner's view of one proposal: instruction edit or new-agent creation."""
        now = time.time() if now is None else now
        row, state = self._proposal(owner, proposal, now)
        create = _parse_create_payload(row['instructions'])
        base = self.version(row['base_version'])
        if create is not None:
            created_bot = created_name = None
            if row['applied_version']:
                created = self.version(row['applied_version'])
                created_bot, created_name = created['bot'], created['name']
            return {'id': row['id'], 'kind': 'create', 'bot': row['bot'], 'name': base['name'],
                    'proposed_name': create['name'], 'icon': create['icon'],
                    'state': state, 'current': '', 'proposed': create['instructions'],
                    'reason': row['reason'], 'applied_version': row['applied_version'],
                    'created_bot': created_bot, 'created_name': created_name}
        bot = self.records.execute(BotOperation.INSTRUCTION_PROPOSAL_SELECT, (row['bot'],)).fetchone()
        if state == 'pending' and (bot is None or bot['deleted'] is not None
                                   or bot['current_version'] != row['base_version']):
            state = 'stale'
        return {'id': row['id'], 'bot': row['bot'], 'name': base['name'], 'state': state,
                'current': base['instructions'], 'proposed': row['instructions'], 'reason': row['reason'],
                'applied_version': row['applied_version']}

    @stored()
    def decide_instruction_proposal(self, owner, proposal, approve, now=None):
        """Apply a pending proposal (instruction edit or new agent), or decline it.

        Instruction edits require the bot to still sit on ``base_version`` so an
        approval never overwrites an edit the owner made in between.
        """
        now = time.time() if now is None else now
        if type(approve) is not bool:
            raise ProviderDenied('Invalid proposal decision.')
        row, state = self._proposal(owner, proposal, now)
        if state != 'pending':
            raise ProviderDenied('This proposal is no longer waiting.')
        create = _parse_create_payload(row['instructions'])
        if create is not None:
            owner = _owner(owner)
            applied = None
            with self.records.transaction():
                if approve:
                    proposer = self._not_assistant(self._bot(owner, row['bot']))
                    if proposer['suspended'] is not None:
                        raise ProviderDenied('Agent is suspended.')
                    created = self._insert_new(
                        owner, name=_name(create['name']), instructions=_instructions(create['instructions']),
                        tools=None, model=None, icon=_icon(create['icon']), now=now)
                    applied = created['bot_version']
                cursor = self.records.execute(BotOperation.DECIDE_INSTRUCTION_PROPOSAL_UPDATE,
                    ('approved' if approve else 'declined', now, applied, row['id']))
                if cursor.rowcount != 1:
                    raise ProviderDenied('This proposal is no longer waiting.')
            return self.instruction_proposal(owner, proposal, now=now)
        bot = self._bot(owner, row['bot'])
        if approve and bot['current_version'] != row['base_version']:
            raise ProviderDenied('The agent changed since this proposal; ask the agent again.')
        applied = None
        if approve:
            current = self.version(bot['current_version'])
            applied = str(uuid4())
        with self.records.transaction():
            if approve:
                if self.records.execute(BotOperation.DECIDE_INSTRUCTION_PROPOSAL_SELECT,
                                   (bot['id'],)).fetchone()['current_version'] != row['base_version']:
                    raise ProviderDenied('The agent changed since this proposal; ask the agent again.')
                self.records.execute(BotOperation.DECIDE_INSTRUCTION_PROPOSAL_INSERT, (applied, bot['id'], current['name'], row['instructions'],
                    json.dumps(current['tools']) if current['tools'] is not None else None, current['model'], now,
                    current['catalog_skills']))
                self.records.execute(BotOperation.UPDATE_UPDATE_2, (applied, bot['id']))
            self.records.execute(BotOperation.DECIDE_INSTRUCTION_PROPOSAL_UPDATE, ('approved' if approve else 'declined', now, applied, row['id']))
        return self.instruction_proposal(owner, proposal, now=now)

    def proposal_outcomes(self, owner, conversation, message, *, announce):
        """The decided proposals of one conversation, keyed by the turn that tells the bot.

        A proposal applied or declined since the bot last ran is bound to
        ``message`` when ``announce`` is set, so the turn that first saw it keeps
        the same note in every later replay. Returns {message: [state, ...]} in
        decision order. A write runs only when a decided proposal waits;
        one decided after the read is the news of the next turn.
        """
        outcomes, waiting = self._proposal_outcomes(owner, conversation, announce=announce)
        return self._announce_proposals(owner, conversation, message) if waiting else outcomes

    def _outcomes(self, key):
        outcomes = {}
        for row in self.records.execute(BotOperation.PROPOSAL_OUTCOMES_SELECT, key):
            state = row['state']
            if isinstance(row['instructions'], str) and row['instructions'].startswith(CREATE_PREFIX):
                state = f'create-{state}'
            outcomes.setdefault(row['announced_message'], []).append(state)
        return outcomes

    @stored(readonly=True)
    def _proposal_outcomes(self, owner, conversation, *, announce):
        owner = _owner(owner)
        key = (owner['tenant'], owner['subject'], _uuid(conversation, 'conversation'))
        waiting = announce and self.records.execute(BotOperation.PROPOSAL_OUTCOMES_WAITING_SELECT, key).fetchone() is not None
        return self._outcomes(key), waiting

    @stored(tenant=_owner_tenant)
    def _announce_proposals(self, owner, conversation, message):
        owner = _owner(owner)
        key = (owner['tenant'], owner['subject'], _uuid(conversation, 'conversation'))
        with self.records.transaction():
            self.records.execute(BotOperation.PROPOSAL_OUTCOMES_UPDATE, (_uuid(message, 'message'), *key))
        return self._outcomes(key)

    @stored()
    def share(self, owner, bot, subject, now=None):
        """Share the definition with a named subject of the owner's tenant: the
        owner's own act, on the owner's own bot, never on a shared one and
        never with the owner themself. Membership of the tenant is the control
        plane's to check when it publishes the recipient's session; the record
        here names the subject only."""
        row = self._not_assistant(self._bot(owner, bot))
        subject = _uuid(subject, 'share subject')
        if subject == row['subject']:
            raise ProviderDenied('An agent is not shared with its owner.')
        if row['is_default']:
            raise ProviderDenied('The default agent is not shared.')
        with self.records.transaction():
            self.records.execute(BotOperation.SHARE_INSERT,
                            (row['id'], subject, time.time() if now is None else now))
        return True

    @stored()
    def unshare(self, owner, bot, subject, now=None):
        """Revoke a share: the recipient's further turns under the bot are refused;
        the recipient's history stays the recipient's."""
        row = self._bot(owner, bot)
        with self.records.transaction():
            self.records.execute(BotOperation.UNSHARE_UPDATE,
                            (time.time() if now is None else now, row['id'], _uuid(subject, 'share subject')))
        return True

    @stored()
    def suspend(self, owner, bot, now=None):
        row = self._bot(owner, bot)
        with self.records.transaction():
            self.records.execute(BotOperation.SUSPEND_UPDATE, (time.time() if now is None else now, row['id']))
        return True

    @stored()
    def resume(self, owner, bot):
        row = self._bot(owner, bot)
        with self.records.transaction():
            self.records.execute(BotOperation.RESUME_UPDATE, (row['id'],))
        return True

    @stored()
    def delete(self, owner, bot, now=None):
        """The default bot is never deleted; a deleted bot's versions still resolve."""
        row = self._not_assistant(self._bot(owner, bot))
        if row['is_default']:
            raise ProviderDenied('The default agent cannot be deleted.')
        with self.records.transaction():
            self.records.execute(BotOperation.DELETE_UPDATE, (time.time() if now is None else now, row['id']))
            self.records.execute(BotOperation.DELETE_AGENT_MESSAGES,  # ADR 0260
                                 (_owner(owner)['tenant'], row['id'], row['id']))
        return True

    @stored()
    def erase_member(self, tenant, subject, now=None):
        """A deleted member's agents lose their names, instructions and tools, and the
        rows stay so that usage and history still resolve. An unchanged default version holds
        nothing of the member and stays, because the platform's pinned version is one and
        resolves for every default bot. An agent that a colleague still uses by a share keeps
        its definition. Returns (erased, kept)."""
        tenant, subject = _uuid(tenant, 'tenant'), _uuid(subject, 'subject')
        now = time.time() if now is None else now
        with self.records.transaction():
            rows = self.records.execute(BotOperation.ERASE_BOTS_SELECT, (tenant, subject)).fetchall()
            erased = [row['id'] for row in rows if not row['shared']]
            for bot in erased:
                self.records.execute(BotOperation.ERASE_VERSIONS_UPDATE, (ERASED_NAME, bot, DEFAULT_NAME))
                self.records.execute(BotOperation.ERASE_BOT_UPDATE, (now, bot))
            self.records.execute(BotOperation.ERASE_PROPOSALS_DELETE, (tenant, subject))
            self.records.execute(BotOperation.ERASE_SHARES_UPDATE, (now, subject, tenant))
            self.records.execute(BotOperation.ERASE_CALLS_DELETE, (tenant, subject))
            self.records.execute(BotOperation.ERASE_MARKS_DELETE, (tenant, subject))
            self.records.execute(BotOperation.ERASE_AGENT_MESSAGES_DELETE, (tenant, subject))
        if (kept := self.__dict__.get('version_rows')) is not None:
            with self.version_rows_lock:
                kept.clear()
        return len(erased), len(rows) - len(erased)

    # --- assistant calls (ADR 0209 phase 2) ----------------------------------

    def _assistant_row(self, owner, call):
        tenant, subject = _uuid(owner.get('tenant'), 'tenant'), _uuid(owner.get('subject'), 'subject')
        row = self.records.execute(BotOperation.ASSISTANT_ROW_SELECT,
                              (_uuid(call, 'call'), tenant, subject)).fetchone()
        if row is None:
            from .assistant_contract import AssistantContractError
            raise AssistantContractError('not_found', 'No such call.')
        return row

    @stored(readonly=True)
    def assistant_marks(self, owner, conversation):
        """The conversation's outside-content kinds and whether a held read closed its computer tools."""
        owner = _owner(owner)
        row = self.records.execute(BotOperation.ASSISTANT_MARKS_SELECT, (_uuid(conversation, 'conversation'), owner['tenant'],
                                                owner['subject'])).fetchone()
        return ({'outside': json.loads(row['outside']), 'closed': bool(row['closed'])} if row is not None
                else {'outside': [], 'closed': False})

    @stored(readonly=True)
    def assistant_closed(self, owner):
        """The owner's assistant conversations that a held read closed, in one read."""
        owner = _owner(owner)
        return frozenset(row['conversation'] for row in self.records.execute(
            BotOperation.ASSISTANT_CLOSED_SELECT,
            (owner['tenant'], owner['subject'])))

    @stored(readonly=True)
    def assistant_closed_among(self, owner, conversations):
        """Which of these conversations of the owner a held read closed, in one read."""
        owner = _owner(owner)
        names = list({_uuid(item, 'conversation') for item in conversations})
        if not names:
            return frozenset()
        return frozenset(row['conversation'] for row in self.records.execute(
            BotOperation.ASSISTANT_CLOSED_AMONG_SELECT,
            (owner['tenant'], owner['subject'], json.dumps(names))))

    def _mark(self, owner, conversation, kinds, closed, now):
        from .assistant_contract import OUTSIDE_KINDS
        if not isinstance(kinds, (list, tuple)) or any(kind not in OUTSIDE_KINDS for kind in kinds):
            raise ProviderDenied('Invalid outside-content kinds.')
        current = self.records.execute(BotOperation.MARK_SELECT, (conversation,)).fetchone()
        if current is not None and (current['tenant'], current['subject']) != (owner['tenant'], owner['subject']):
            raise ProviderDenied('Assistant conversation conflicts.')
        outside = sorted(set(json.loads(current['outside']) if current else []) | set(kinds))
        closed = bool(closed or (current and current['closed']))
        self.records.execute(BotOperation.MARK_INSERT,
                        (conversation, owner['tenant'], owner['subject'], json.dumps(outside), int(closed), now))
        return outside, closed

    @stored(readonly=True)
    def assistant_marks_page(self, tenant, *, after=None, limit=ASSISTANT_MARK_BATCH_LIMIT):
        """A page of the tenant's assistant conversation marks for the retention
        operator, as (conversation, updated), in conversation order."""
        tenant = _uuid(tenant, 'tenant')
        if after is not None:
            after = _uuid(after, 'conversation')
        if type(limit) is not int or not 1 <= limit <= ASSISTANT_MARK_BATCH_LIMIT:
            raise ProviderDenied('Invalid assistant mark page.')
        return [(row['conversation'], row['updated']) for row in self.records.execute(
            BotOperation.ASSISTANT_MARKS_PAGE_SELECT, (tenant, after, after, limit))]

    @stored()
    def assistant_forget_marks(self, tenant, marks):
        """Forget a bounded page of one tenant's unchanged marks.

        ``marks`` is a list of (conversation, updated) tuples.
        A held read after the retention scan changes the timestamp and keeps the mark.
        Return the set of conversation identifiers actually removed.
        """
        tenant = _uuid(tenant, 'tenant')
        if type(marks) is not list or len(marks) > ASSISTANT_MARK_BATCH_LIMIT or any(
                type(item) is not tuple or len(item) != 2 or type(item[1]) not in (int, float) for item in marks):
            raise ProviderDenied('Invalid assistant mark.')
        marks = [(_uuid(conversation, 'conversation'), updated) for conversation, updated in marks]
        if not marks:
            return set()
        groups = [(conversation, updated, tenant) for conversation, updated in marks]
        groups += [(None, None, None)] * (ASSISTANT_MARK_BATCH_LIMIT - len(marks))
        parameters = tuple(value for group in groups for value in group)
        with self.records.transaction():
            # Finish the SQLite statement before conversion or savepoint rollback.
            rows = self.records.execute(BotOperation.ASSISTANT_FORGET_MARKS_DELETE, parameters).fetchall()
            forgotten = {row['conversation'] for row in rows}
        return forgotten

    @stored()
    def assistant_mark(self, owner, conversation, kinds, *, closed=False, now=None):
        """Add outside-content kinds to an assistant conversation. Nothing clears a
        kind or the closure while the conversation holds a turn; the retention
        operator forgets the whole mark only after its last turn."""
        owner = _owner(owner)
        with self.records.transaction():
            outside, closed = self._mark(owner, _uuid(conversation, 'conversation'), list(kinds), closed,
                                         time.time() if now is None else now)
        return {'outside': outside, 'closed': closed}

    @stored()
    def assistant_record(self, owner, *, bot, conversation, run, call, name, arguments, outside, held, key,
                         now_ms=None):
        """Record one outstanding answered call of an assistant bot and return its
        signed event. The event's outside kinds are the conversation's own marks
        with these added. A repeat of the same call returns the recorded event."""
        from .assistant_contract import ANSWER_DEADLINE_SECONDS, sign_call
        owner = _owner(owner)
        row = self._bot(owner, bot, include_deleted=True)
        if row['kind'] is None:
            raise ProviderDenied('Not an assistant agent.')
        conversation, call = _uuid(conversation, 'conversation'), _uuid(call, 'call')
        found = self.records.execute(BotOperation.ASSISTANT_RECORD_SELECT, (call,)).fetchone()
        if found is not None:
            if (found['tenant'], found['subject'], found['run']) != (owner['tenant'], owner['subject'], run):
                raise ProviderDenied('Assistant call conflicts.')
            return json.loads(found['event'])
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        with self.records.transaction():
            self.records.execute(BotOperation.ASSISTANT_PURGE_DELETE, (now_ms / 1000 - 3600,))
            marks, _closed = self._mark(owner, conversation, list(outside), held, now_ms / 1000)
            event = sign_call(key, owner['tenant'], owner['subject'], call=call, kind=row['kind'], bot=row['id'],
                              conversation=conversation, name=name, arguments=arguments,
                              outside=marks, issued_at_ms=now_ms,
                              deadline_at_ms=now_ms + ANSWER_DEADLINE_SECONDS * 1000)
            self.records.execute(BotOperation.ASSISTANT_RECORD_INSERT,
                            (call, owner['tenant'], owner['subject'], row['id'], conversation, run,
                             row['kind'], name, json.dumps(event, sort_keys=True), key, event['deadline_at_ms'],
                             now_ms / 1000))
        return event

    def _assistant_state(self, row, now_ms):
        if row['state'] == 'pending' and now_ms >= row['deadline_ms']:
            self.records.execute(BotOperation.ASSISTANT_STATE_UPDATE,
                            (row['call'],))
            return 'expired'
        return row['state']

    @stored()
    def assistant_poll(self, owner, call, *, now_ms=None):
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        row = self._assistant_row(owner, call)
        with self.records.transaction():
            state = self._assistant_state(row, now_ms)
        return {'event': json.loads(row['event']), 'state': state,
                'answer': json.loads(row['answer']) if row['answer'] is not None else None}

    @stored()
    def assistant_pending(self, owner, *, now_ms=None):
        """The owner's pending calls, oldest first, for the owner's open page."""
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        tenant, subject = _uuid(owner.get('tenant'), 'tenant'), _uuid(owner.get('subject'), 'subject')
        rows = self.records.execute(BotOperation.ASSISTANT_PENDING_SELECT, (tenant, subject, 'pending')).fetchall()
        with self.records.transaction():
            return [json.loads(row['event']) for row in rows if self._assistant_state(row, now_ms) == 'pending']

    @stored()
    def assistant_accept(self, owner, answer, *, now_ms=None):
        """Accept one signed answer for the owner's pending call (the run owner only),
        or return the recorded answer for an exact repeat; refuse anything else."""
        from .assistant_contract import AssistantContractError, answer_checked, same_answer, verify_answer
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        answer_checked(answer)
        row = self._assistant_row(owner, answer['call'])
        state = self._assistant_state(row, now_ms)
        if state not in ('pending', 'answered'):
            return _RefusedAfterCommit(AssistantContractError('expired', 'This call is no longer waiting.'))
        with self.records.transaction():
            if state == 'answered':
                if same_answer(json.loads(row['answer']), answer):
                    return json.loads(row['answer'])
                raise AssistantContractError('answered', 'This call already has an answer.')
            verify_answer(row['key'], row['tenant'], row['subject'], answer, call=row['call'], name=row['name'])
            self.records.execute(BotOperation.ASSISTANT_ACCEPT_UPDATE,
                            (json.dumps(answer, sort_keys=True), row['call']))
        return answer

    @stored()
    def assistant_fail(self, owner, call, *, now_ms=None):
        """End the owner's pending page call as failed: the control plane did not answer it."""
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        row = self._assistant_row(owner, call)
        with self.records.transaction():
            if self._assistant_state(row, now_ms) == 'pending':
                self.records.execute(BotOperation.ASSISTANT_FAIL_UPDATE,
                                (row['call'],))
        row = self._assistant_row(owner, call)
        return row['state']

    @stored()
    def assistant_purge(self, *, now=None, keep_seconds=3600):
        """Forget calls after an hour; the run keeps its own transcript records."""
        now = time.time() if now is None else now
        with self.records.transaction():
            self.records.execute(BotOperation.ASSISTANT_PURGE_DELETE, (now - keep_seconds,))
