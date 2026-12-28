"""The agent's work log: one entry for each finished turn (dezk-ai/dezk#363).

The model session tallies the turn's host-observed tool calls as it appends their records, and the finish carries
the tally. The content service writes the entry when the turn finishes, as a content record of the turn, encrypted
under the owner's key; it does not read the turn's transcript again.
The entry names the time, the origin, the outcome, the tools that the turn called with their counts, the files that
its write calls named, and the first line of its answer, or ``[SILENT]`` for a run with nothing to report.
``conversation.search`` searches these entries for the agent's own conversations, so a silent routine run can be found.
An entry is the host's record of the turn, but the file paths and the answer line are the model's own text:
the entry is untrusted text in a prompt, it never gives an approval, and it never names a tenant.
The entry expires with its turn, because the expiry of a turn deletes every content row of its message.
These checks are application guards in trusted host code, not a security boundary.
"""
import math
import time

from .conversation_validators import READ_ONLY_ORIGINS

TOOLS_LISTED = 12
FILES_LISTED = 8
NAME_BYTES = 128
PATH_BYTES = 256
ANSWER_CHARS = 200
SILENT = '[SILENT]'
# The tools whose `path` argument names a file that the call writes.
FILE_WRITE_TOOLS = ('write_file', 'patch')
OUTCOMES = ('completed', 'unverified', 'failed', 'canceled', 'round_limit')
# The closed origins of a stored user record (conversation_store/turns_and_transcripts.py); None is a member turn.
# The agent-message origins come from the stored record's own list, so a new one there cannot refuse a finish here.
ORIGINS = {None: 'member', 'schedule': 'routine', 'room': 'room', 'job': 'background job',
           'job-report': 'background job report', 'event': 'event trigger',
           **{origin: origin.replace('-', ' ') for origin in READ_ONLY_ORIGINS}}
TALLY_FIELDS = {'tools', 'more_tools', 'files', 'more_files'}
FIELDS = TALLY_FIELDS | {'at', 'origin', 'outcome', 'answer'}


def _text(value, limit):
    return isinstance(value, str) and bool(value.strip()) and len(value.encode('utf-8')) <= limit \
        and '\n' not in value and '\r' not in value


class WorkTally:
    """The tool calls of one turn, as the model session appends their host-observed records.
    A record that the session appends again (the same round and sequence) counts once."""

    def __init__(self):
        self.seen, self.counts, self.files = set(), {}, []

    def add(self, round_number, sequence, origin, record):
        # As recorded_calls: the host observed the call, and a preload call is the host's own read.
        if (origin != 'host-observed' or not isinstance(record, dict) or record.get('type') != 'tool_call'
                or not _text(record.get('name'), NAME_BYTES) or record.get('preload') is True
                or (round_number, sequence) in self.seen):
            return
        self.seen.add((round_number, sequence))
        self.counts[record['name']] = self.counts.get(record['name'], 0) + 1
        arguments = record.get('arguments')
        path = arguments.get('path') if record['name'] in FILE_WRITE_TOOLS and isinstance(arguments, dict) else None
        if _text(path, PATH_BYTES) and path.strip() not in self.files:
            self.files.append(path.strip())

    def value(self):
        ranked = sorted(self.counts.items(), key=lambda pair: (-pair[1], pair[0]))
        return {'tools': [[name, count] for name, count in ranked[:TOOLS_LISTED]],
                'more_tools': max(0, len(ranked) - TOOLS_LISTED),
                'files': self.files[:FILES_LISTED], 'more_files': max(0, len(self.files) - FILES_LISTED)}


def tally_checked(value):
    """Return a valid tally from a finish request; raise ValueError for anything else."""
    if not isinstance(value, dict) or set(value) != TALLY_FIELDS:
        raise ValueError('Invalid work entry.')
    work_checked({**value, 'at': 0, 'origin': None, 'outcome': 'completed', 'answer': None})
    return value


def work_entry(tally, *, origin, outcome, answer, at=None):
    """The work entry of a turn from its tally (or None, for no recorded call). ``answer`` is the turn's published
    answer when the turn completed, and None otherwise."""
    from .connector_completion import silent_run
    line = None
    if answer is not None and answer.strip():
        line = SILENT if silent_run(answer) else ' '.join(answer.strip().splitlines()[0].split())[:ANSWER_CHARS]
    base = WorkTally().value() if tally is None else tally_checked(tally)
    return work_checked({**base, 'at': round(time.time() if at is None else at, 3),
                         'origin': origin, 'outcome': outcome, 'answer': line})


def work_checked(value):
    """Return a valid work entry; raise ValueError for anything else."""
    if (not isinstance(value, dict) or set(value) != FIELDS or type(value['at']) not in (int, float)
            or not math.isfinite(value['at'])
            or not (value['origin'] is None or type(value['origin']) is str) or value['origin'] not in ORIGINS or value['outcome'] not in OUTCOMES
            or type(value['tools']) is not list or len(value['tools']) > TOOLS_LISTED
            or type(value['files']) is not list or len(value['files']) > FILES_LISTED
            or any(type(value[key]) is not int or value[key] < 0 for key in ('more_tools', 'more_files'))
            or value['answer'] is not None and (not _text(value['answer'], 4 * ANSWER_CHARS)
                                                or len(value['answer']) > ANSWER_CHARS)):
        raise ValueError('Invalid work entry.')
    for pair in value['tools']:
        if type(pair) is not list or len(pair) != 2 or not _text(pair[0], NAME_BYTES) or type(pair[1]) is not int \
                or pair[1] < 1:
            raise ValueError('Invalid work entry.')
    if len({pair[0] for pair in value['tools']}) != len(value['tools']):
        raise ValueError('Invalid work entry.')
    # A tally counts more tools or files only past a full list.
    if ((value['more_tools'] and len(value['tools']) < TOOLS_LISTED)
            or (value['more_files'] and len(value['files']) < FILES_LISTED)):
        raise ValueError('Invalid work entry.')
    if any(not _text(path, PATH_BYTES) for path in value['files']) or len(set(value['files'])) != len(value['files']):
        raise ValueError('Invalid work entry.')
    return value


def work_text(value):
    """The searchable line of a work entry."""
    when = time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(value['at']))
    tools = ', '.join(f'{name} x{count}' for name, count in value['tools']) or 'no tool calls'
    if value['more_tools']:
        tools += f', and {value["more_tools"]} more'
    text = f'Work log, {when}: {ORIGINS[value["origin"]]} turn, {value["outcome"].replace("_", " ")}. Tools: {tools}.'
    if value['files']:
        text += ' Files written: ' + ', '.join(value['files']) + (
            f', and {value["more_files"]} more' if value['more_files'] else '') + '.'
    if value['answer'] is not None:
        text += ' Answer: ' + value['answer']
    return text
