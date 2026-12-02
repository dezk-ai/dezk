"""Skills attached to one conversation, served by the host (ADR 0091).

A skill attached here is a bundle the host fetched and scanned itself; the
guest never installs it. The bundle is host content next to the conversation's
schedules and bots: no conversation key, a clear owner, and bounded reads. The
text stays untrusted workspace-class content for the model: it is served as a
tool result, never as part of the host-pinned prompt.
"""
import functools
import hashlib
import json
import os
import re
import time
from uuid import UUID, uuid4

from .firecracker import ProviderDenied
from .synchronized import LeafLock, ThreadLeafLock, synchronized
from .skill_records import SkillConflict, SkillOperation
from control_plane import dezk_env


PER_CONVERSATION = 16           # Attached skills per conversation.
PER_BOT = 16                    # Selected skills per bot.
PER_BOT_PERSONAL = 16           # ADR 0202: personal selections per bot, beyond the others.
PERSONAL_DESCRIPTION = 200      # ADR 0202: the kept description of a personal selection.
MAX_FILES = 64                  # Files in one bundle.
MAX_FILE_BYTES = 64 * 1024      # One text file.
MAX_BUNDLE_BYTES = 256 * 1024   # All files of one bundle.
MAX_RESULT_BYTES = 12 * 1024    # One view result's content slice.
NAME = re.compile(r'[a-z0-9][a-z0-9_.-]{0,63}\Z')
FILE_PATH = re.compile(r'(?:[A-Za-z0-9_.-]+/){0,3}[A-Za-z0-9_.-]+\Z')
TEXT_FIELDS = {'description': 1024, 'identifier': 256, 'source': 32, 'trust_level': 32, 'scan_verdict': 32}


def hub_skills_offered(consumer, owner):
    """ADR 0157 item 4: whether this owner's hub skills may reach a run.

    Conversation attachments and bot selections in this store are host-fetched
    Hermes hub bundles; verified catalog selections are separate records.
    A node reader answers from the owner's published policy, and a failed read
    offers no hub skill. A legacy consumer reads no node policy, and no
    restricting company profile is published to it, so it keeps the earlier behaviour.
    """
    reader = getattr(consumer, 'hub_skills', None)
    if not callable(reader):
        return True
    try:
        return reader(owner) is True
    except (ProviderDenied, OSError, ValueError, TypeError, KeyError):
        return False


def hub_install_offered(consumer, owner):
    """Whether the guest may search and install public Hermes hub
    skills in this owner's run. Off unless the node policy turns it on: a legacy
    consumer and a failed read both answer False."""
    reader = getattr(consumer, 'hub_skill_install', None)
    if not callable(reader):
        return False
    try:
        return reader(owner) is True
    except (ProviderDenied, OSError, ValueError, TypeError, KeyError):
        return False


# ADR 0243 section 9: set by the launcher (`--no-defer-default` turns it off).
DEFER_DEFAULT = 'DEZK_DEFER_DEFAULT'


def deferred_turn_selected(consumer, owner, bot):
    """ADR 0243 section 4: whether this agent's turn may begin with no computer, which also
    stops typing from starting it. Only a consumer that reads the owner's published policy
    answers. With the launcher's default on, every agent defers. Otherwise an extension's
    named part may select agents from that policy; the open edition has none, so
    no agent defers, and a tree with extensions that lacks the part refuses (``EditionRefused``).
    A failed read answers False, as before."""
    reader = getattr(consumer, 'owner_policy', None)
    if not callable(reader):
        return False
    if dezk_env.get(DEFER_DEFAULT) == '1':
        return True
    from .extensions import provided
    part = provided('deferred_turns')
    if part is None:
        return False
    if not callable(getattr(part, 'selected', None)):
        from .edition import EditionRefused
        raise EditionRefused('The deferred turn part is malformed.')
    try:
        return part.selected(reader(owner), bot) is True
    except (ProviderDenied, OSError, ValueError, TypeError, KeyError):
        return False


HUB_SKILLS_OFF = 'Company security settings allow only verified library skills.'


class SkillRefused(ProviderDenied):
    """A refusal the page shows the person: a bound, not a fault."""


def _uuid(value, what):
    try:
        return str(UUID(value))
    except (TypeError, ValueError, AttributeError):
        raise ProviderDenied(f'Invalid {what}.') from None


