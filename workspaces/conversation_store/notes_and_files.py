"""Agent messages, workspace notes, skill drafts, attachments, and shown files."""

import base64
import hashlib
import json
import re
import uuid

from cryptography.exceptions import InvalidTag

from ..agent_goals import goal_limits, goal_text
from ..conversation_records import ConversationConflict, ConversationOperation as Op
from ..conversation_validators import AgentJobBusy, AgentMessageBusy, AgentMessageLimit, identifier
from ..errors import ProviderDenied
from . import _conv

# ADR 0316 section 3: the characters of a job's latest tool call that the agent panel gets.
JOB_STEP_CHARS = 500


class NotesAndFilesMixin:
    """Encrypted agent messages, member workspace notes, skill drafts, attachments, and shown files."""

    # ADR 0260 section 5: the limits of a message, checked in one transaction at the send.
    AGENT_MESSAGE_CHARACTERS = 16000
    AGENT_MESSAGES_PER_TURN = 4
    AGENT_MESSAGES_PER_TARGET = 1  # To one agent in one turn.
    AGENT_MESSAGES_PER_DAY = 50
    AGENT_MESSAGES_PENDING = 8  # The turns that the owner's queue holds.

    def _agent_aad(self, subject, delivery, part='message'):
        return json.dumps(['agent-message', 1, self.tenant, subject, delivery, part], separators=(',', ':')).encode()

    def agent_message_text(self, row, reply=False):
        """The text of one stored message, or of its reply, for the turn that delivers it."""
        cipher = self.key(row['subject'], 'history', row['conversation'])
        nonce, encrypted = (row['reply_nonce'], row['reply_ciphertext']) if reply else (row['nonce'], row['ciphertext'])
        try:
            return cipher.decrypt(bytes(nonce), bytes(encrypted),
                                  self._agent_aad(row['subject'], row['id'], 'reply' if reply else 'message')
                                  ).decode('utf-8')
        except (InvalidTag, ValueError, TypeError):
            raise ProviderDenied('Content authentication failed.') from None

    def agent_message_answered(self, row, text):
        """Keep the target's final answer until the reply turn takes it. Only a running message answers."""
        cipher = self.key(row['subject'], 'history', row['conversation'])
        nonce = _conv().os.urandom(12)
        encrypted = cipher.encrypt(nonce, text.encode('utf-8'), self._agent_aad(row['subject'], row['id'], 'reply'))
        with self.transaction():
            return self.records.execute(Op.AGENT_MESSAGE_ANSWERED, (nonce, encrypted, row['id'])).rowcount == 1

    def agent_message_send(self, subject, conversation, message, delivery, sender, sender_version, target, text,
                           *, workspace, run, session_digest, permission_revision, sender_name, target_name,
                           now=None):
        """Store one pending message, or raise ``AgentMessageLimit`` when a limit stops it.
        ``delivery`` comes from the run and the call, so a repeated call stores nothing new."""
        for value in (conversation, message, delivery, sender, sender_version, target):
            identifier(value)
        if type(text) is not str or not text or len(text) > self.AGENT_MESSAGE_CHARACTERS:
            raise AgentMessageLimit('Agent message limit.')
        moment = _conv().time.time() if now is None else now
        cipher = self.key(subject, 'append', conversation, message)
        aad = self._agent_aad(subject, delivery)
        with self.transaction():
            old = self.records.execute(Op.AGENT_MESSAGE_SELECT, (delivery,)).fetchone()
            if old is not None:
                if (old[0], old[1], old[2]) != (subject, message, target):
                    raise ProviderDenied('Conflicting agent message.')
                return
            turn, day, pending, same = self.records.execute(Op.AGENT_MESSAGE_COUNTS,
                                                            (subject, message, moment - 86400, target)).fetchone()
            # One message to each agent in a turn. Its reply comes in a later turn, so asking again only
            # repeats the request; a turn on dev asked one agent eight times "please send your answer now".
            if (turn >= self.AGENT_MESSAGES_PER_TURN or day >= self.AGENT_MESSAGES_PER_DAY
                    or same >= self.AGENT_MESSAGES_PER_TARGET):
                raise AgentMessageLimit('Agent message limit.')
            if pending >= self.AGENT_MESSAGES_PENDING:
                raise AgentMessageBusy('Agent message queue full.')
            nonce = _conv().os.urandom(12)
            self.records.execute(Op.AGENT_MESSAGE_INSERT, (
                delivery, subject, sender, sender_version, target, conversation, message, moment, nonce,
                cipher.encrypt(nonce, text.encode('utf-8'), aad), workspace, run, session_digest,
                permission_revision, sender_name, target_name))

    # ADR 0316 section 3: at most 3 jobs of one agent run at once and more wait in the host's queue; an agent has
    # at most this many jobs that have not ended.
    AGENT_JOBS_UNENDED = 9

    def agent_job_start(self, subject, conversation, message, call, tasks, *, agent, workspace, run,
                        session_digest, permission_revision, limits, now=None):
        """Store one pending background job for each task in one transaction, and return their identifiers in task
        order. Each task is encrypted under this conversation's key, as an agent message is.

        A job's identifier comes from the turn's message, the call and the task, so a repeated call returns the same
        jobs and stores nothing new. Raise ``AgentJobBusy`` when the agent has too many unended jobs."""
        for value in (conversation, message, agent, run):
            identifier(value)
        if type(call) is not str or not call or len(call) > 256 or not tasks or len(tasks) > 3:
            raise ProviderDenied('Invalid background job.')
        moment = _conv().time.time() if now is None else now
        jobs = [str(uuid.uuid5(uuid.UUID(message), f'background\0{call}\0{index}')) for index in range(len(tasks))]
        cipher = self.key(subject, 'append', conversation, message)
        with self.transaction():
            kept = self.records.execute(Op.AGENT_JOB_CALL_SELECT, (subject, message, call)).fetchall()
            if kept:
                if [(row[0], row[1]) for row in kept] != list(zip(jobs, range(len(jobs)), strict=True)):
                    raise ProviderDenied('Conflicting background job.')
                return jobs
            if self.records.execute(Op.AGENT_JOB_ACTIVE_COUNT, (subject, agent)).fetchone()[0] + len(jobs) > (
                    self.AGENT_JOBS_UNENDED):
                raise AgentJobBusy('Background job limit.')
            for index, task in enumerate(tasks):
                text = task['goal'] if not task.get('context') else (
                    f"{task['goal']}\n\nContext from the main agent:\n{task['context']}")
                nonce = _conv().os.urandom(12)
                self.records.execute(Op.AGENT_JOB_INSERT, (
                    jobs[index], subject, workspace, agent, conversation, message, call, index, nonce,
                    cipher.encrypt(nonce, text.encode('utf-8'), self._job_aad(subject, jobs[index])), limits, run,
                    session_digest, permission_revision, moment, None))
        return jobs

    # ADR 0316 section 8: the goals. Both writes are in one transaction, so a run and its count agree.
    def _goal_aad(self, subject, goal):
        return json.dumps(['agent-goal', 1, self.tenant, subject, goal], separators=(',', ':')).encode()

    def agent_goal_propose(self, subject, conversation, message, call, content, *, agent, workspace, run,
                           session_digest, permission_revision, limits, now=None):
        """Store one goal that waits for the member's confirmation, and return its identifier. Nothing runs before
        that. A repeated call returns the same goal. A new proposal takes the place of one that the member did not
        confirm. Raise ``AgentJobBusy`` while the agent has a goal that the member confirmed and that has not
        ended."""
        for value in (conversation, message, agent, run):
            identifier(value)
        if type(call) is not str or not call or len(call) > 256:
            raise ProviderDenied('Invalid goal.')
        text = json.dumps(goal_text(content['objective'], content['check']), ensure_ascii=False)
        encoded = json.dumps(goal_limits(limits), sort_keys=True, separators=(',', ':'))
        goal = str(uuid.uuid5(uuid.UUID(message), f'goal\0{call}'))
        cipher, nonce = self.key(subject, 'append', conversation, message), _conv().os.urandom(12)
        with self.transaction():
            if self.records.execute(Op.AGENT_GOAL_SELECT, (subject, goal)).fetchone() is not None:
                return goal
            self.records.execute(Op.AGENT_GOAL_PROPOSED_DELETE, (subject, agent))
            if self.records.execute(Op.AGENT_GOAL_INSERT, (
                    goal, subject, workspace, agent, conversation, nonce,
                    cipher.encrypt(nonce, text.encode('utf-8'), self._goal_aad(subject, goal)), encoded, run,
                    session_digest, permission_revision, _conv().time.time() if now is None else now)).rowcount != 1:
                raise AgentJobBusy('Goal limit.')
        return goal

    def agent_goal_content(self, row):
        """The objective and the check of one stored goal."""
        cipher = self.key(row['subject'], 'history', row['conversation'])
        try:
            return json.loads(cipher.decrypt(bytes(row['nonce']), bytes(row['ciphertext']),
                                             self._goal_aad(row['subject'], row['id'])))
        except (InvalidTag, ValueError, TypeError):
            raise ProviderDenied('Content authentication failed.') from None

    def agent_goal_run(self, row, text, limits, *, now):
        """Store the next run of an active goal as one pending background job, and count it. Return the job, or
        None when the goal changed after the caller read ``row``: then nothing is stored, so a run starts once."""
        # The name comes from the run before it, because a run that the model provider refused gives its number back.
        job = str(uuid.uuid5(uuid.UUID(row['job'] or row['id']), f"run\0{row['runs'] + 1}"))
        subject = row['subject']
        # A standing authority submits turns; it does not append to one.
        cipher, nonce = self.key(subject, 'submit', row['conversation']), _conv().os.urandom(12)
        with self.transaction():
            if self.records.execute(Op.AGENT_JOB_ACTIVE_COUNT, (subject, row['agent'])).fetchone()[0] >= (
                    self.AGENT_JOBS_UNENDED):
                return None  # The next pass tries again.
            if self.records.execute(Op.AGENT_GOAL_RUN_UPDATE, (job, row['id'], row['runs'])).rowcount != 1:
                return None
            self.records.execute(Op.AGENT_JOB_INSERT, (
                job, subject, row['workspace'], row['agent'], row['conversation'], row['id'], 'goal', 0, nonce,
                cipher.encrypt(nonce, text.encode('utf-8'), self._job_aad(subject, job)), limits, row['run'],
                row['session_digest'], row['permission_revision'], now, row['id']))
        return job

    def agent_job_step(self, row):
        """The latest tool call of one job's turn as ``{'name', 'text'}``, or None before its first call."""
        cipher = self.key(row['subject'], 'history', row['job_conversation'])
        with self.read_snapshot():
            calls = [item for item in self.actions(cipher, row['subject'], row['job_conversation'], row['job_turn'])
                     if item.get('type') == 'tool_call']
        return None if not calls else {'name': calls[-1]['name'], 'text': calls[-1]['text'][:JOB_STEP_CHARS]}

    def agent_job_stop(self, subject, agent, job, outcome):
        """Ask the owner's host to stop one unended job of this agent; the first request keeps its code. The host
        cancels the job's turn and ends the job (``job.due``). Return whether this call made the request."""
        for value in (agent, job):
            identifier(value)
        if outcome not in ('stopped-by-agent', 'canceled-by-member'):
            raise ProviderDenied('Invalid background job stop.')
        with self.transaction():
            return self.records.execute(Op.AGENT_JOB_STOP_UPDATE, (subject, agent, job, outcome)).rowcount == 1

    def _job_aad(self, subject, job):
        return json.dumps(['agent-job', 1, self.tenant, subject, job], separators=(',', ':')).encode()

    def agent_job_task(self, row):
        """The task of one stored job, for the turn that the wake writes."""
        cipher = self.key(row['subject'], 'history', row['conversation'])
        try:
            return cipher.decrypt(bytes(row['nonce']), bytes(row['ciphertext']),
                                  self._job_aad(row['subject'], row['id'])).decode('utf-8')
        except (InvalidTag, ValueError, TypeError):
            raise ProviderDenied('Content authentication failed.') from None

    # ADR 0243 section 5: the notes of a member's workspace, on the host.
    NOTE_SCOPES = ('shared', 'profile', 'bot')
    # ADR 0243 section 6: the host's copy of two computer reads, as bot notes of fixed identifiers
    # that name no agent. The table's closed scope check needs no incompatible migration for them.
    CONTEXT_NOTES = {'project_context': ('bot', '28d55738-6959-5d9f-a7eb-571e2b63a830'),
                     'skills_list': ('bot', 'da433a44-c910-5cd3-a9bb-a3b05f3740c0')}
    NOTE_BYTES = 16 * 1024
    # An import before this time missed notes (an export cut off at 32 agents), so it counts as none.
    # Only one dev member had one. The last slice of ADR 0243 removes this.
    NOTE_IMPORT_FLOOR = 1793820000.0

    def _note_cipher(self, subject, action):
        """A note belongs to the member, not to one conversation, so the member names the access."""
        return self.key(subject, action, subject)

    def _note_aad(self, subject, scope, bot):
        return json.dumps(['workspace-note', 1, self.tenant, subject, scope, bot], separators=(',', ':')).encode()

    def _note_checked(self, scope, bot):
        if scope not in self.NOTE_SCOPES or (scope == 'bot') != bool(bot):
            raise ProviderDenied('Invalid workspace note.')
        if bot:
            identifier(bot)

    # dezk-ai/dezk#363: the date and the conversation of each entry of an agent's own note and of the profile,
    # in a record beside the note, so that a skill can find old entries. The note text and its delimiter do not change,
    # so the Hermes memory format stays the same. The record is a bot note of an identifier that names no agent, as
    # CONTEXT_NOTES are, so it is deleted with the member's notes. Only the host's memory tool writes it; an entry that
    # was in the note before its first dated write stays undated. A changed entry takes the date of its change.
    DATED_SCOPES = ('bot', 'profile')
    NOTE_DATES = 200
    NOTE_DATES_NAMESPACE = uuid.UUID('ee112309-9471-4ff7-aa65-b5a163efc68f')

    def _note_dates_bot(self, scope, bot):
        return str(uuid.uuid5(self.NOTE_DATES_NAMESPACE, f'note-dates:{scope}:{bot}'))

    @staticmethod
    def _entry_digest(entry):
        return hashlib.sha256(entry.encode('utf-8')).hexdigest()[:16]

    def _note_text(self, cipher, subject, scope, bot):
        row = self.records.execute(Op.NOTE_SELECT, (subject, scope, bot)).fetchone()
        if row is None:
            return None
        try:
            return cipher.decrypt(bytes(row[0]), bytes(row[1]), self._note_aad(subject, scope, bot)).decode('utf-8')
        except (InvalidTag, ValueError):
            raise ProviderDenied('Content authentication failed.') from None

    def _note_dates(self, cipher, subject, scope, bot):
        """The dates record of a note: {entry digest: [time, conversation]}."""
        text = self._note_text(cipher, subject, 'bot', self._note_dates_bot(scope, bot))
        if text is None:
            return {}
        try:
            value = json.loads(text)
            if type(value) is not dict or value.get('schema') != 1 or type(value.get('entries')) is not dict:
                raise ValueError
            return {digest: item for digest, item in value['entries'].items()
                    if type(item) is list and len(item) == 2 and type(item[0]) is int
                    and (item[1] is None or type(item[1]) is str)}
        except ValueError:
            raise ProviderDenied('Invalid workspace note.') from None

    def _note_put(self, cipher, subject, scope, bot, text, moment):
        nonce = _conv().os.urandom(12)
        encrypted = cipher.encrypt(nonce, text.encode('utf-8'), self._note_aad(subject, scope, bot))
        self.records.execute(Op.NOTE_UPSERT, (subject, scope, bot, nonce, encrypted, moment))

    def note_read(self, subject, scope, bot='', *, dated=False):
        """One note's text, or None when the member has no such note. ``dated`` gives ``(text, dates)``: for each
        entry in order, ``[time, conversation]`` of its last change, or None when that is not known."""
        self._note_checked(scope, bot)
        if dated and scope not in self.DATED_SCOPES:
            raise ProviderDenied('Invalid workspace note.')
        cipher = self._note_cipher(subject, 'note-read')
        text = self._note_text(cipher, subject, scope, bot)
        if not dated:
            return text
        from ..workspace_note_tools import parse_entries
        known = self._note_dates(cipher, subject, scope, bot) if text is not None else {}
        return text, [known.get(self._entry_digest(entry)) for entry in parse_entries(text)]

    def note_write(self, subject, scope, text, bot='', *, now=None, conversation=None):
        """Store one note. With ``conversation``, also date each new or changed entry of an agent's own note or of
        the profile with this time and that conversation, in the same transaction."""
        self._note_checked(scope, bot)
        if type(text) is not str or len(text.encode('utf-8')) > self.NOTE_BYTES:
            raise ProviderDenied('Invalid workspace note.')
        if conversation is not None:
            identifier(conversation)
            if scope not in self.DATED_SCOPES:
                raise ProviderDenied('Invalid workspace note.')
        cipher = self._note_cipher(subject, 'note-write')
        moment = _conv().time.time() if now is None else now
        with self.transaction():
            self._note_replace(cipher, subject, scope, bot, text, moment, conversation)

    def _note_replace(self, cipher, subject, scope, bot, text, moment, conversation):
        if conversation is not None:
            from ..workspace_note_tools import parse_entries
            before = self._note_text(cipher, subject, scope, bot)
            known, undated = self._note_dates(cipher, subject, scope, bot), set(parse_entries(before))
            dates = {}
            for entry in parse_entries(text)[:self.NOTE_DATES]:
                digest = self._entry_digest(entry)
                if digest in known:
                    dates[digest] = known[digest]
                elif entry not in undated:
                    dates[digest] = [int(moment), conversation]
            self._note_put(cipher, subject, 'bot', self._note_dates_bot(scope, bot),
                           json.dumps({'schema': 1, 'entries': dates}, separators=(',', ':')), moment)
        self._note_put(cipher, subject, scope, bot, text, moment)

    # ADR 0317: the member's choice that one agent saves lasting facts from their messages, and the messages
    # that wait for the next batch, by name only. The record is a bot note of an identifier that names no agent, as
    # the dates of a note are, so it needs no migration and is deleted with the member's notes.
    CAPTURE_NAMESPACE = uuid.UUID('6f0c3b0e-7a53-4c57-9d5e-2f1f6d0f5a38')

    def _capture_bot(self, bot):
        identifier(bot)
        return str(uuid.uuid5(self.CAPTURE_NAMESPACE, f'memory-capture:{bot}'))

    def _capture_pending(self, cipher, subject, bot):
        """The waiting messages, ``[[conversation, message, time]]``, or None when the member did not turn it on."""
        value = self._capture_record(cipher, subject, bot)
        return value['pending'] if value and value['on'] else None

    def _capture_record(self, cipher, subject, bot):
        text = self._note_text(cipher, subject, 'bot', self._capture_bot(bot))
        if text is None:
            return None
        try:
            value = json.loads(text)
            if type(value) is not dict:
                raise ValueError
            value.setdefault('taken', [])  # A record from before this field.
            if (set(value) != {'schema', 'on', 'pending', 'taken'} or value['schema'] != 1
                    or type(value['on']) is not bool or type(value['pending']) is not list
                    or type(value['taken']) is not list):
                raise ValueError
            for message in value['taken']:
                identifier(message)
            for conversation, message, moment in value['pending']:
                identifier(conversation), identifier(message)
                if type(moment) is not int:
                    raise ValueError
        except (ValueError, TypeError):
            raise ProviderDenied('Invalid memory capture record.') from None
        return value

    def _capture_put(self, cipher, subject, bot, on, pending, taken, moment):
        """``taken`` names the turns that took a batch and did not save yet. A new choice of the member empties it, so
        a call that runs during the change saves nothing."""
        self._note_put(cipher, subject, 'bot', self._capture_bot(bot), json.dumps(
            {'schema': 1, 'on': on, 'pending': pending, 'taken': taken}, separators=(',', ':')), moment)

    def memory_capture(self, subject, bot):
        """Whether the member turned memory capture on for this agent. It is off by default."""
        return self._capture_pending(self._note_cipher(subject, 'note-read'), subject, bot) is not None

    def set_memory_capture(self, subject, bot, on):
        """The member's own choice for their notes; a shared agent gives no choice to another member. Off drops the
        waiting messages, so a message from before the next choice is never read."""
        if type(on) is not bool:
            raise ProviderDenied('Invalid memory capture choice.')
        cipher = self._note_cipher(subject, 'note-write')
        with self.transaction():
            if (self._capture_pending(cipher, subject, bot) is not None) is not on:
                self._capture_put(cipher, subject, bot, on, [], [], _conv().time.time())

    def delete_memory_capture(self, subject, bot):
        """Remove the member's memory-capture choice and waiting names for a deleted agent; needs no key."""
        identifier(subject)
        with self.transaction():
            self.records.execute(Op.NOTE_DELETE, (subject, 'bot', self._capture_bot(bot)))

    def take_memory_batch(self, subject, bot, conversation, message, *, ready):
        """Add this turn's message to the waiting ones, and take this conversation's batch when it is due and the
        caller is ``ready``. Other conversations' waiting messages stay queued. A taken batch is gone, so a failed
        call is never repeated. Returns ``[[conversation, message, time]]``."""
        from ..memory_capture import BATCH_MESSAGES, BATCH_SECONDS, PENDING_MESSAGES
        identifier(conversation), identifier(message)
        cipher, moment = self._note_cipher(subject, 'note-write'), int(_conv().time.time())
        with self.transaction():
            record = self._capture_record(cipher, subject, bot)
            if record is None or not record['on']:
                return []
            pending, turns = record['pending'], record['taken']
            if message not in [item[1] for item in pending]:
                pending = [*pending, [conversation, message, moment]][-PENDING_MESSAGES:]
            here = [item for item in pending if item[0] == conversation]
            due = ready and here and (len(here) >= BATCH_MESSAGES or moment - here[0][2] >= BATCH_SECONDS)
            taken = here[:BATCH_MESSAGES] if due else []
            if taken:
                taken_ids = {item[1] for item in taken}
                remaining = [item for item in pending if item[1] not in taken_ids]
                turns = [*(turn for turn in turns if turn != message), message][-PENDING_MESSAGES:]
            else:
                remaining = pending
            self._capture_put(cipher, subject, bot, True, remaining, turns, moment)
        return taken

    def remembered(self, cipher, subject, conversation, message):
        """The facts that this turn saved, and the agent whose note has them."""
        value = self.read(cipher, subject, conversation, message, 'remembered', 0)
        if (not isinstance(value, dict) or set(value) != {'bot', 'facts'} or type(value['facts']) is not list
                or any(type(fact) is not str for fact in value['facts'])):
            raise ProviderDenied('Invalid remembered content.')
        return value

    def _remembers(self, subject, conversation, message):
        return self.records.execute(Op.OBSERVE_DELIVERY_SELECT, (
            subject, conversation, message, 'remembered', 0)).fetchone() is not None

    def save_learned(self, subject, bot, conversation, message, facts):
        """Add facts to the agent's own note under the rules of the ``memory`` tool, and keep what was added with the
        turn for the member. Nothing is removed for room. Returns the added facts."""
        from ..memory_capture import FACTS, LEARNED, fact_checked
        from ..workspace_note_tools import NoteTool, parse_entries
        try:
            if type(facts) is not list or not 1 <= len(facts) <= FACTS:
                raise ValueError
            facts = [fact_checked(fact) for fact in facts]
        except ValueError:
            raise ProviderDenied('Invalid learned facts.') from None
        cipher, marks = self._note_cipher(subject, 'note-write'), self.key(subject, 'append', conversation, message)
        moment, saved = _conv().time.time(), []
        with self.transaction():
            record = self._capture_record(cipher, subject, bot)
            if record is None or not record['on']:
                raise ProviderDenied('Memory capture is off.')
            if message not in record['taken']:
                raise ProviderDenied('This turn took no batch since the member turned memory capture on.')
            if self._remembers(subject, conversation, message):
                raise ProviderDenied('This turn already saved its facts.')
            self._capture_put(cipher, subject, bot, True, record['pending'],
                              [turn for turn in record['taken'] if turn != message], moment)
            note = [self._note_text(cipher, subject, 'bot', bot)]
            tool = NoteTool(lambda target: note[0], lambda target, text: note.__setitem__(0, text))
            for fact in facts:
                known = [entry.removeprefix(LEARNED) for entry in parse_entries(note[0])]
                if fact not in known and tool.add('memory', LEARNED + fact)['success']:
                    saved.append(fact)
            if saved:
                self._note_replace(cipher, subject, 'bot', bot, note[0], moment, conversation)
                self.write(marks, subject, conversation, message, 'remembered', 0, {'bot': bot, 'facts': saved})
        return saved

    def undo_learned(self, subject, conversation, message):
        """The member's one step: remove what a turn saved, with its notice. An entry that changed since then stays."""
        from ..memory_capture import LEARNED
        from ..workspace_note_tools import ENTRY_DELIMITER, parse_entries
        identifier(message)
        marks, cipher = self.key(subject, 'feedback', conversation), self._note_cipher(subject, 'note-write')
        with self.transaction():
            if not self._remembers(subject, conversation, message):
                raise ProviderDenied('Nothing to undo.')
            value = self.remembered(marks, subject, conversation, message)
            entries = parse_entries(self._note_text(cipher, subject, 'bot', value['bot']))
            saved = {LEARNED + fact for fact in value['facts']}
            kept = [entry for entry in entries if entry not in saved]
            if len(kept) < len(entries):
                self._note_replace(cipher, subject, 'bot', value['bot'], ENTRY_DELIMITER.join(kept),
                                   _conv().time.time(), conversation)
            self.records.execute(Op.REMEMBERED_DELETE, (conversation, subject, message))
        return {'removed': len(entries) - len(kept), 'changed': len(saved - set(entries))}

    def member_note_read(self, subject, scope, bot=''):
        """One note of the member, authorized as a history read, for the chat notes view."""
        self._note_checked(scope, bot)
        cipher = self._note_cipher(subject, 'history')
        text = self._note_text(cipher, subject, scope, bot)
        present = bool(text)
        value = text if present else ''
        return {
            'scope': scope,
            'exists': present,
            'version': hashlib.sha256(value.encode('utf-8')).hexdigest() if present else 'absent',
            'text': value,
            'size': len(value.encode('utf-8')),
            'limit': self.NOTE_BYTES,
        }

    def member_note_append(self, subject, scope, text, day, bot='', *, now=None):
        """Add one dated /remember line to the member's own or shared host note."""
        from ..workspace_files import NoteTextRefused, note_entry
        from ..workspace_note_tools import NOTES_BUDGET
        self._note_checked(scope, bot)
        if scope == 'profile':
            raise ProviderDenied('Invalid workspace note.')
        try:
            entry = note_entry(text, day).strip()
        except NoteTextRefused as exc:
            return {'error': exc.code, 'message': exc.message}
        cipher = self._note_cipher(subject, 'submit')
        moment = _conv().time.time() if now is None else now
        with self.transaction():
            current = (self._note_text(cipher, subject, scope, bot) or '').rstrip()
            result = (current + '\n\u00a7\n' if current else '') + entry + '\n'
            size = len(result.encode('utf-8'))
            if len(result) - 1 > NOTES_BUDGET or size > self.NOTE_BYTES:
                return {'error': 'too-large', 'message': 'This note is full. Type /memory to tidy it, then try again.'}
            self._note_put(cipher, subject, scope, bot, result, moment)
        return {
            'scope': scope,
            'version': hashlib.sha256(result.encode('utf-8')).hexdigest(),
            'size': size,
            'limit': self.NOTE_BYTES,
        }

    def member_note_save(self, subject, scope, text, version, bot='', *, now=None):
        """Replace or clear one host note when its stored version still matches."""
        from ..workspace_files import NoteTextRefused, checked_note_text
        self._note_checked(scope, bot)
        if type(version) is not str or (version != 'absent' and not re.fullmatch(r'[0-9a-f]{64}', version)):
            raise ProviderDenied('Invalid workspace note.')
        try:
            if type(text) is str:
                try:
                    raw_size = len(text.encode('utf-8'))
                except UnicodeError:
                    raw_size = 0
                if raw_size > self.NOTE_BYTES:
                    return {'error': 'too-large', 'message': 'The notes can be at most 16 KiB. Make them shorter.'}
            cleaned = checked_note_text(text)
        except NoteTextRefused as exc:
            return {'error': exc.code, 'message': exc.message}
        cipher = self._note_cipher(subject, 'submit')
        moment = _conv().time.time() if now is None else now
        size = len(cleaned.encode('utf-8'))
        with self.transaction():
            current = self._note_text(cipher, subject, scope, bot)
            current_version = hashlib.sha256(current.encode('utf-8')).hexdigest() if current else 'absent'
            if current_version != version:
                return {'error': 'changed',
                        'message': 'The notes changed after you opened them. Refresh, then edit them again.'}
            self._note_put(cipher, subject, scope, bot, cleaned, moment)
        return {
            'scope': scope,
            'version': hashlib.sha256(cleaned.encode('utf-8')).hexdigest() if cleaned else 'absent',
            'size': size,
            'limit': self.NOTE_BYTES,
        }

    # Set by ConversationService.open_conversation: the members whose notes are known to be on the host
    # (decision D), or None to read each time. Only notes_delete and a member's erase end that state.
    notes_known = None

    def notes_imported(self, subject):
        """Whether this member's notes came from their computer. It reads no note."""
        identifier(subject)
        known = self.notes_known
        if known is not None and (self.tenant, subject) in known:
            return True
        row = self.records.execute(Op.NOTE_IMPORT_SELECT, (subject,)).fetchone()
        imported = row is not None and row[0] >= self.NOTE_IMPORT_FLOOR
        if imported and known is not None and not self.records.in_transaction:
            # Not inside a write, whose rollback would undo an import that this read saw.
            if len(known) >= 65536:
                known.clear()
            known.add((self.tenant, subject))
        return imported

    def note_import(self, subject, notes, *, now=None):
        """The one import from a member's computer: ``[(scope, bot, text)]``, all or nothing.
        A note that the member wrote on the host first stays; a repeat changes nothing."""
        identifier(subject)
        moment = _conv().time.time() if now is None else now
        cipher = self._note_cipher(subject, 'note-write')
        with self.transaction():
            if self.notes_imported(subject):
                return False
            held = {(row[0], row[1]) for row in self.records.execute(Op.NOTE_LIST, (subject,)).fetchall()}
            for scope, bot, text in notes:
                self._note_checked(scope, bot)
                if type(text) is not str or len(text.encode('utf-8')) > self.NOTE_BYTES:
                    raise ProviderDenied('Invalid workspace note.')
                if (scope, bot) in held:
                    continue
                nonce = _conv().os.urandom(12)
                encrypted = cipher.encrypt(nonce, text.encode('utf-8'), self._note_aad(subject, scope, bot))
                self.records.execute(Op.NOTE_UPSERT, (subject, scope, bot, nonce, encrypted, moment))
            self.records.execute(Op.NOTE_IMPORT_DELETE, (subject,))
            self.records.execute(Op.NOTE_IMPORT_INSERT, (subject, moment))
        return True

    def notes_delete(self, subject):
        """Remove a member's notes and import record, for a workspace deletion."""
        identifier(subject)
        if self.notes_known is not None:
            self.notes_known.discard((self.tenant, subject))
        with self.transaction():
            self.records.execute(Op.NOTE_DELETE_ALL, (subject,))
            self.records.execute(Op.NOTE_IMPORT_DELETE, (subject,))
        if self.notes_known is not None:
            self.notes_known.discard((self.tenant, subject))

    # ADR 0202 /learn: an inactive personal skill draft, encrypted with the turn that made it.
    SKILL_DRAFTS = 4
    SKILL_DRAFT_SECONDS = 24 * 3600

    def _skill_draft_rows(self, cipher, subject, conversation):
        """(message, sequence, value) of each live draft; expired drafts are removed."""
        rows = self.records.execute(Op.SKILL_DRAFT_ROWS_SELECT, (conversation, subject)).fetchall()
        live = []
        for message, sequence in rows:
            value = self.read(cipher, subject, conversation, message, 'skill-draft', sequence)
            if (not isinstance(value, dict) or set(value) != {'id', 'bot', 'name', 'description', 'text', 'created'}
                    or type(value['created']) not in (int, float)):
                raise ProviderDenied('Skill draft authentication failed.')
            if value['created'] + self.SKILL_DRAFT_SECONDS <= _conv().time.time():
                self.records.execute(Op.SKILL_DRAFT_ROWS_DELETE, (conversation, subject, message, sequence))
                continue
            live.append((message, sequence, value))
        return live

    def add_skill_draft(self, subject, conversation, message, bot, name, description, text, *, operation='history'):
        """Keep one inactive draft for the conversation's owner; nothing is saved on the computer."""
        for value in (subject, conversation, message, bot):
            identifier(value)
        cipher = self.key(subject, operation, conversation)
        with self.transaction():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            live = self._skill_draft_rows(cipher, subject, conversation)
            if len(live) >= self.SKILL_DRAFTS:
                return {'refused': 'This conversation already has four skill drafts. Ask the user to save or '
                                   'cancel one first.'}
            used = {sequence for row_message, sequence, _ in live if row_message == message}
            used |= {row[0] for row in self.records.execute(Op.ADD_SKILL_DRAFT_SELECT, (conversation, subject, message))}
            sequence = next(index for index in range(self.SKILL_DRAFTS + 1) if index not in used)
            draft = {'id': str(_conv().uuid4()), 'bot': bot, 'name': name, 'description': description, 'text': text,
                     'created': _conv().time.time()}
            self.write(cipher, subject, conversation, message, 'skill-draft', sequence, draft)
        return {'id': draft['id'], 'state': 'pending', 'name': name}

    def skill_draft(self, subject, conversation, draft):
        """The owner's live draft, or not found when it was closed, expired, or is another's."""
        identifier(subject)
        identifier(conversation)
        identifier(draft)
        cipher = self.key(subject, 'history', conversation)
        with self.transaction():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            for _message, _sequence, value in self._skill_draft_rows(cipher, subject, conversation):
                if value['id'] == draft:
                    return {key: value[key] for key in ('id', 'name', 'description', 'text', 'created')}
        raise ProviderDenied('Skill draft not found.')

    def close_skill_draft(self, subject, conversation, draft):
        """Remove one draft after the member's Save or Cancel."""
        identifier(subject)
        identifier(conversation)
        identifier(draft)
        cipher = self.key(subject, 'feedback', conversation)
        with self.transaction():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            for message, sequence, value in self._skill_draft_rows(cipher, subject, conversation):
                if value['id'] == draft:
                    self.records.execute(Op.SKILL_DRAFT_ROWS_DELETE, (conversation, subject, message, sequence))
                    return True
        raise ProviderDenied('Skill draft not found.')

    def attachments(self, subject, conversation, message):
        """ADR 0141: the message's attachment records, from the user record."""
        from ..chat_attachments import attachment_records
        cipher = self.key(subject, 'history', conversation)
        user = self.read(cipher, subject, conversation, message, 'user', 0)
        return attachment_records(user.get('attachments', []))

    # ADR 0141 "Encrypted attachments" (2026-10-09): each attached file's data
    # key, kept wrapped under the member's content key. Deleting a row makes
    # that file's ciphertext unreadable wherever a copy survives.
    def _attachment_key_aad(self, subject, attachment, size, sha256):
        return json.dumps([1, 'attachment-key', self.tenant, subject, attachment, size, sha256],
                          separators=(',', ':')).encode()

    def _member_cipher(self, subject):
        key = self.resolve_key(self.tenant, subject)
        if not isinstance(key, bytes) or len(key) != 32:
            raise ProviderDenied('Conversation custody unavailable.')
        return _conv().AESGCM(key)

    def wrap_attachment_key(self, subject, attachment, key, size, sha256):
        """Keep one new file's data key under the member's own key, released
        for the member's own login; a second wrap of one file is refused."""
        from ..chat_attachments import ATTACHMENT_LIMIT
        identifier(subject)
        identifier(attachment)
        if (not isinstance(key, bytes) or len(key) != 32 or type(size) is not int
                or not 0 < size <= ATTACHMENT_LIMIT or type(sha256) is not str
                or not re.fullmatch(r'[0-9a-f]{64}', sha256)):
            raise ProviderDenied('Invalid attachment key.')
        cipher = self._member_cipher(subject)
        nonce = _conv().os.urandom(12)
        wrapped = cipher.encrypt(nonce, key, self._attachment_key_aad(subject, attachment, size, sha256))
        with self.transaction():
            try:
                self.records.execute(Op.WRAP_ATTACHMENT_KEY_INSERT,
                                (attachment, subject, size, sha256, nonce, wrapped, _conv().time.time()))
            except ConversationConflict:
                raise ProviderDenied('Conflicting attachment key.') from None
        return True

    def _attachment_key(self, cipher, subject, attachment, size=None, sha256=None):
        row = self.records.execute(Op.ATTACHMENT_KEY_SELECT, (attachment, subject)).fetchone()
        if row is None or (size is not None and (row[0], row[1]) != (size, sha256)):
            raise ProviderDenied('Attachment not found.')
        try:
            return cipher.decrypt(row[2], row[3], self._attachment_key_aad(subject, attachment, row[0], row[1]))
        except InvalidTag:
            raise ProviderDenied('Attachment not found.') from None

    def own_attachment_key(self, subject, attachment):
        """The data key of one of the member's own files, for their own login."""
        identifier(subject)
        identifier(attachment)
        return self._attachment_key(self._member_cipher(subject), subject, attachment)

    def turn_attachment_key(self, subject, conversation, message, attachment):
        """The data key of one file the admitted message carries; any other
        file, the member's or another's, does not exist here."""
        return self.turn_attachment(subject, conversation, message, attachment)[1]

    def turn_attachment(self, subject, conversation, message, attachment):
        """One file's record on the message and its data key, released
        through this store's custody access."""
        from ..chat_attachments import attachment_records
        identifier(attachment)
        cipher = self.key(subject, 'history', conversation)
        user = self.read(cipher, subject, conversation, message, 'user', 0)
        record = next((item for item in attachment_records(user.get('attachments', []))
                       if item['id'] == attachment), None)
        if record is None:
            raise ProviderDenied('Attachment not found.')
        return record, self._attachment_key(cipher, subject, attachment, record['size'], record['sha256'])

    def record_shown_file(self, subject, conversation, message, name, title, data, path=None, of=None):
        """ADR 0145: keep one file the turn shows as its own encrypted content.

        The type comes from the bytes and the name; the record holds the
        digest, and the bytes are stored in bounded parts under the same key
        as the answer. Returns the summary, or a refusal when the turn already
        shows its limit of files. ADR 0178: the workspace path, when the bot
        named one, groups the file's versions within the conversation."""
        from ..shown_files import PRESENTATIONS, SHOWN_PER_TURN, STORE_CHUNK, meta_checked, sniff, summary
        cipher = self.key(subject, 'append', conversation, message)
        with self.transaction():
            self.read(cipher, subject, conversation, message, 'user', 0)
            if self.terminal_exists(subject, conversation, message):
                raise ProviderDenied('Turn already ended.')
            index = self.records.execute(Op.RECORD_SHOWN_FILE_SELECT, (subject, conversation, message)).fetchone()[0] + 1
            if index > SHOWN_PER_TURN:
                return {'refused': 'limit'}
            if of is not None:
                # Slides name a deck that this turn showed and that has no slides yet.
                shown = [meta for _index, meta in self._shown_meta(cipher, subject, conversation, message)]
                if (not any(meta['id'] == of and meta['type'] in PRESENTATIONS for meta in shown)
                        or any(meta.get('of') == of for meta in shown)):
                    raise ProviderDenied('Slides name no shown deck.')
            meta = meta_checked({'id': str(_conv().uuid4()), 'name': name, 'title': title, 'type': sniff(name, data),
                                 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                                 'parts': -(-len(data) // STORE_CHUNK), 'created': round(_conv().time.time(), 3),
                                 **({'path': path} if path is not None else {}), **({'of': of} if of is not None else {})})
            self.write(cipher, subject, conversation, message, 'shown', index, meta)
            for part in range(meta['parts']):
                piece = data[part * STORE_CHUNK:(part + 1) * STORE_CHUNK]
                self.write(cipher, subject, conversation, message, 'shown-part', index * 1024 + part,
                           {'data': base64.b64encode(piece).decode('ascii')})
        return summary(meta)

    def _shown_meta(self, cipher, subject, conversation, message):
        from ..shown_files import meta_checked
        rows = self.records.execute(Op.SHOWN_META_SELECT, (subject, conversation, message)).fetchall()
        return [(row[0], meta_checked(self.read(cipher, subject, conversation, message, 'shown', row[0])))
                for row in rows]

    def shown_open(self, subject, conversation, message, file):
        """ADR 0178: one key release for one file read: the key, the file's place
        in the turn, and its record. The parts are then read with `shown_read`."""
        identifier(message)
        identifier(file)
        cipher = self.key(subject, 'history', conversation)
        with self.transaction():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            found = next(((index, meta) for index, meta in self._shown_meta(cipher, subject, conversation, message)
                          if meta['id'] == file), None)
        if found is None:
            raise ProviderDenied('Shown file not found.')
        return cipher, found[0], found[1]

    def shown_read(self, cipher, subject, conversation, message, index, meta, part):
        """One stored part of a file `shown_open` found, read with its key. A
        conversation deleted since the file was opened has no parts to read."""
        if type(part) is not int or not 0 <= part < meta['parts']:
            raise ProviderDenied('Shown file not found.')
        self.read(cipher, subject, conversation, conversation, 'conversation', 0)
        data = self.read(cipher, subject, conversation, message, 'shown-part', index * 1024 + part)
        if type(data) is not dict or set(data) != {'data'} or type(data['data']) is not str:
            raise ProviderDenied('Shown file part is invalid.')
        return data['data']

    def shown_versions(self, subject, conversation, path, limit=100):
        """ADR 0178: the versions of one workspace file the conversation's turns
        showed, oldest first, read under one key. A record kept before paths were
        recorded has none and is not a version of any path."""
        from ..shown_files import history_summary, meta_checked, workspace_path
        if workspace_path(path) != path:
            raise ProviderDenied('Invalid shown file path.')
        cipher = self.key(subject, 'history', conversation)
        versions = []
        with self.transaction():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            rows = self.records.execute(Op.SHOWN_VERSIONS_SELECT, (subject, conversation)).fetchall()
            for message, sequence in rows:
                meta = meta_checked(self.read(cipher, subject, conversation, message, 'shown', sequence))
                if meta.get('path') == path:
                    versions.append({**history_summary(meta), 'message': message, 'sha256': meta['sha256']})
        return versions[-limit:]

    def conversation_files(self, subject, conversation):
        """ADR 0189: the home files the newest turns' bots read or wrote, from
        host-observed file tool calls and shown files, as untrusted path labels.
        No file content, tool result or other argument leaves this read."""
        from ..conversation_files import TURN_LIMIT, home_path, merged, tool_events
        cipher = self.key(subject, 'history', conversation)
        with self.read_snapshot(), self.record_scope():
            self.read(cipher, subject, conversation, conversation, 'conversation', 0)
            rows = self.records.execute(Op.CONVERSATION_FILES_SELECT, (subject, conversation, TURN_LIMIT + 1)).fetchall()
            messages = [row[0] for row in rows[:TURN_LIMIT]]
            finished = self._turn_times(subject, conversation, messages)
            started = self._turn_times(subject, conversation, messages, 'turn.started')
            events = []
            for message in messages:
                at = finished.get(message) or started.get(message)
                if self.records.execute(Op.AGENT_TURN_EXISTS_SELECT, (subject, conversation, message)).fetchone():
                    records = self.agent_records_with_cipher(cipher, subject, conversation, message)
                    events.extend((path, op, at) for path, op in tool_events(records))
                for _, meta in self._shown_meta(cipher, subject, conversation, message):
                    path = home_path(meta.get('path'))
                    if path is not None:
                        events.append((path, 'read', meta.get('created', at)))
        if self.authorize(self.tenant, subject, 'history', conversation, None) is not True:
            raise ProviderDenied('Content access denied.')
        return merged(events, truncated=len(rows) > TURN_LIMIT)
