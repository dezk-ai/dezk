"""ADR 0178 company activity: the live run table and the bot states it shows.

The content service keeps one table per company in memory. Every broker
action of a running turn is a signal; a finished turn ends its run. The
table holds metadata only: who owns the run, its conversation, when it
started, when it last signalled, and the name of its latest tool. It never
holds message text, tool arguments, results, files, or a screen. An
application guard reads it for a login whose session carries the
activity view standing; it is not a security boundary.
"""
import re
import threading
import time

WINDOW_SECONDS = 3600
# A company's live runs are scanned for old ones at most once in this time, not on each signal.
PURGE_SECONDS = 1
# ADR 0178: the history ranges a viewer may ask for, up to the company's reach.
RANGES = (3600, 86400, 7 * 86400, 30 * 86400)
REACH_DAYS = (1, 7, 30)
DEFAULT_REACH_DAYS = 7
# After a restart, the content service shows the last hour only until every company's
# reach could have been sent again (the publisher resends at least once a minute).
REACH_WARMUP_SECONDS = 90
STEP_SECONDS = 60
# A run with no signal for this long is shown as lost. A model call or a
# tool may take minutes without a step, so the bound is generous.
LOST_SECONDS = 300
# A pending routine due within the window shows its bot as scheduled.
SCHEDULED_SECONDS = WINDOW_SECONDS
# One read per company is shared by every viewer polling within this time.
CACHE_SECONDS = 0.5
# ADR 0195: a Stop names the run by the start time the viewer saw, to this precision.
STOP_SINCE_TOLERANCE = 0.001
OUTCOMES = frozenset({'completed', 'unverified', 'failed', 'canceled', 'round_limit'})
RULES = {
    'running': 'A run has signalled within the last 5 minutes.',
    'lost': 'A run has not signalled for 5 minutes or more and has not finished.',
    'failed': 'The latest run in the last 60 minutes failed, and no run started after it.',
    'scheduled': 'A routine is due within the next 60 minutes.',
    'idle': 'None of the above.',
}
_TOOL = re.compile(r'[A-Za-z][A-Za-z0-9_.:-]{0,63}')


def tool_name(record):
    """The tool's name from an agent record, or None. Never its arguments."""
    if not isinstance(record, dict) or record.get('type') != 'tool_call':
        return None
    name = record.get('name')
    return name if isinstance(name, str) and _TOOL.fullmatch(name) else None