def _owner(owner):
    if not isinstance(owner, dict) or not {'tenant', 'subject'} <= set(owner):
        raise ProviderDenied('Invalid owner.')
    return {'tenant': _uuid(owner['tenant'], 'tenant'), 'subject': _uuid(owner['subject'], 'subject')}


def valid_file_path(value):
    """A relative path of at most four segments, none hidden, none a dot-dot."""
    return (type(value) is str and FILE_PATH.fullmatch(value) is not None
            and not any(part.startswith('.') for part in value.split('/')))


def _file_path(value):
    if not valid_file_path(value):
        raise ProviderDenied('Invalid skill file path.')
    return value


def checked_bundle(bundle):
    """The closed bundle shape the host hub adapter produces; anything else is refused."""
    if (not isinstance(bundle, dict)
            or set(bundle) != {'name', 'description', 'identifier', 'source', 'trust_level', 'scan_verdict', 'files'}):
        raise ProviderDenied('Invalid skill bundle.')
    name = bundle['name']
    if type(name) is not str or not NAME.fullmatch(name):
        raise ProviderDenied('A skill name is 1 to 64 lowercase letters, digits, dots, dashes or underscores, starting with a letter or digit.')
    for field, limit in TEXT_FIELDS.items():
        value = bundle[field]
        if type(value) is not str or not value or len(value.encode('utf-8')) > limit:
            raise ProviderDenied(f'The skill {field} is missing or longer than {limit} bytes.')
    files = bundle['files']
    if not isinstance(files, dict) or 'SKILL.md' not in files or len(files) > MAX_FILES:
        raise ProviderDenied(f'A skill needs a SKILL.md file and at most {MAX_FILES} files.')
    total = 0
    for path, content in files.items():
        _file_path(path)
        if type(content) is not str:
            raise ProviderDenied('Each skill file must be text.')
        size = len(content.encode('utf-8'))
        if size > MAX_FILE_BYTES:
            raise ProviderDenied('Each skill file must be at most 64 KB.')
        total += size
    if total > MAX_BUNDLE_BYTES:
        raise ProviderDenied('All skill files together must be at most 256 KB.')
    return {**{field: bundle[field] for field in ('name', *TEXT_FIELDS)}, 'files': dict(files)}


def seed_files(folder):
    """The text files of one platform seed folder; caches beside the source are not part of it."""
    return {path.relative_to(folder).as_posix(): path.read_text(encoding='utf-8')
            for path in sorted(folder.rglob('*'))
            if path.is_file() and '__pycache__' not in path.parts and path.suffix != '.pyc'}


