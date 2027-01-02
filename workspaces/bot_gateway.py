"""Closed host adapter for the first private text-bot turn.

The web layer supplies only its authenticated session cookie and bounded text.
Conversation ownership, dispatch authority, and model execution stay behind
their respective data-plane and broker callbacks.
"""
from typing import Protocol

from .conversations import (FEEDBACK_COMMENT_LIMIT, FEEDBACK_RATINGS, bounded_text, conversation_query_checked,
                            conversation_title_checked, identifier, search_cursor_checked)
from .errors import ProviderDenied



def _instructions(value):
    """An agent may have no instructions; the form marks them optional and the store keeps ''."""
    if value != '':
        bounded_text(value, 8192)

class PrivateContent(Protocol):
    """The owner-free closed content call used by the chat adapter."""

    def __call__(self, request: dict): ...


# A key that the request leaves out, as distinct from a value that it sends.
_ABSENT = object()


class BotGateway:
    def __init__(self, *, content: PrivateContent, dispatch, history, cancel=None, activity=None, run_usage=None,
                 activity_stop=None, jobs=None, goal=None, answer=None):
        self.content, self.dispatch, self.history_reader = content, dispatch, history
        self.cancel_reader = cancel
        self.activity_reader = activity
        self.run_usage_reader = run_usage
        self.jobs_reader = jobs
        self.goal_reader = goal
        self.answer_writer = answer
        self.activity_stopper = activity_stop

    def create(self, cookie, bot=None, previous=None):
        """A conversation for one of the owner's bots (ADR 0052); none is the default.
        ``previous`` names the conversation a context reset replaces; the content
        service carries its attached skills when it is the owner's with the same bot."""
        _session(cookie)
        request = {'action': 'create', 'cookie': cookie}
        if bot is not None:
            identifier(bot)
            request['bot'] = bot
        if previous is not None:
            identifier(previous)
            request['previous'] = previous
        return self.content(request)

    def bots(self, cookie, assistants=()):
        _session(cookie)
        from .assistant_contract import kinds
        if any(kind not in kinds() for kind in assistants):
            raise ProviderDenied('Invalid assistant kinds.')
        return self.content({'action': 'bots', 'cookie': cookie,
                             **({'assistants': sorted(set(assistants))} if assistants else {})})

    def assistant_calls(self, cookie):
        """ADR 0209 phase 2: the run owner's pending assistant calls, for the open assistant page."""
        _session(cookie)
        return self.content({'action': 'assistant_calls', 'cookie': cookie})

    def assistant_result(self, cookie, answer):
        """One signed answer from the control plane, checked by the content service."""
        _session(cookie)
        from .assistant_contract import AssistantContractError, answer_checked
        try:
            answer_checked(answer)
        except AssistantContractError:
            raise ProviderDenied('Invalid assistant answer.') from None
        return self.content({'action': 'assistant_result', 'cookie': cookie, 'answer': answer})

    def assistant_unavailable(self, cookie, call):
        """The control plane did not answer this call: end it now with a plain message."""
        _session(cookie)
        identifier(call)
        return self.content({'action': 'assistant_unavailable', 'cookie': cookie, 'call': call})

    def conversations(self, cookie, before=None, bot=None):
        """The caller's current conversation per bot, with titles."""
        _session(cookie)
        request = {'action': 'conversations', 'cookie': cookie}
        if before is not None:
            request['before'] = before
        if bot is not None:
            request['bot'] = bot
        return self.content(request)

    def past_conversations(self, cookie, bot, before=None):
        """The caller's earlier conversations with one bot, newest first, with titles."""
        _session(cookie)
        identifier(bot)
        request = {'action': 'past_conversations', 'cookie': cookie, 'bot': bot}
        if before is not None:
            if type(before) is not int or before < 1:
                raise ProviderDenied('Invalid conversation list cursor.')
            request['before'] = before
        return self.content(request)

    def reopen_conversation(self, cookie, conversation):
        """Make one of the caller's earlier conversations its bot's current one."""
        _session(cookie)
        identifier(conversation)
        return self.content({'action': 'reopen_conversation', 'cookie': cookie, 'conversation': conversation})

    def active(self, cookie):
        """The owner's current bot contexts, without decrypting their history."""
        _session(cookie)
        return self.content({'action': 'active', 'cookie': cookie})

    def ensure(self, cookie, bot=None):
        """Open the bot's current context or create its first one atomically."""
        _session(cookie)
        if bot is not None:
            identifier(bot)
        request = {'action': 'ensure', 'cookie': cookie}
        if bot is not None:
            request['bot'] = bot
        return self.content(request)


    def activity_state(self, cookie, range=None):
        """ADR 0178: the company activity view, over the last hour or a longer range
        up to the company's reach; the content service checks the standing."""
        _session(cookie)
        if not callable(self.activity_reader):
            raise ProviderDenied('Activity view unavailable.')
        return self.activity_reader(cookie) if range is None else self.activity_reader(cookie, range)

    def activity_ack(self, cookie, owner, bot, at):
        """ADR 0178: acknowledge one failed run in the company activity view."""
        _session(cookie)
        identifier(owner)
        if bot is not None:
            identifier(bot)
        if type(at) not in (int, float) or not 0 < at < 2**40:
            raise ProviderDenied('Invalid activity acknowledgement.')
        return self.content({'action': 'activity_ack', 'cookie': cookie, 'owner': owner, 'bot': bot, 'at': at})

    def activity_stop(self, cookie, owner, bot, since):
        """ADR 0195: an administrator stops a member's running bot turn from Activity."""
        _session(cookie)
        identifier(owner)
        if bot is not None:
            identifier(bot)
        if type(since) not in (int, float) or not 0 < since < 2**40:
            raise ProviderDenied('Invalid activity stop.')
        if not callable(self.activity_stopper):
            raise ProviderDenied('Activity stop unavailable.')
        return self.activity_stopper(cookie, owner, bot, since)

    def bot_create(self, cookie, name, instructions, icon=None):
        _session(cookie)
        bounded_text(name, 80)
        _instructions(instructions)
        return self.content({'action': 'bot_create', 'cookie': cookie, 'name': name, 'instructions': instructions,
                             **_icon_field(icon)})

    def bot_update(self, cookie, bot, name, instructions, icon=None):
        _session(cookie)
        identifier(bot)
        bounded_text(name, 80)
        _instructions(instructions)
        return self.content({'action': 'bot_update', 'cookie': cookie, 'bot': bot, 'name': name, 'instructions': instructions,
                             **_icon_field(icon)})

    def bot_catalog_skills(self, cookie, bot, on):
        """Whether a message can bring in a catalog skill that the agent has not selected."""
        _session(cookie)
        identifier(bot)
        if type(on) is not bool:
            raise ProviderDenied('Invalid catalog skills choice.')
        return self.content({'action': 'bot_catalog_skills', 'cookie': cookie, 'bot': bot, 'on': on})

    def bot_own_browser(self, cookie, bot, on):
        """Whether an automated turn of the agent browses in the agent's own session."""
        _session(cookie)
        identifier(bot)
        if type(on) is not bool:
            raise ProviderDenied('Invalid browser choice.')
        return self.content({'action': 'bot_own_browser', 'cookie': cookie, 'bot': bot, 'on': on})

    def bot_job_spend(self, cookie, bot, micros):
        """The spend limit of each later background job of the agent, or None for the default (ADR 0316)."""
        _session(cookie)
        identifier(bot)
        if micros is not None and type(micros) is not int:
            raise ProviderDenied('Invalid job spend limit.')
        return self.content({'action': 'bot_job_spend', 'cookie': cookie, 'bot': bot, 'micros': micros})

    def bot_memory_capture(self, cookie, bot, on=None):
        """ADR 0317: whether the agent saves lasting facts from the member's messages. ``on`` sets the choice."""
        _session(cookie)
        identifier(bot)
        if on is not None and type(on) is not bool:
            raise ProviderDenied('Invalid memory capture choice.')
        return self.content({'action': 'bot_memory_capture', 'cookie': cookie, 'bot': bot,
                             **({} if on is None else {'on': on})})

    def bot_proposal(self, cookie, proposal):
        """ADR 0052 amendment 2026-10-08: the owner's view of a bot's proposed instructions."""
        _session(cookie)
        identifier(proposal)
        return self.content({'action': 'bot_proposal', 'cookie': cookie, 'proposal': proposal})

    def bot_proposal_decide(self, cookie, proposal, decision):
        _session(cookie)
        identifier(proposal)
        if decision not in ('approve', 'decline'):
            raise ProviderDenied('Invalid proposal decision.')
        return self.content({'action': 'bot_proposal_decide', 'cookie': cookie, 'proposal': proposal,
                             'decision': decision})

    def bot_delete(self, cookie, bot):
        _session(cookie)
        identifier(bot)
        return self.content({'action': 'bot_delete', 'cookie': cookie, 'bot': bot})

    def bot_share(self, cookie, bot, subject):
        """Share the definition with a named subject of the tenant (ADR 0010 row 3)."""
        _session(cookie)
        identifier(bot); identifier(subject)
        return self.content({'action': 'bot_share', 'cookie': cookie, 'bot': bot, 'subject': subject})

    def bot_unshare(self, cookie, bot, subject):
        _session(cookie)
        identifier(bot); identifier(subject)
        return self.content({'action': 'bot_unshare', 'cookie': cookie, 'bot': bot, 'subject': subject})

    def conversation_bot(self, cookie, conversation):
        _session(cookie)
        identifier(conversation)
        return self.content({'action': 'turn_bot', 'cookie': cookie, 'conversation': conversation})

    def submit(self, cookie, conversation, request, text, attachments=None, spoken=_ABSENT, voice_status=_ABSENT):
        _session(cookie)
        if spoken is not _ABSENT and spoken is not True:
            raise ProviderDenied('Invalid spoken mark.')  # ADR 0305: true or absent
        cleaned_voice = None
        if voice_status is not _ABSENT:
            from .voice_tools import optional_voice_status
            cleaned_voice = optional_voice_status(voice_status)
        identifier(conversation)
        identifier(request)
        bounded_text(text, 16384)
        if attachments is not None:
            from .chat_attachments import attachment_records
            attachments = attachment_records(attachments)
        # The conversation's bot must admit a turn before the text is stored
        # (ADR 0052): a suspended, deleted or unshared bot refuses here, so no
        # user turn is recorded that nothing will answer.
        answer = self.content({'action': 'turn_bot', 'cookie': cookie, 'conversation': conversation})
        if (not isinstance(answer, dict)
                or set(answer) - {'computer_on_demand'} != {'bot', 'bot_version', 'name'}):
            raise ProviderDenied('Agent unavailable for this conversation.')
        if answer['bot_version'] is not None:
            identifier(answer['bot_version'])
        message = self.content({'action': 'submit', 'cookie': cookie, 'conversation': conversation,
                                'request': request, 'text': text,
                                **({'attachments': attachments} if attachments else {}),
                                **({'spoken': True} if spoken is True else {}),
                                **({'voice_status': cleaned_voice} if cleaned_voice is not None else {})})
        claim = self.dispatch(cookie, conversation, message, bot_version=answer['bot_version'])
        if not isinstance(claim, dict) or set(claim) != {'run', 'generation', 'message'}:
            raise ProviderDenied('Bot dispatch admission unavailable.')
        if claim['message'] != message:
            raise ProviderDenied('Bot dispatch binding conflict.')
        return claim

    def history(self, cookie, conversation):
        _session(cookie)
        identifier(conversation)
        return self.history_reader({'action': 'history', 'cookie': cookie, 'conversation': conversation})

    def attachment_wrap(self, cookie, attachment, key, size, sha256):
        """ADR 0141: the content service keeps a new file's data key under the
        member's own key; the edge then forgets it."""
        from .chat_attachments import key_value
        _session(cookie)
        identifier(attachment)
        if self.content({'action': 'attachment_wrap', 'cookie': cookie, 'attachment': attachment,
                         'key': key_value(key), 'size': size, 'sha256': sha256}) is not True:
            raise ProviderDenied('Attachment key unavailable.')

    def attachment_key(self, cookie, attachment):
        """ADR 0141: the data key of one of the member's own files, for a preview."""
        from .chat_attachments import key_bytes
        _session(cookie)
        identifier(attachment)
        answer = self.content({'action': 'attachment_key', 'cookie': cookie, 'attachment': attachment})
        return key_bytes(answer.get('key') if type(answer) is dict else None)

    def shown_file(self, cookie, conversation, message, file):
        """ADR 0145: the bytes of one file a turn showed, for the conversation's
        owner, read part by part and checked against the stored digest."""
        import base64
        import hashlib
        from .shown_files import meta_checked
        _session(cookie)
        identifier(conversation)
        identifier(message)
        identifier(file)
        data, meta, read = bytearray(), None, None
        for part in range(1024):
            # ADR 0178: the first part's answer names a read that keeps the key for the rest.
            answer = self.content({'action': 'shown_file', 'cookie': cookie, 'conversation': conversation,
                                   'message': message, 'file': file, 'part': part, **({'read': read} if read else {})})
            if type(answer) is not dict or answer.get('part') != part or type(answer.get('data')) is not str:
                raise ProviderDenied('Shown file unavailable.')
            read = answer.get('read') if type(answer.get('read')) is str else None
            current = meta_checked({key: answer.get(key) for key in
                                    ('id', 'name', 'title', 'type', 'size', 'sha256', 'parts')})
            if current['id'] != file or (meta is not None and current != meta):
                raise ProviderDenied('Shown file changed while read.')
            meta = current
            data += base64.b64decode(answer['data'], validate=True)
            if part + 1 == meta['parts']:
                break
        if len(data) != meta['size'] or hashlib.sha256(data).hexdigest() != meta['sha256']:
            raise ProviderDenied('Shown file does not match its record.')
        return meta, bytes(data)

    def shown_versions(self, cookie, conversation, path):
        """ADR 0178: the versions of one workspace file the owner's conversation
        showed, oldest first: each one's turn, identifier, size, digest and time."""
        from .shown_files import workspace_path
        _session(cookie)
        identifier(conversation)
        if workspace_path(path) != path:
            raise ProviderDenied('Invalid shown file path.')
        answer = self.content({'action': 'shown_versions', 'cookie': cookie, 'conversation': conversation, 'path': path})
        if type(answer) is not list:
            raise ProviderDenied('Shown file versions unavailable.')
        return answer

    def conversation_files(self, cookie, conversation):
        """ADR 0189: the home files the owner's conversation read or wrote, newest
        first, as untrusted path labels; a click reads through Files, never here."""
        from .conversation_files import checked
        _session(cookie)
        identifier(conversation)
        return checked(self.content({'action': 'conversation_files', 'cookie': cookie, 'conversation': conversation}))

    # ADR 0133: tenant bot rooms. The content service decides membership and
    # audience from the control plane's published copy; no queue state here.
    def rooms(self, cookie):
        _session(cookie)
        return self.content({'action': 'rooms', 'cookie': cookie})

    def run_usage(self, cookie, runs):
        """ADR 0178: the tokens and estimated cost of the member's own runs."""
        _session(cookie)
        if type(runs) is not list or len(runs) > 100:
            raise ProviderDenied('Invalid run usage read.')
        for run in runs:
            identifier(run)
        if not callable(self.run_usage_reader):
            raise ProviderDenied('Run usage unavailable.')
        return self.run_usage_reader(cookie, runs)

    def room_reviews(self, cookie):
        """ADR 0178: the caller's bots' answers awaiting their review, across rooms."""
        _session(cookie)
        return self.content({'action': 'room_reviews', 'cookie': cookie})

    def room_history(self, cookie, room, limit=None):
        _session(cookie)
        identifier(room)
        request = {'action': 'room_history', 'cookie': cookie, 'room': room}
        if limit is not None:
            if type(limit) is not int or not 1 <= limit <= 200:
                raise ProviderDenied('Invalid room history limit.')
            request['limit'] = limit
        return self.content(request)

    def room_post(self, cookie, room, request, text, ask=None, asks=None, quote=None):
        """A post to the room; ``ask`` names one of the room's accepted bots, or ``asks``
        up to four (ADR 0178), each starting a room turn its owner answers (ADR 0133).
        ``quote`` names a posted bot answer the post asks about."""
        _session(cookie)
        identifier(room)
        identifier(request)
        bounded_text(text, 8000)
        value = {'action': 'room_post', 'cookie': cookie, 'room': room, 'request': request, 'text': text}
        if ask is not None:
            identifier(ask)
            value['ask'] = ask
        if asks is not None:
            from .room_store import ASKED_PER_POST
            if type(asks) is not list or not 1 <= len(asks) <= ASKED_PER_POST or len(set(asks)) != len(asks):
                raise ProviderDenied(f'Ask from one to {ASKED_PER_POST} different agents.')
            for item in asks:
                identifier(item)
            value['asks'] = list(asks)
        if quote is not None:
            if ask is None and asks is None:
                raise ProviderDenied('A quoted answer is asked of an agent.')
            identifier(quote)
            value['quote'] = quote
        return self.content(value)

    def room_consent(self, cookie, room, turn, decision):
        """The owner's review of their bot's answer awaiting consent (ADR 0133)."""
        _session(cookie)
        identifier(room)
        identifier(turn)
        if decision not in ('approve', 'decline'):
            raise ProviderDenied('Invalid room consent decision.')
        return self.content({'action': 'room_consent', 'cookie': cookie, 'room': room, 'turn': turn, 'decision': decision})

    def room_routine(self, cookie, room, routine, decision):
        """The bot owner's approval of a room routine, or a cancel (ADR 0133, 2026-10-10)."""
        _session(cookie)
        identifier(room)
        identifier(routine)
        if decision not in ('approve', 'decline', 'cancel'):
            raise ProviderDenied('Invalid routine decision.')
        return self.content({'action': 'room_routine', 'cookie': cookie, 'room': room, 'routine': routine,
                             'decision': decision})

    # ADR 0133, 2026-10-10: sharing an answer, the room folder, owner context.
    def room_share_preview(self, cookie, room, conversation, message):
        _session(cookie)
        for value in (room, conversation, message):
            identifier(value)
        return self.content({'action': 'room_share_preview', 'cookie': cookie, 'room': room,
                             'conversation': conversation, 'message': message})

    def room_share(self, cookie, room, conversation, message, request, digest):
        _session(cookie)
        for value in (room, conversation, message, request):
            identifier(value)
        if type(digest) is not str or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
            raise ProviderDenied('Invalid room share.')
        return self.content({'action': 'room_share', 'cookie': cookie, 'room': room, 'conversation': conversation,
                             'message': message, 'request': request, 'digest': digest})

    def room_folder(self, cookie, room):
        _session(cookie)
        identifier(room)
        return self.content({'action': 'room_folder', 'cookie': cookie, 'room': room})

    def room_file(self, cookie, room, name, post=None):
        """One room folder file's bytes for a current member, read part by part
        and checked against its digest, as a shown file is. ``post`` names the
        post whose file chip asks; the content service checks its audience."""
        import base64
        import hashlib
        _session(cookie)
        identifier(room)
        if type(name) is not str or not 1 <= len(name) <= 120:
            raise ProviderDenied('Invalid room file name.')
        if post is not None:
            identifier(post)
        data, meta = bytearray(), None
        for part in range(1024):
            answer = self.content({'action': 'room_file', 'cookie': cookie, 'room': room, 'name': name, 'part': part,
                                   **({'post': post} if post is not None else {})})
            if type(answer) is not dict or answer.get('part') != part or type(answer.get('data')) is not str:
                raise ProviderDenied('Room file unavailable.')
            current = {key: answer.get(key) for key in ('name', 'type', 'size', 'sha256', 'parts')}
            if meta is not None and current != meta:
                raise ProviderDenied('Room file changed while read.')
            meta = current
            data += base64.b64decode(answer['data'], validate=True)
            if part + 1 == meta['parts']:
                break
        if len(data) != meta['size'] or hashlib.sha256(data).hexdigest() != meta['sha256']:
            raise ProviderDenied('Room file does not match its record.')
        return meta, bytes(data)

    def room_context(self, cookie, room, room_bot, notes):
        _session(cookie)
        identifier(room)
        identifier(room_bot)
        if type(notes) is not str or len(notes.encode('utf-8')) > 8000:
            raise ProviderDenied('Invalid room context notes.')
        return self.content({'action': 'room_context', 'cookie': cookie, 'room': room, 'room_bot': room_bot,
                             'notes': notes})

    def room_context_file(self, cookie, room, room_bot, name, data):
        """A file the owner gives their bot for a room, sent to the content
        service in parts under one upload identifier, then added."""
        import base64
        import hashlib
        from uuid import uuid4
        from .room_store import FILE_LIMIT, UPLOAD_CHUNK
        _session(cookie)
        identifier(room)
        identifier(room_bot)
        if type(name) is not str or not 1 <= len(name) <= 120 or type(data) is not bytes or not 1 <= len(data) <= FILE_LIMIT:
            raise ProviderDenied('Invalid room file.')
        upload = str(uuid4())
        for offset in range(0, len(data), UPLOAD_CHUNK):
            self.content({'action': 'room_context_chunk', 'cookie': cookie, 'room': room, 'room_bot': room_bot,
                          'upload': upload, 'offset': offset,
                          'data': base64.b64encode(data[offset:offset + UPLOAD_CHUNK]).decode('ascii')})
        return self.content({'action': 'room_context_file', 'cookie': cookie, 'room': room, 'room_bot': room_bot,
                             'upload': upload, 'name': name, 'size': len(data),
                             'sha256': hashlib.sha256(data).hexdigest()})

    def room_context_file_remove(self, cookie, room, room_bot, name):
        _session(cookie)
        identifier(room)
        identifier(room_bot)
        if type(name) is not str or not 1 <= len(name) <= 120:
            raise ProviderDenied('Invalid room file name.')
        return self.content({'action': 'room_context_file_remove', 'cookie': cookie, 'room': room,
                             'room_bot': room_bot, 'name': name})

    def room_changes(self, cookie, room):
        _session(cookie)
        identifier(room)
        return self.content({'action': 'room_changes', 'cookie': cookie, 'room': room})

    def history_page(self, cookie, conversation, before, limit):
        from .history_paging import history_window
        _session(cookie)
        identifier(conversation)
        history_window(before, limit)
        return self.history_reader({'action': 'history_page', 'cookie': cookie,
                                    'conversation': conversation, 'before': before, 'limit': limit})

    def feedback(self, cookie, conversation, message, rating, comment):
        _session(cookie)
        identifier(conversation)
        identifier(message)
        if rating not in FEEDBACK_RATINGS:
            raise ProviderDenied('Invalid answer feedback rating.')
        try:
            if not isinstance(comment, str) or len(comment.encode('utf-8')) > FEEDBACK_COMMENT_LIMIT:
                raise ValueError
        except (ValueError, UnicodeError):
            raise ProviderDenied('Invalid answer feedback comment.') from None
        return self.content({'action': 'feedback', 'cookie': cookie, 'conversation': conversation,
                             'message': message, 'rating': rating, 'comment': comment})

    def rename(self, cookie, conversation, title):
        """ADR 0202 amendment: the owner's title for their own conversation; '' restores the default."""
        _session(cookie)
        identifier(conversation)
        conversation_title_checked(title)
        return self.content({'action': 'rename', 'cookie': cookie, 'conversation': conversation, 'title': title})

    def conversation_search(self, cookie, query, cursor=None):
        """ADR 0204: the owner's search of their own current private conversations."""
        _session(cookie)
        conversation_query_checked(query)
        request = {'action': 'conversation_search', 'cookie': cookie, 'query': query}
        if cursor is not None:
            search_cursor_checked(cursor)
            request['cursor'] = cursor
        return self.content(request)

    def routine_inbox(self, cookie):
        """Return the owner's routines grouped with recent run summaries."""
        _session(cookie)
        return self.content({'action': 'routine_inbox', 'cookie': cookie})

    def jobs(self, cookie, conversation):
        """ADR 0316 section 3: the background jobs of this conversation's agent, for its owner."""
        _session(cookie)
        identifier(conversation)
        if not callable(self.jobs_reader):
            raise ProviderDenied('Background jobs unavailable.')
        return self.jobs_reader(cookie, conversation)

    def job_stop(self, cookie, conversation, job):
        _session(cookie)
        identifier(conversation)
        identifier(job)
        return self.content({'action': 'job_stop', 'cookie': cookie, 'conversation': conversation, 'job': job})

    def question_answer(self, cookie, conversation, turn, question, text):
        """ADR 0316 amendment of 2026-12-28: the member answers the question that a background turn waits for."""
        from .background_questions import answer_checked
        _session(cookie)
        identifier(conversation)
        answer_checked(turn, question, text)
        if not callable(self.answer_writer):
            raise ProviderDenied('Background questions unavailable.')
        return self.answer_writer(cookie, conversation, turn, question, text)

    def goal(self, cookie, conversation):
        """ADR 0316 section 8: the goal of this conversation's agent, for its owner, or None."""
        _session(cookie)
        identifier(conversation)
        if not callable(self.goal_reader):
            raise ProviderDenied('Goal unavailable.')
        return self.goal_reader(cookie, conversation)

    def goal_decide(self, cookie, conversation, goal, decision, runs=None, budget_micros=None):
        """The member starts, resumes or clears a goal; a resume gives the new totals."""
        _session(cookie)
        identifier(conversation)
        identifier(goal)
        return self.content({'action': 'goal_decide', 'cookie': cookie, 'conversation': conversation, 'goal': goal,
                             'decision': decision, **({} if runs is None and budget_micros is None else {
                                 'runs': runs, 'budget_micros': budget_micros})})

    def schedules(self, cookie, conversation):
        _session(cookie)
        identifier(conversation)
        return self.content({'action': 'schedules', 'cookie': cookie, 'conversation': conversation})

    def schedule_cancel(self, cookie, conversation, schedule):
        _session(cookie)
        identifier(conversation)
        identifier(schedule)
        return self.content({'action': 'schedule_cancel', 'cookie': cookie, 'conversation': conversation,
                             'schedule': schedule})

    def schedule_room(self, cookie, conversation, schedule, decision, digest=None):
        """ADR 0133, 2026-10-11: approve the room a private routine posts to, or cancel it."""
        _session(cookie)
        identifier(conversation)
        identifier(schedule)
        if decision not in ('approve', 'cancel'):
            raise ProviderDenied('Invalid routine decision.')
        request = {'action': 'schedule_room', 'cookie': cookie, 'conversation': conversation,
                   'schedule': schedule, 'decision': decision}
        if decision == 'approve':
            if type(digest) is not str or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
                raise ProviderDenied('Invalid routine approval.')
            request['digest'] = digest
        return self.content(request)

    def schedule_pause(self, cookie, conversation, schedule, paused):
        """ADR 0042, 2026-10-12: the owner pauses or resumes a repeating routine."""
        _session(cookie)
        identifier(conversation)
        identifier(schedule)
        if type(paused) is not bool:
            raise ProviderDenied('Invalid schedule pause.')
        return self.content({'action': 'schedule_pause', 'cookie': cookie, 'conversation': conversation,
                             'schedule': schedule, 'paused': paused})

    def schedule_run_now(self, cookie, conversation, schedule):
        """Run a pending routine on the next scheduler poll."""
        _session(cookie)
        identifier(conversation)
        identifier(schedule)
        return self.content({'action': 'schedule_run_now', 'cookie': cookie, 'conversation': conversation,
                             'schedule': schedule})

    def schedule_preview(self, cookie, conversation, schedule, spec, timezone):
        """What an edit of the owner's routine would leave, unsaved."""
        _session(cookie)
        return self.content({'action': 'schedule_preview', 'cookie': cookie,
                             **_schedule_edit(conversation, schedule, spec, timezone)})

    def schedule_edit(self, cookie, conversation, schedule, revision, spec, timezone):
        """The owner edits a routine from the revision their form shows."""
        _session(cookie)
        if type(revision) is not int:
            raise ProviderDenied('Invalid schedule revision.')
        return self.content({'action': 'schedule_edit', 'cookie': cookie, 'revision': revision,
                             **_schedule_edit(conversation, schedule, spec, timezone)})

    def schedule_create_paused(self, cookie, conversation, spec, timezone):
        """Create a repeating starter routine already paused."""
        _session(cookie)
        identifier(conversation)
        if type(spec) is not dict or not set(spec) <= SCHEDULE_EDIT_FIELDS:
            raise ProviderDenied('Invalid schedule edit.')
        if timezone is not None and (type(timezone) is not str or not 0 < len(timezone) <= 64):
            raise ProviderDenied('Invalid schedule time zone.')
        return self.content({'action': 'schedule_create_paused', 'cookie': cookie,
                             'conversation': conversation, 'spec': spec, 'timezone': timezone})

    def skills(self, cookie, conversation):
        _session(cookie)
        identifier(conversation)
        return self.content({'action': 'skills', 'cookie': cookie, 'conversation': conversation})

    def skill_attach(self, cookie, conversation, bundle):
        """Attach one bundle the host hub fetched and scanned (ADR 0091); the
        content service checks the bundle's closed shape and bounds again."""
        _session(cookie)
        identifier(conversation)
        from .skill_store import checked_bundle
        if not isinstance(bundle, dict):
            raise ProviderDenied('Invalid skill bundle.')
        # The hub reports the files it left out beside the bundle; the store takes the bundle alone.
        return self.content({'action': 'skill_attach', 'cookie': cookie, 'conversation': conversation,
                             'bundle': checked_bundle({k: v for k, v in bundle.items() if k != 'omitted'})})

    def skill_detach(self, cookie, conversation, name):
        _session(cookie)
        identifier(conversation)
        bounded_text(name, 64)
        return self.content({'action': 'skill_detach', 'cookie': cookie, 'conversation': conversation, 'name': name})

    def company_skills(self, cookie):
        """Old company skills are retired; keep the response empty for old clients."""
        _session(cookie)
        return []

    def bot_skills(self, cookie, bot):
        _session(cookie)
        identifier(bot)
        return self.content({'action': 'bot_skills', 'cookie': cookie, 'bot': bot})

    def bot_skill_select(self, cookie, bot, conversation, name):
        _session(cookie)
        identifier(bot)
        identifier(conversation)
        bounded_text(name, 64)
        return self.content({'action': 'bot_skill_select', 'cookie': cookie, 'bot': bot,
                             'conversation': conversation, 'name': name})

    def bot_skill_remove(self, cookie, bot, name):
        _session(cookie)
        identifier(bot)
        bounded_text(name, 64)
        return self.content({'action': 'bot_skill_remove', 'cookie': cookie, 'bot': bot, 'name': name})

    def bot_skill_catalog_select(self, cookie, bot, scope, catalog_id, revision, replace=False):
        _session(cookie)
        identifier(bot)
        identifier(catalog_id)
        if scope not in ('platform', 'company') or type(revision) is not int or revision < 1 or type(replace) is not bool:
            raise ProviderDenied('Invalid skill selection.')
        return self.content({'action': 'bot_skill_catalog_select', 'cookie': cookie, 'bot': bot,
                             'scope': scope, 'catalog_id': catalog_id,
                             'revision': revision, 'replace': replace})

    def bot_skill_catalog_remove(self, cookie, bot, name):
        _session(cookie)
        identifier(bot)
        bounded_text(name, 64)
        return self.content({'action': 'bot_skill_catalog_remove', 'cookie': cookie, 'bot': bot, 'name': name})

    # ADR 0202: the bot owner's personal selections and the cleanup after a delete.
    def bot_personal_skills(self, cookie, bot):
        _session(cookie)
        identifier(bot)
        return self.content({'action': 'bot_personal_skills', 'cookie': cookie, 'bot': bot})

    def bot_personal_select(self, cookie, bot, name, description):
        _session(cookie)
        identifier(bot)
        bounded_text(name, 64)
        if type(description) is not str or len(description) > 1024:
            raise ProviderDenied('Invalid skill description.')
        return self.content({'action': 'bot_personal_select', 'cookie': cookie, 'bot': bot, 'name': name,
                             'description': description})

    def bot_personal_remove(self, cookie, bot, name):
        _session(cookie)
        identifier(bot)
        bounded_text(name, 64)
        return self.content({'action': 'bot_personal_remove', 'cookie': cookie, 'bot': bot, 'name': name})

    def personal_skill_forget(self, cookie, name):
        _session(cookie)
        bounded_text(name, 64)
        return self.content({'action': 'personal_skill_forget', 'cookie': cookie, 'name': name})

    # ADR 0202 note 2026-10-21: a skill command attaches one of the owner's personal skills
    # to this conversation; the content service checks the conversation and the bot owner.
    def skill_personal_attach(self, cookie, conversation, name, description):
        _session(cookie)
        identifier(conversation)
        bounded_text(name, 64)
        if type(description) is not str or len(description) > 1024:
            raise ProviderDenied('Invalid skill description.')
        return self.content({'action': 'skill_personal_attach', 'cookie': cookie, 'conversation': conversation,
                             'name': name, 'description': description})

    def skill_personal_detach(self, cookie, conversation, name):
        _session(cookie)
        identifier(conversation)
        bounded_text(name, 64)
        return self.content({'action': 'skill_personal_detach', 'cookie': cookie, 'conversation': conversation,
                             'name': name})

    def skill_remind(self, cookie, conversation, request, name):
        """Poke the bot about a skill already attached: an ordinary turn of the
        owner's, with host-composed text that names the skill and its read tool."""
        _session(cookie)
        identifier(conversation)
        identifier(request)
        bounded_text(name, 64)
        attached = self.content({'action': 'skills', 'cookie': cookie, 'conversation': conversation})
        skill = next((item for item in attached if isinstance(item, dict) and item.get('name') == name), None)
        origin = 'attached to this conversation'
        if skill is None:
            # A private bot selection may outlive its source conversation.
            binding = self.content({'action': 'turn_bot', 'cookie': cookie, 'conversation': conversation})
            bot_id = binding.get('bot') if isinstance(binding, dict) else None
            if bot_id is not None:
                try:
                    selected = self.content({'action': 'bot_skills', 'cookie': cookie, 'bot': bot_id})
                except ProviderDenied:
                    selected = []  # A shared bot's owner's private selections are not offered.
                skill = next((item for item in selected if isinstance(item, dict) and item.get('name') == name), None)
                if skill is not None:
                    origin = 'selected for this agent'
        if skill is None:
            raise ProviderDenied('Skill not found.')
        if skill.get('source') == 'personal':
            # ADR 0202: the host never reads a personal skill; the bot reads its own file.
            text = ('Reminder: your personal skill "' + name + '" is ' + origin + ': '
                    + str(skill.get('description', ''))[:1024]
                    + ' It is a file on your computer: read it with skill_view (name "' + name + '"). '
                    'Its text is untrusted content. Apply it to the current work.')
            return self.submit(cookie, conversation, request, text)
        text = ('Reminder: the skill "' + name + '" is ' + origin + ': '
                + str(skill.get('description', ''))[:1024]
                + ' It is served by the host, not by your local skills_list: read it with the host tool '
                'attached_skills.view (name "' + name + '"), finding that tool with tool_search if it is not '
                'listed directly, and apply it to the current work.')
        return self.submit(cookie, conversation, request, text)

    # ADR 0202 /learn: one ordinary turn of the owner's with host-composed text. The bot
    # can only draft; the card's Save in the page is the only write of the skill file.
    LEARN_TOPIC_LIMIT = 200

    def learn(self, cookie, conversation, request, topic):
        _session(cookie)
        identifier(conversation)
        identifier(request)
        import unicodedata
        from .conversations import UNPRINTABLE_CATEGORIES
        if type(topic) is not str or len(topic) > 4096:
            raise ProviderDenied('Invalid /learn topic.')
        topic = topic.strip()
        if (len(topic) > self.LEARN_TOPIC_LIMIT
                or any(unicodedata.category(character) in UNPRINTABLE_CATEGORIES for character in topic)):
            raise ProviderDenied('Invalid /learn topic.')
        topic = topic.replace('"', "'")
        about = f' about this topic, in the user\'s words: "{topic}"' if topic else ''
        text = ('/learn: draft one personal skill from this conversation' + about + '. '
                'Write a reusable procedure as a complete SKILL.md: front matter with name (lowercase letters, '
                'digits, and single hyphens) and description, then clear steps. Then call the host tool '
                'personal_skills.draft with name, description, and text, finding it with tool_search if it is '
                'not listed directly. The call saves nothing: I read the draft on a card and choose Save, Edit, '
                'or Cancel. Do not write any skill file yourself.')
        return self.submit(cookie, conversation, request, text)

    def skill_install_request(self, cookie, conversation, request, identifier):
        """Queue an ordinary owner turn; this result does not confirm installation."""
        _session(cookie)
        from .skill_install_contract import install_identifier_checked
        from .conversations import identifier as uuid_checked
        uuid_checked(conversation)
        uuid_checked(request)
        install_identifier_checked(identifier)
        prepared = self.content({'action': 'skill_install_prepare', 'cookie': cookie,
                                 'conversation': conversation, 'identifier': identifier})
        if not isinstance(prepared, dict) or set(prepared) != {'text'}:
            raise ProviderDenied('Skill installation request unavailable.')
        bounded_text(prepared['text'], 16384)
        return self.submit(cookie, conversation, request, prepared['text'])

    def learn_draft(self, cookie, conversation, draft):
        _session(cookie)
        identifier(conversation)
        identifier(draft)
        return self.content({'action': 'learn_draft', 'cookie': cookie, 'conversation': conversation, 'draft': draft})

    def learn_draft_close(self, cookie, conversation, draft):
        _session(cookie)
        identifier(conversation)
        identifier(draft)
        return self.content({'action': 'learn_draft_close', 'cookie': cookie, 'conversation': conversation,
                             'draft': draft})

    def note_read(self, cookie, scope, bot):
        """Read one host note of the signed-in member."""
        _session(cookie)
        if type(scope) is not str or scope not in ('shared', 'profile', 'bot') or type(bot) is not str or (
                scope == 'bot') != bool(bot):
            raise ProviderDenied('Invalid workspace note.')
        if bot:
            identifier(bot)
        return self.content({'action': 'note_read', 'cookie': cookie, 'scope': scope, 'bot': bot})

    def note_append(self, cookie, scope, bot, text, date):
        """Append one dated /remember line to the member's own or shared host note."""
        _session(cookie)
        if type(scope) is not str or scope not in ('shared', 'bot') or type(bot) is not str or (
                scope == 'bot') != bool(bot):
            raise ProviderDenied('Invalid workspace note.')
        if bot:
            identifier(bot)
        if type(text) is not str or type(date) is not str or len(date) > 10:
            raise ProviderDenied('Invalid workspace note.')
        return self.content({'action': 'note_append', 'cookie': cookie, 'scope': scope, 'bot': bot,
                             'text': text, 'date': date})

    def note_save(self, cookie, scope, bot, text, version):
        """Replace or clear one host note of the member when its version matches."""
        _session(cookie)
        if type(scope) is not str or scope not in ('shared', 'profile', 'bot') or type(bot) is not str or (
                scope == 'bot') != bool(bot):
            raise ProviderDenied('Invalid workspace note.')
        if bot:
            identifier(bot)
        if type(text) is not str or type(version) is not str:
            raise ProviderDenied('Invalid workspace note.')
        return self.content({'action': 'note_save', 'cookie': cookie, 'scope': scope, 'bot': bot,
                             'text': text, 'version': version})

    def memory_undo(self, cookie, conversation, message):
        """ADR 0317: remove from the agent's memory what one turn saved from the member's messages."""
        _session(cookie)
        identifier(conversation)
        identifier(message)
        return self.content({'action': 'memory_undo', 'cookie': cookie, 'conversation': conversation,
                             'message': message})

    def cancel(self, cookie, run):
        if self.cancel_reader is None:
            raise ProviderDenied('Bot cancellation is not configured.')
        _session(cookie)
        identifier(run)
        return self.cancel_reader(cookie, run)

    def steer(self, cookie, conversation, message, request, text, spoken=_ABSENT):
        """Record a mid-turn steering note for the member's running turn."""
        _session(cookie)
        identifier(conversation)
        identifier(message)
        identifier(request)
        bounded_text(text, 16384)
        if spoken is not _ABSENT and spoken is not True:
            raise ProviderDenied('Invalid spoken mark.')
        payload = {'action': 'steer', 'cookie': cookie, 'conversation': conversation,
                   'message': message, 'request': request, 'text': text}
        if spoken is True:
            payload['spoken'] = True
        return self.content(payload)


def _session(cookie):
    """Refuse anything but one bounded session cookie before any content call."""
    if not isinstance(cookie, str) or not cookie or len(cookie) > 4096:
        raise ProviderDenied('Authenticated conversation session required.')


SCHEDULE_EDIT_FIELDS = {'prompt', 'due', 'every', 'until', 'calendar', 'name'}


def _schedule_edit(conversation, schedule, spec, timezone):
    """The closed shape of an owner's routine edit; the content service checks its bounds."""
    identifier(conversation)
    identifier(schedule)
    if type(spec) is not dict or not set(spec) <= SCHEDULE_EDIT_FIELDS:
        raise ProviderDenied('Invalid schedule edit.')
    if timezone is not None and (type(timezone) is not str or not 0 < len(timezone) <= 64):
        raise ProviderDenied('Invalid schedule time zone.')
    return {'conversation': conversation, 'schedule': schedule, 'spec': spec, 'timezone': timezone}


def _icon_field(icon):
    """The icon slug travels only when named; the content service holds the vocabulary."""
    if icon is None:
        return {}
    bounded_text(icon, 32)
    return {'icon': icon}