class LiveRuns:
    """The runs of each company that started in this process and have not aged out."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.lock = threading.Lock()
        self.runs = {}
        self.purged = {}

    def signal(self, tenant, subject, conversation, run, *, tool=None, finished=False):
        now = self.clock()
        # Each effect of a turn signals, and all companies shared this lock: with 64 turns at a
        # time a turn of 40 tool records waited 71 ms here for 0.5 ms of work. A signal for a run that
        # the table holds only sets values in the run's own entry, which needs no lock. A new run, a
        # finish and the purge still take it. If the purge removes the entry at the same moment (a run
        # with no signal for the whole window), the next signal makes a new entry, as before the change
        # for a run that the purge had removed.
        if not finished:
            entry = self.runs.get(tenant, {}).get(run)
            last = self.purged.get(tenant)
            if entry is not None and last is not None and 0 <= now - last < PURGE_SECONDS:
                if entry['subject'] == subject and entry['conversation'] == conversation:
                    entry['last_signal'] = now
                    if tool is not None:
                        entry['tool'] = tool
                return
        with self.lock:
            runs = self.runs.setdefault(tenant, {})
            entry = runs.get(run)
            if entry is None:
                entry = runs[run] = {'subject': subject, 'conversation': conversation, 'started': now,
                                     'last_signal': now, 'tool': None, 'finished': None}
            if entry['subject'] != subject or entry['conversation'] != conversation:
                return
            entry['last_signal'] = now
            if tool is not None:
                entry['tool'] = tool
            if finished:
                entry['finished'] = now
            # A finished run is shown from the store; an old one leaves the table. Each effect
            # signals, so the scan of a company's runs runs at most once a second, not on each signal.
            # A clock that went back purges at once, so the table stays as small as before.
            last = self.purged.get(tenant)
            if last is not None and 0 <= now - last < PURGE_SECONDS:
                return
            self.purged[tenant] = now
            for key in [key for key, item in runs.items()
                        if (item['finished'] is not None and now - item['finished'] > STEP_SECONDS)
                        or now - item['last_signal'] > WINDOW_SECONDS]:
                del runs[key]

    def snapshot(self, tenant):
        # The view leaves out a run older than the window; the purge only keeps the table small.
        now = self.clock()
        with self.lock:
            return [dict(item, run=run) for run, item in self.runs.get(tenant, {}).items()
                    if item['finished'] is None and now - item['last_signal'] <= WINDOW_SECONDS]


def bot_states(now, finished_rows, live, scheduled, window=WINDOW_SECONDS):
    """Per (owner, bot): its state and its runs over the window.

    ``finished_rows`` are (subject, bot, operation, outcome, recorded_at, message) from the
    store, oldest first; ``live`` the unfinished runs, each with its bot; and
    ``scheduled`` maps (subject, bot) to the next due time. ``window`` is how far
    back the runs reach; a bot's state is still judged on the last hour."""
    start = now - window
    bots = {}

    def entry(key):
        return bots.setdefault(key, {'owner': key[0], 'bot': key[1], 'runs': [], 'last_signal': None,
                                     'tool': None, 'next_run': None})
    for subject, bot, operation, outcome, at, *rest in finished_rows:
        message = rest[0] if rest else None
        if at < start:
            continue
        runs = entry((subject, bot))['runs']
        if operation == 'turn.started':
            runs.append({'start': at, 'end': None, 'outcome': None})
        elif operation == 'turn.finished':
            open_run = next((run for run in reversed(runs) if run['end'] is None), None)
            if open_run is None:
                open_run = {'start': start, 'end': None, 'outcome': None}
                runs.insert(0, open_run)
            open_run['end'] = at
            open_run['outcome'] = outcome if outcome in OUTCOMES else None
            # The edge looks up a failed run's closed failure code by its message, then drops it.
            if open_run['outcome'] == 'failed' and message:
                open_run['message'] = message
    for run in live:
        item = entry((run['subject'], run['bot']))
        item['last_signal'] = max(item['last_signal'] or 0, run['last_signal'])
        item['tool'] = run['tool']
    for key, due in scheduled.items():
        if now <= due <= now + SCHEDULED_SECONDS:
            entry(key)['next_run'] = due
    live_keys = {(run['subject'], run['bot']): run for run in live}
    for key, item in bots.items():
        run = live_keys.get(key)
        recent = [value for value in item['runs'] if (value['end'] if value['end'] is not None else value['start']) >= now - WINDOW_SECONDS]
        finished = [value for value in recent if value['end'] is not None]
        # A run the store shows open but this process does not hold started before a restart.
        orphan = next((value for value in reversed(recent) if value['end'] is None), None)
        if run is not None:
            item['state'] = 'running' if now - run['last_signal'] < LOST_SECONDS else 'lost'
            item['since'] = run['started']
        elif orphan is not None and orphan is recent[-1]:
            item['state'] = 'running' if now - orphan['start'] < LOST_SECONDS else 'lost'
            item['since'] = orphan['start']
        elif finished and finished[-1]['outcome'] == 'failed' and finished[-1] is recent[-1]:
            item['state'], item['since'] = 'failed', finished[-1]['end']
        elif item['next_run'] is not None:
            item['state'], item['since'] = 'scheduled', None
        else:
            ended = [value for value in item['runs'] if value['end'] is not None]
            item['state'], item['since'] = 'idle', ended[-1]['end'] if ended else None
    return [bots[key] for key in sorted(bots, key=lambda key: (key[0], key[1] or ''))]