def bundle_digest(files):
    encoded = json.dumps(files, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def bounded_view(files, *, name, description, file_path=None, offset=0, digest='', scope='conversation'):
    """One file of a skill as inert text in bounded parts: the shape the guest's
    own skill_view gives, so a bot reads a conversation's, a company's, and its
    own skills alike. ``sha256`` is the digest of the whole file, so a script that copies a file in parts checks
    the copy without a digest that the model typed."""
    if type(name) is not str or not NAME.fullmatch(name):
        raise ProviderDenied('A skill name is 1 to 64 lowercase letters, digits, dots, dashes or underscores, starting with a letter or digit.')
    if file_path is not None:
        _file_path(file_path)
    if type(offset) is not int or offset < 0 or offset > MAX_FILE_BYTES:
        raise ProviderDenied('Invalid skill read offset.')
    target = file_path or 'SKILL.md'
    if not isinstance(files, dict) or target not in files or type(files[target]) is not str:
        raise ProviderDenied('Skill file not found.')
    data = files[target].encode('utf-8')
    end = min(offset + MAX_RESULT_BYTES, len(data))
    # End the window on a character boundary so the next part starts with
    # the character this one would have split.
    while end > offset and end < len(data) and data[end] & 0xC0 == 0x80:
        end -= 1
    window = data[offset:end]
    content = window.decode('utf-8', errors='ignore')
    return {'name': name, 'description': description, 'file': target, 'content': content, 'offset': offset,
            'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
            'next_offset': offset + len(window) if offset + len(window) < len(data) else None,
            'linked_files': sorted(path for path in files if path != target), 'digest': digest,
            'scope': scope, 'untrusted': True}


def stored(*, readonly=False):
    """Keep one leaf lock and one transaction for a complete store operation."""
    def decorate(method):
        @functools.wraps(method)
        def operation(self, *args, **kwargs):
            with self.lock, self.records.operation(readonly=readonly):
                result = method(self, *args, **kwargs)
            if not readonly:
                # Decision D: a committed write of this store. A reader that kept a value of
                # the store under an earlier mark reads it again.
                self.write_mark += 1
            return result
        return operation
    return decorate


class SkillStore:
    """Skill selections over checked content records (ADR 0198, an internal change: no SQLite store)."""

    @classmethod
    def from_records(cls, records):
        """Use an explicitly selected backend; no file or fallback is opened."""
        store = cls.__new__(cls)
        # ADR 0276: records with a transaction for each thread let threads run at the same time.
        # One lock and one connection for the process made each member's skill read wait for all others.
        store.lock = (ThreadLeafLock if getattr(records, 'concurrent', False) else LeafLock)('skills')
        store.records = records
        store.wall = time.time
        store.write_mark = 0  # Counts the committed writes in this process (stored).
        return store

    @synchronized
    def close(self):
        self.records.close()

    def _active(self, owner, conversation, name=None):
        owner = _owner(owner)
        conversation = _uuid(conversation, 'conversation')
        operation = SkillOperation.CONVERSATION_ACTIVE
        values = [owner['tenant'], owner['subject'], conversation]
        if name is not None:
            operation = SkillOperation.CONVERSATION_NAMED
            values.append(name)
        return self.records.execute(operation, values).fetchall()

    @staticmethod
    def _record(row):
        return {'id': row['id'], 'name': row['name'], 'description': row['description'],
                'identifier': row['identifier'], 'source': row['source'], 'trust_level': row['trust_level'],
                'scan_verdict': row['scan_verdict'], 'digest': row['digest'], 'attached': row['attached']}

    @stored(readonly=True)
    def list(self, owner, conversation):
        """The conversation's attached skills, without their files."""
        return [self._record(row) for row in self._active(owner, conversation)]

    def _preload(self, rows):
        from .tool_preload import SIDECAR, merge_hints, sidecar_hints
        return merge_hints(sidecar_hints(self._files(row['digest']).get(SIDECAR)) for row in rows)

    @stored(readonly=True)
    def preload_tools(self, owner, conversation):
        return self._preload(self._active(owner, conversation))

    @stored(readonly=True)
    def turn_offer(self, owner, conversation, bot, *, hub):
        """The skill rows that one context read of a turn uses, in one read transaction, with
        each query run once. ``list``, ``bot_list``, ``preload_tools``, ``bot_preload_tools`` without
        the attached names, ``personal_attached`` for the bot and ``bot_personal_list`` give the same
        values with one transaction each. Without ``hub`` (ADR 0157 item 4) no hub skill row is read."""
        attached = self._active(owner, conversation) if hub else []
        selected = self._bot_active(owner, bot) if hub else []
        names = {row['name'] for row in attached}
        return {'attached': [self._record(row) for row in attached],
                'bot': [self._bot_record(row) for row in selected],
                'preload': self._preload(attached),
                'bot_preload': self._preload(row for row in selected if row['name'] not in names),
                'personal_attached': [self._personal_record(row, 'attached') for row in
                                      self._conversation_personal_active(owner, conversation, bot)],
                'bot_personal': [self._personal_record(row, 'selected') for row in self._personal_active(owner, bot)]}

    @staticmethod
    def _bot_record(row):
        return {**{key: row[key] for key in ('id', 'name', 'description', 'identifier', 'source',
                                             'trust_level', 'scan_verdict', 'digest')},
                'selected': row['selected']}

    @staticmethod
    def _personal_record(row, time):
        return {'name': row['name'], 'description': row['description'], time: row[time]}

    def _bot_active(self, owner, bot, name=None):
        owner = _owner(owner)
        bot = _uuid(bot, 'bot')
        operation = SkillOperation.BOT_ACTIVE
        values = [owner['tenant'], owner['subject'], bot]
        if name is not None:
            if type(name) is not str or not NAME.fullmatch(name):
                raise ProviderDenied('A skill name is 1 to 64 lowercase letters, digits, dots, dashes or underscores, starting with a letter or digit.')
            operation = SkillOperation.BOT_NAMED
            values.append(name)
        return self.records.execute(operation, values).fetchall()

    @stored(readonly=True)
    def bot_list(self, owner, bot):
        return [self._bot_record(row) for row in self._bot_active(owner, bot)]

    @stored(readonly=True)
    def bot_preload_tools(self, owner, bot, exclude=()):
        excluded = set(exclude)
        return self._preload(row for row in self._bot_active(owner, bot) if row['name'] not in excluded)

    @stored(readonly=False)
    def bot_select(self, owner, bot, conversation, name):
        """Copy one owner's active attachment into their bot's selected set."""
        selected = self._bot_active(owner, bot)
        if any(row['name'] == name for row in selected):
            raise SkillRefused('That skill is already selected for this agent.')
        if len(selected) + len(self._catalog_active(owner, bot)) >= PER_BOT:
            raise SkillRefused(f'An agent holds at most {PER_BOT} selected skills.')
        if any(row['name'] == name for row in self._catalog_active(owner, bot)):
            raise SkillRefused('That skill is already selected for this agent.')
        source = self._active(owner, conversation, name)
        if not source:
            raise ProviderDenied('Skill not found.')
        row = source[0]
        record = {'id': str(uuid4()), 'tenant': row['tenant'], 'subject': row['subject'],
                  'bot': _uuid(bot, 'bot'), 'name': row['name'], 'description': row['description'],
                  'identifier': row['identifier'], 'source': row['source'],
                  'trust_level': row['trust_level'], 'scan_verdict': row['scan_verdict'],
                  'digest': row['digest'], 'selected': self.wall()}
        try:
            with self.records.transaction():
                self.records.execute(SkillOperation.BOT_INSERT, record)
        except SkillConflict as exc:
            raise SkillRefused('That skill is already selected for this agent.') from exc
        return {key: record[key] for key in ('id', 'name', 'description', 'identifier', 'source',
                                             'trust_level', 'scan_verdict', 'digest', 'selected')}

    def _catalog_active(self, owner, bot):
        owner = _owner(owner)
        bot = _uuid(bot, 'bot')
        return self.records.execute(SkillOperation.CATALOG_ACTIVE,
            (owner['tenant'], owner['subject'], bot)).fetchall()

    @stored(readonly=True)
    def bot_catalog_list(self, owner, bot):
        return [{key: row[key] for key in ('name', 'scope', 'catalog_id', 'revision', 'digest', 'selected')}
                for row in self._catalog_active(owner, bot)]

    @stored(readonly=True)
    def bot_catalog_refs(self, owner, bot):
        from .skill_catalog_contract import BotSkillSelection
        return [BotSkillSelection(bot=_uuid(bot, 'bot'), scope=row['scope'], catalog_id=row['catalog_id'],
                                  revision=row['revision'], digest=row['digest'])
                for row in self._catalog_active(owner, bot)]

    @stored(readonly=True)
    def catalog_subject_refs(self, owner):
        """Bounded exact references for the asynchronous trusted publisher."""
        owner = _owner(owner)
        rows = self.records.execute(SkillOperation.CATALOG_SUBJECT_REFS,
            (owner['tenant'], owner['subject'])).fetchall()
        if len(rows) > 256:
            raise ProviderDenied('Skill catalog publication capacity unavailable.')
        return [{key: row[key] for key in ('scope', 'catalog_id', 'revision', 'digest')}
                for row in rows]

    @stored(readonly=False)
    def bot_catalog_select(self, owner, bot, revision, *, replace=False):
        """Pin one already-authorized publication; the caller checks authority.

        The store cannot decide whether a catalog revision is eligible. It
        accepts only a validated record returned by the trusted resolver.
        """
        from .skill_catalog_contract import PublishedSkillRevision
        if not isinstance(revision, PublishedSkillRevision) or revision.state != 'published':
            raise ProviderDenied('Skill not available.')
        from .skill_catalog_snapshot import SkillCatalogSnapshot
        SkillCatalogSnapshot._revision(revision)
        owner = _owner(owner)
        bot = _uuid(bot, 'bot')
        selected = self._catalog_active(owner, bot)
        existing = next((row for row in selected if row['name'] == revision.name), None)
        if existing is not None and not replace:
            raise SkillRefused('That skill is already selected for this agent.')
        if any(row['name'] == revision.name for row in self._bot_active(owner, bot)):
            raise SkillRefused('That skill is already selected for this agent.')
        if existing is None and len(selected) + len(self._bot_active(owner, bot)) >= PER_BOT:
            raise SkillRefused(f'An agent holds at most {PER_BOT} selected skills.')
        record = {'id': str(uuid4()), 'tenant': owner['tenant'], 'subject': owner['subject'], 'bot': bot,
                  'name': revision.name, 'scope': revision.scope, 'catalog_id': revision.catalog_id,
                  'revision': revision.revision, 'digest': revision.digest, 'selected': self.wall()}
        with self.records.transaction():
            if existing is not None:
                self.records.execute(SkillOperation.CATALOG_REMOVE,
                                (record['selected'], existing['id']))
            self.records.execute(SkillOperation.CATALOG_INSERT,
                record)
        return {key: record[key] for key in ('name', 'scope', 'catalog_id', 'revision', 'digest', 'selected')}

    @stored(readonly=False)
    def bot_catalog_remove(self, owner, bot, name):
        if type(name) is not str or not NAME.fullmatch(name):
            raise ProviderDenied('A skill name is 1 to 64 lowercase letters, digits, dots, dashes or underscores, starting with a letter or digit.')
        row = next((item for item in self._catalog_active(owner, bot) if item['name'] == name), None)
        if row is None:
            raise ProviderDenied('Skill not found.')
        with self.records.transaction():
            self.records.execute(SkillOperation.CATALOG_REMOVE, (self.wall(), row['id']))
        return True

    # ADR 0202: personal selections. The caller checks the bot owner; the store keys every
    # row by the owner's tenant and subject, so a shared bot's recipient reads none of them.
    def _personal_active(self, owner, bot):
        owner = _owner(owner)
        return self.records.execute(SkillOperation.PERSONAL_ACTIVE,
            (owner['tenant'], owner['subject'], _uuid(bot, 'bot'))).fetchall()

    @staticmethod
    def _personal_name(name):
        from .skill_frontmatter import SPEC_NAME
        if type(name) is not str or not SPEC_NAME.match(name):
            raise ProviderDenied('A personal skill name is 1 to 64 lowercase letters, digits, and single hyphens.')
        return name

    @stored(readonly=True)
    def bot_personal_list(self, owner, bot):
        return [self._personal_record(row, 'selected') for row in self._personal_active(owner, bot)]

    @stored(readonly=False)
    def bot_personal_select(self, owner, bot, name, description):
        name = self._personal_name(name)
        if type(description) is not str:
            raise ProviderDenied('Invalid skill description.')
        description = ' '.join(description.split())[:PERSONAL_DESCRIPTION]
        selected = self._personal_active(owner, bot)
        if any(row['name'] == name for row in selected):
            raise SkillRefused('That skill is already selected for this agent.')
        if len(selected) >= PER_BOT_PERSONAL:
            raise SkillRefused(f'An agent can use at most {PER_BOT_PERSONAL} of your skills. Remove one first.')
        owner = _owner(owner)
        record = {'id': str(uuid4()), 'tenant': owner['tenant'], 'subject': owner['subject'],
                  'bot': _uuid(bot, 'bot'), 'name': name, 'description': description, 'selected': self.wall()}
        try:
            with self.records.transaction():
                self.records.execute(SkillOperation.PERSONAL_INSERT, record)
        except SkillConflict as exc:
            raise SkillRefused('That skill is already selected for this agent.') from exc
        return {key: record[key] for key in ('name', 'description', 'selected')}

    @stored(readonly=False)
    def bot_personal_remove(self, owner, bot, name):
        name = self._personal_name(name)
        row = next((item for item in self._personal_active(owner, bot) if item['name'] == name), None)
        if row is None:
            raise ProviderDenied('Skill not found.')
        with self.records.transaction():
            self.records.execute(SkillOperation.PERSONAL_REMOVE, (self.wall(), row['id']))
        return True

    @stored(readonly=False)
    def personal_forget(self, owner, name):
        """Remove one deleted personal skill from every bot of its owner; the count it removed."""
        name = self._personal_name(name)
        owner = _owner(owner)
        with self.records.transaction():
            cursor = self.records.execute(SkillOperation.PERSONAL_FORGET,
                (self.wall(), owner['tenant'], owner['subject'], name))
            # A deleted skill is also detached from every conversation of its owner.
            self.records.execute(SkillOperation.CONVERSATION_PERSONAL_FORGET,
                (self.wall(), owner['tenant'], owner['subject'], name))
        return cursor.rowcount

    @stored(readonly=False)
    def erase_member(self, tenant, subject):
        """Remove a deleted member's skill selections, which hold personal skill text."""
        with self.records.transaction():
            self.records.execute(SkillOperation.ERASE_MEMBER, (tenant, subject))

    # ADR 0202 note 2026-10-21: personal skills attached to one conversation. The caller
    # checks that the conversation is the owner's and that the owner owns its bot.
    def _conversation_personal_active(self, owner, conversation, bot=None):
        owner = _owner(owner)
        operation = SkillOperation.CONVERSATION_PERSONAL_ACTIVE
        values = [owner['tenant'], owner['subject'], _uuid(conversation, 'conversation')]
        if bot is not None:
            operation = SkillOperation.CONVERSATION_PERSONAL_BOT
            values.append(_uuid(bot, 'bot'))
        return self.records.execute(operation, values).fetchall()

    @stored(readonly=True)
    def personal_attached(self, owner, conversation, bot=None):
        """The personal skills attached to this conversation; with ``bot``, only those
        attached while the conversation ran that bot."""
        return [self._personal_record(row, 'attached') for row in self._conversation_personal_active(owner, conversation, bot)]

    @stored(readonly=False)
    def personal_attach(self, owner, conversation, bot, name, description):
        name = self._personal_name(name)
        if type(description) is not str:
            raise ProviderDenied('Invalid skill description.')
        description = ' '.join(description.split())[:PERSONAL_DESCRIPTION]
        owner = _owner(owner)
        conversation = _uuid(conversation, 'conversation')
        personal = self._conversation_personal_active(owner, conversation)
        attached = self._active(owner, conversation)
        if any(row['name'] == name for row in [*personal, *attached]):
            raise SkillRefused('That skill is already attached to this conversation.')
        # One bound for every attachment of the conversation, hub bundles and personal names.
        if len(personal) + len(attached) >= PER_CONVERSATION:
            raise SkillRefused(f'A conversation holds at most {PER_CONVERSATION} attached skills. Detach one first.')
        record = {'id': str(uuid4()), 'tenant': owner['tenant'], 'subject': owner['subject'],
                  'conversation': conversation, 'bot': _uuid(bot, 'bot'), 'name': name,
                  'description': description, 'attached': self.wall()}
        try:
            with self.records.transaction():
                self.records.execute(SkillOperation.CONVERSATION_PERSONAL_INSERT, record)
        except SkillConflict as exc:
            raise SkillRefused('That skill is already attached to this conversation.') from exc
        return {'name': name, 'description': description, 'source': 'personal', 'attached': record['attached']}

    @stored(readonly=False)
    def personal_detach(self, owner, conversation, name):
        name = self._personal_name(name)
        row = next((item for item in self._conversation_personal_active(owner, conversation)
                    if item['name'] == name), None)
        if row is None:
            raise ProviderDenied('Skill not found.')
        with self.records.transaction():
            self.records.execute(SkillOperation.CONVERSATION_PERSONAL_REMOVE, (self.wall(), row['id']))
        return True

    @stored(readonly=False)
    def bot_remove(self, owner, bot, name):
        selected = self._bot_active(owner, bot, name)
        if not selected:
            raise ProviderDenied('Skill not found.')
        with self.records.transaction():
            self.records.execute(SkillOperation.BOT_REMOVE, (self.wall(), selected[0]['id']))
        return True

    @stored(readonly=True)
    def bot_view(self, owner, bot, name, file_path=None, offset=0):
        selected = self._bot_active(owner, bot, name)
        if not selected:
            raise ProviderDenied('Skill not found.')
        row = selected[0]
        return bounded_view(self._files(row['digest']), name=row['name'], description=row['description'],
                            file_path=file_path, offset=offset, digest=row['digest'], scope='bot')

    @stored(readonly=False)
    def attach(self, owner, conversation, bundle):
        """Attach one host-fetched bundle; a name already attached is refused, so
        the page offers a reminder instead of a second copy."""
        bundle = checked_bundle(bundle)
        owner = _owner(owner)
        conversation = _uuid(conversation, 'conversation')
        active = [*self._active(owner, conversation), *self._conversation_personal_active(owner, conversation)]
        if any(row['name'] == bundle['name'] for row in active):
            raise SkillRefused('That skill is already attached to this conversation.')
        if len(active) >= PER_CONVERSATION:
            raise SkillRefused(f'A conversation holds at most {PER_CONVERSATION} attached skills.')
        digest = bundle_digest(bundle['files'])
        encoded = json.dumps(bundle['files'], sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        now = self.wall()
        record = {'id': str(uuid4()), 'tenant': owner['tenant'], 'subject': owner['subject'],
                  'conversation': conversation, 'name': bundle['name'], 'description': bundle['description'],
                  'identifier': bundle['identifier'], 'source': bundle['source'], 'trust_level': bundle['trust_level'],
                  'scan_verdict': bundle['scan_verdict'], 'digest': digest, 'attached': now}
        with self.records.transaction():
            self.records.execute(SkillOperation.BUNDLE_INSERT,
                            (digest, encoded, len(encoded.encode('utf-8')), now))
            self.records.execute(SkillOperation.CONVERSATION_INSERT, record)
        return {key: record[key] for key in ('id', 'name', 'description', 'identifier', 'source', 'trust_level',
                                             'scan_verdict', 'digest', 'attached')}

    @stored(readonly=False)
    def carry(self, owner, source, target):
        """Copy one owner's active attachments to their new conversation at a
        context reset (ADR 0122, 2026-10-02). The copy names the same stored
        bundle by digest; nothing is fetched again. The caller has checked that
        both conversations are the owner's and run the same bot."""
        owner = _owner(owner)
        source, target = _uuid(source, 'conversation'), _uuid(target, 'conversation')
        if source == target:
            return []
        present = ({row['name'] for row in self._active(owner, target)}
                   | {row['name'] for row in self._conversation_personal_active(owner, target)})
        records = []
        for row in self._active(owner, source):
            if row['name'] in present or len(present) >= PER_CONVERSATION:
                continue
            present.add(row['name'])
            records.append({'id': str(uuid4()), 'tenant': owner['tenant'], 'subject': owner['subject'],
                            'conversation': target, 'name': row['name'], 'description': row['description'],
                            'identifier': row['identifier'], 'source': row['source'],
                            'trust_level': row['trust_level'], 'scan_verdict': row['scan_verdict'],
                            'digest': row['digest'], 'attached': row['attached']})
        # ADR 0202 note 2026-10-21: personal attachments carry over as well, by name only.
        personal = []
        for row in self._conversation_personal_active(owner, source):
            if row['name'] in present or len(present) >= PER_CONVERSATION:
                continue
            present.add(row['name'])
            personal.append({'id': str(uuid4()), 'tenant': owner['tenant'], 'subject': owner['subject'],
                             'conversation': target, 'bot': row['bot'], 'name': row['name'],
                             'description': row['description'], 'attached': row['attached']})
        with self.records.transaction():
            for record in records:
                self.records.execute(SkillOperation.CONVERSATION_INSERT, record)
            for record in personal:
                self.records.execute(SkillOperation.CONVERSATION_PERSONAL_INSERT, record)
        return ([{'name': record['name'], 'digest': record['digest']} for record in records]
                + [{'name': record['name'], 'digest': ''} for record in personal])

    @stored(readonly=False)
    def detach(self, owner, conversation, name):
        if type(name) is not str or not NAME.fullmatch(name):
            raise ProviderDenied('A skill name is 1 to 64 lowercase letters, digits, dots, dashes or underscores, starting with a letter or digit.')
        rows = self._active(owner, conversation, name)
        if not rows:
            raise ProviderDenied('Skill not found.')
        with self.records.transaction():
            self.records.execute(SkillOperation.CONVERSATION_REMOVE, (self.wall(), rows[0]['id']))
        return True

    def _files(self, digest):
        row = self.records.execute(SkillOperation.BUNDLE_FILES, (digest,)).fetchone()
        if row is None:
            raise ProviderDenied('Skill bundle unavailable.')
        return json.loads(row['files'])

    @stored(readonly=True)
    def view(self, owner, conversation, name, file_path=None, offset=0):
        """One file of an attached skill as inert text, in bounded parts: the
        same shape the guest's own skill_view gives, so a bot reads both alike."""
        if type(name) is not str or not NAME.fullmatch(name):
            raise ProviderDenied('A skill name is 1 to 64 lowercase letters, digits, dots, dashes or underscores, starting with a letter or digit.')
        rows = self._active(owner, conversation, name)
        if not rows:
            raise ProviderDenied('Skill not found.')
        row = rows[0]
        return bounded_view(self._files(row['digest']), name=row['name'], description=row['description'],
                            file_path=file_path, offset=offset, digest=row['digest'])
