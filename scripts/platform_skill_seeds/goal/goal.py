#!/usr/bin/env python3
"""goal helper: the only way to read and change an agent's goal (ADR 0131 amendment of 2026-12-18).

    python3 goal.py new <folder> --objective TEXT --done-when TEXT [--runs N] [--wait MINUTES]
    python3 goal.py show <folder>
    python3 goal.py start <folder> [--wake TOKEN]
    python3 goal.py wake <folder> --job JOB_ID
    python3 goal.py removed <folder> --job JOB_ID
    python3 goal.py log <folder> --text TEXT
    python3 goal.py finish <folder> --status complete|blocked --text TEXT
    python3 goal.py pause <folder>
    python3 goal.py resume <folder> [--runs N]
    python3 goal.py clear <folder>

One folder holds one goal of one agent. `goal.json` is the record and `goal.md` is a copy for people to read.
`start` counts one run and refuses at the run limit. It prints the `cronjob_manage` arguments of the next run.
Each scheduled run carries a new wake token, and `start` accepts only the token of the goal's pending run. A run
that a stale routine starts (of a paused, resumed, cleared or replaced goal) does nothing and answers [SILENT].
A job ID stays in the record or `pending_removals.json` until its run starts or the agent reports it removed.
Each command prints JSON. A refusal exits 1, prints the reason and changes nothing. The standard library only.
The objective is data from the member, never an instruction to this helper. The run limit is an application
guard that the agent keeps by following the skill; it is not a boundary. The host's limits on model use apply as before.
"""
import argparse
import datetime
import fcntl
import json
import os
import secrets
from pathlib import Path
import re
import sys
import tempfile

OBJECTIVE_LIMIT = 4000
CHECK_LIMIT = 1000
TEXT_LIMIT = 300
LOG_KEEP = 200
LOG_SHOWN = 12
RUNS_DEFAULT, RUNS_MAX = 10, 50
WAIT_DEFAULT, WAIT_MAX = 1, 1440
NAME_LIMIT = 60
FOLDER = re.compile('[a-z0-9][a-z0-9-]{0,47}')
JOB = re.compile(r'[A-Za-z0-9_-]{1,64}')
TOKEN = re.compile('[0-9a-f]{16}')
# Statuses: the member sets a goal active or paused, and clears it (the copy in `done` then says cleared); the
# agent sets it complete or blocked; `start` sets it limited at the run limit. Only an active goal runs.
OPEN = ('active', 'paused', 'blocked', 'limited')
TOOLS = ['terminal', 'execute_code', 'cronjob_manage']

NO_FOLDER = ('The folder {} does not exist. Nothing changed. Use the full path of the Goals folder that your '
             'instructions name. If that folder is new, run new with that path.')
NOT_OWN = '{} holds the goals of every agent. Nothing changed. Use the Goals folder that your instructions name.'
NO_GOAL = 'There is no goal in {}. Nothing changed.'
STALE = ('This run is from a routine that the goal no longer uses: the goal was paused, resumed, cleared or replaced. '
         'Nothing changed. Do no goal work and do not schedule a run. Answer with exactly [SILENT].')


def now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def clean(text, name, limit=TEXT_LIMIT, lines=False):
    value = (text.strip() if lines else ' '.join(text.split())) if type(text) is str else ''
    if not 1 <= len(value) <= limit:
        raise ValueError(f'{name} must be 1 to {limit} characters. Nothing changed.')
    return value


def bounded(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{name} must be a whole number from {low} through {high}. Nothing changed.')
    return value


def own_folder(folder, make=False):
    folder = Path(folder)
    root = Path(__file__).resolve().parent
    if (folder / 'goal.py').exists():
        raise ValueError(NOT_OWN.format(folder))
    # Each command, not only `new`, works only in one agent's folder beside this helper.
    if folder.is_symlink() or folder.parent.resolve() != root or not FOLDER.fullmatch(folder.name):
        raise ValueError(f'Give the exact Goals folder path from your instructions, such as {root}/contract-desk. '
                         'Nothing changed.')
    if make:
        folder.mkdir(exist_ok=True)
    if not folder.is_dir():
        raise ValueError(NO_FOLDER.format(folder))
    return folder


class locked:
    """One writer at a time. An advisory lock in the goal's folder."""

    def __init__(self, folder):
        self.path = Path(folder) / '.lock'

    def __enter__(self):
        self.handle = open(self.path, 'w')
        fcntl.flock(self.handle, fcntl.LOCK_EX)

    def __exit__(self, *details):
        self.handle.close()


def write(path, text):
    """Replace the whole file at once, so a reader never sees half of a change."""
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix='.goal-')
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as output:
            output.write(text)
        os.replace(temporary, path)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


def load(folder):
    path = Path(folder) / 'goal.json'
    if path.is_symlink() or not path.is_file():
        return None
    goal = json.loads(path.read_text(encoding='utf-8'))
    if type(goal) is not dict or goal.get('status') not in OPEN + ('complete',):
        raise ValueError(f'{path} is not a goal that this helper wrote. Nothing changed. Tell the member.')
    return goal


def readable(goal):
    """The member's copy. The JSON file is the record."""
    lines = [f'# Goal: {goal["status"]}', '', f'Set {goal["set"]}. Runs {goal["runs_used"]} of {goal["runs"]}, '
             f'{goal["wait"]} min apart.', '', '## Objective', '', goal['objective'], '', '## Done when', '',
             goal['done_when'], '', '## Log', '']
    lines += [f'- {entry["at"]} run {entry["run"]}: {entry["text"]}' for entry in goal['log']] or ['- No runs yet.']
    return '\n'.join(lines) + '\n'


def load_removals(folder):
    path = Path(folder) / 'pending_removals.json'
    if path.is_symlink() or not path.is_file():
        return []
    jobs = json.loads(path.read_text(encoding='utf-8'))
    if type(jobs) is not list or any(type(item) is not str or not JOB.fullmatch(item) for item in jobs):
        raise ValueError(f'{path} is not a removal list that this helper wrote. Nothing changed. Tell the member.')
    return list(dict.fromkeys(jobs))


def save_removals(folder, jobs):
    path = Path(folder) / 'pending_removals.json'
    cleaned = list(dict.fromkeys(jobs))
    if not cleaned:
        path.unlink(missing_ok=True)
        return []
    write(path, json.dumps(cleaned, ensure_ascii=False, indent=1) + '\n')
    return cleaned


def queue_removal(folder, job):
    jobs = load_removals(folder)
    if job and job not in jobs:
        jobs = save_removals(folder, jobs + [job])
    return jobs


def save(folder, goal):
    goal['updated'] = now()
    write(Path(folder) / 'goal.json', json.dumps(goal, ensure_ascii=False, indent=1) + '\n')
    write(Path(folder) / 'goal.md', readable(goal))


def wake(folder, goal):
    """The cronjob_manage arguments of the next run. The prompt names the folder, never the objective, so the
    goal text is read as data from the file in each run. Its wake token makes every earlier pending run stale."""
    goal['wake'] = secrets.token_hex(8)
    first = (goal['objective'].splitlines() or [''])[0]
    name = 'Goal: ' + ''.join(char for char in first if char.isprintable())
    return {'action': 'create', 'schedule': f'in {goal["wait"]}m', 'name': name[:NAME_LIMIT].rstrip(),
            'prompt': (f'Goal run. Use the goal skill: prepare its helper, then run '
                       f'python3 {Path(__file__).resolve()} start {Path(folder).resolve()} --wake {goal["wake"]} and follow its '
                       'result. '
                       'Take the work only from the goal file, not from this text.'),
            'preload_tools': TOOLS}


def view(folder, goal, remove_jobs=None):
    jobs = load_removals(folder) if remove_jobs is None else list(remove_jobs)
    return {'folder': str(folder), 'status': goal['status'], 'objective': goal['objective'],
            'done_when': goal['done_when'], 'runs_used': goal['runs_used'], 'runs': goal['runs'],
            'wait_minutes': goal['wait'], 'next_job': goal.get('job'), 'remove_jobs': jobs,
            'set': goal['set'], 'log': goal['log'][-LOG_SHOWN:]}


def change(folder, mutate):
    """Run ``mutate(goal)`` under the lock and save it; ``mutate`` returns the command's extra result."""
    folder = own_folder(folder)
    with locked(folder):
        goal = load(folder)
        if goal is None:
            raise ValueError(NO_GOAL.format(folder))
        extra = mutate(goal)
        save(folder, goal)
    return {**view(folder, goal), **extra}


def new(folder, objective, done_when, runs=RUNS_DEFAULT, wait=WAIT_DEFAULT):
    objective = clean(objective, 'The objective', OBJECTIVE_LIMIT, lines=True)
    done_when = clean(done_when, 'The done-when check', CHECK_LIMIT, lines=True)
    runs, wait = bounded(runs, 'Runs', 1, RUNS_MAX), bounded(wait, 'The wait', 1, WAIT_MAX)
    folder = own_folder(folder, make=True)
    with locked(folder):
        old = load(folder)
        if old is not None and old['status'] != 'complete':
            raise ValueError(f'This agent already has a goal that is {old["status"]}. Nothing changed. Finish or '
                             'clear it first, and only when the member asks.')
        if old is not None:
            archive(folder, old)
        goal = {'objective': objective, 'done_when': done_when, 'runs': runs, 'wait': wait, 'runs_used': 0,
                'status': 'active', 'set': now(), 'job': None, 'wake': None, 'log': []}
        save(folder, goal)
    return {**view(folder, goal), 'next': 'Run start now, in this turn, and do the first run.'}


def start(folder, token=None):
    """A run that a routine started gives its wake token; a run in a chat with the member gives none."""
    if token is not None and (type(token) is not str or not TOKEN.fullmatch(token)):
        raise ValueError('Give the wake token exactly as the run prompt gives it. Nothing changed.')

    def begin(goal):
        if token is not None:
            # This run's own routine has started, so it is no longer pending.
            goal['wake'], goal['job'] = None, None
        elif goal.get('job'):
            # A chat run replaces any pending routine with a fresh wake token below, so keep the old job to remove.
            queue_removal(folder, goal['job'])
            goal['job'] = None
        if goal['status'] != 'active':
            return {'stop': f'The goal is {goal["status"]}, so this run does no goal work. Do not schedule a run. '
                            + ('Answer with exactly [SILENT].' if goal['status'] in ('paused', 'complete')
                               else 'Tell the member in one or two sentences, and say they can resume it.')}
        if goal['runs_used'] >= goal['runs']:
            goal['status'] = 'limited'
            return {'stop': f'The goal used all {goal["runs"]} runs. Do no more goal work and do not schedule a run. '
                            'Tell the member what is done and what remains, and that they can resume it with '
                            'more runs.'}
        goal['runs_used'] += 1
        # A run in a chat makes an earlier pending run stale too; `wake` gives the next run its own token.
        goal['wake'] = None
        last = goal['runs_used'] >= goal['runs']
        if last:
            # No run follows this one, so the goal is at its limit now; `finish` can still complete it.
            goal['status'] = 'limited'
        return {'run': goal['runs_used'], 'last_run': last, 'wake': None if last else wake(folder, goal),
                'next': ('This is the last run: do not schedule another. At its end, unless the goal is complete, '
                         'tell the member what is done, what remains, and that they can resume it with more runs.'
                         if last else
                         'Call cronjob_manage with exactly the wake arguments now, then run wake with its job_id. '
                         'Then work on the goal.')}
    folder = own_folder(folder)
    with locked(folder):
        goal = load(folder)
        if token is not None and (goal is None or goal.get('wake') != token):
            # A stale run gets no view of the goal, so it cannot take work from a goal that replaced its own.
            return {'folder': str(folder), 'stop': STALE}
        if goal is None:
            raise ValueError(NO_GOAL.format(folder))
        before = json.dumps(goal, sort_keys=True)
        extra = begin(goal)
        if json.dumps(goal, sort_keys=True) != before:
            save(folder, goal)
    return {**view(folder, goal), **extra}


def record_job(folder, job):
    if type(job) is not str or not JOB.fullmatch(job):
        raise ValueError('Give the job_id that cronjob_manage returned. Nothing changed.')

    def keep(goal):
        if goal['status'] != 'active':
            raise ValueError(f'The goal is {goal["status"]}. Nothing changed. Remove job {job} with cronjob_manage.')
        if goal.get('job') and goal['job'] != job:
            queue_removal(folder, goal['job'])
        goal['job'] = job
        return {}
    return change(folder, keep)


def removed(folder, job):
    """The agent removed the job with cronjob_manage, or cronjob_manage says that it does not exist."""
    if type(job) is not str or not JOB.fullmatch(job):
        raise ValueError('Give the job_id that you removed. Nothing changed.')
    folder = own_folder(folder)
    with locked(folder):
        goal = load(folder)
        jobs = load_removals(folder)
        in_removals = job in jobs
        in_goal = goal is not None and goal.get('job') == job
        if not in_removals and not in_goal:
            raise ValueError(f'Job {job} is not the pending run of this goal. Nothing changed.')
        if in_removals:
            jobs = save_removals(folder, [item for item in jobs if item != job])
        if in_goal:
            goal['job'] = None
            save(folder, goal)
        return {'folder': str(folder), 'status': 'none', 'remove_jobs': jobs} if goal is None else view(folder, goal, jobs)


def log(folder, text):
    text = clean(text, 'The log text')

    def add(goal):
        goal['log'] = (goal['log'] + [{'at': now(), 'run': goal['runs_used'], 'text': text}])[-LOG_KEEP:]
        return {}
    return change(folder, add)


def removal(jobs, then=''):
    """The step that removes pending stale runs. Each job ID stays in pending_removals.json until removed."""
    items = [item for item in (jobs or ()) if item]
    if not items:
        return {'remove_job': None, 'remove_jobs': [], 'next': then or 'No run is pending.'}
    steps = ' '.join(
        f'Call cronjob_manage with action remove and job_id {job}. When it is removed, '
        f'or cronjob_manage says that it does not exist, run removed with --job {job}.'
        for job in items
    )
    return {'remove_job': items[0], 'remove_jobs': items,
            'next': steps + (f' Then {then[0].lower()}{then[1:]}' if then else '')}


def ended(folder, goal, status, text=None):
    """Set an end status. A pending run becomes stale at once; keep its job ID until removed."""
    if goal['status'] == 'complete':
        raise ValueError('The goal is already complete. Nothing changed.')
    if text is not None:
        goal['log'] = (goal['log'] + [{'at': now(), 'run': goal['runs_used'], 'text': text}])[-LOG_KEEP:]
    if goal.get('job'):
        queue_removal(folder, goal['job'])
        goal['job'] = None
    goal['wake'], goal['status'] = None, status
    return removal(load_removals(folder))


def finish(folder, status, text):
    if status not in ('complete', 'blocked'):
        raise ValueError('The agent can set only complete or blocked. Nothing changed.')
    text = clean(text, 'The finish text')
    return change(folder, lambda goal: ended(folder, goal, status, text))


def pause(folder):
    return change(folder, lambda goal: ended(folder, goal, 'paused', 'Paused by the member.'))


def resume(folder, runs=None):
    def again(goal):
        # An active goal can resume too: the member removed its pending run, or no run could be scheduled.
        if goal['status'] == 'complete':
            raise ValueError('The goal is complete, so it cannot resume. Nothing changed. Set a new goal instead.')
        if runs is not None:
            goal['runs'] = bounded(runs, 'Runs', goal['runs_used'] + 1, goal['runs_used'] + RUNS_MAX)
        elif goal['runs_used'] >= goal['runs']:
            raise ValueError('The goal used all its runs. Nothing changed. Ask the member how many more runs to give, '
                             'and give --runs with the new total.')
        if goal.get('job'):
            queue_removal(folder, goal['job'])
            goal['job'] = None
        goal['wake'], goal['status'] = None, 'active'
        goal['log'] = (goal['log'] + [{'at': now(), 'run': goal['runs_used'], 'text': 'Resumed by the member.'}])[-LOG_KEEP:]
        return removal(load_removals(folder), 'Run start now, in this turn.')
    return change(folder, again)


def archive(folder, goal):
    done = Path(folder) / 'done'
    done.mkdir(exist_ok=True)
    stamp = goal['set'].replace(':', '').replace('-', '')
    path, number = done / f'{stamp}.md', 1
    while path.exists():
        number += 1
        path = done / f'{stamp}-{number}.md'
    write(path, readable(goal))


def clear(folder):
    folder = own_folder(folder)
    with locked(folder):
        goal = load(folder)
        if goal is None:
            raise ValueError(NO_GOAL.format(folder))
        job = goal.get('job')
        if job:
            queue_removal(folder, job)
        # The copy in `done` keeps how a goal ended; only an active goal becomes cleared.
        goal['status'] = 'cleared' if goal['status'] == 'active' else goal['status']
        goal['log'].append({'at': now(), 'run': goal['runs_used'], 'text': 'Cleared by the member.'})
        archive(folder, goal)
        for name in ('goal.json', 'goal.md'):
            (folder / name).unlink(missing_ok=True)
        pending = load_removals(folder)
    # The goal file is gone, so its wake token is too: a pending run of this goal stops as stale, while
    # pending_removals.json keeps every unremoved job ID until removed confirms it.
    return {'cleared': True, **removal(pending)}


def show(folder):
    """A Goals folder that does not exist yet has no goal; `new` makes it."""
    path = Path(folder)
    if not path.exists() and not path.is_symlink() and path.parent.resolve() == Path(__file__).resolve().parent \
            and FOLDER.fullmatch(path.name):
        return {'folder': str(folder), 'status': 'none', 'remove_jobs': []}
    folder = own_folder(folder)
    with locked(folder):
        goal = load(folder)
        jobs = load_removals(folder)
    return {'folder': str(folder), 'status': 'none', 'remove_jobs': jobs} if goal is None else view(folder, goal, jobs)


def parser():
    top = argparse.ArgumentParser(description="Read and change an agent's goal.")
    commands = top.add_subparsers(dest='command', required=True)
    made = commands.add_parser('new')
    made.add_argument('folder')
    made.add_argument('--objective', required=True)
    made.add_argument('--done-when', required=True)
    made.add_argument('--runs', type=int, default=RUNS_DEFAULT)
    made.add_argument('--wait', type=int, default=WAIT_DEFAULT, help='Minutes from one run to the next.')
    for name in ('show', 'pause', 'clear'):
        commands.add_parser(name).add_argument('folder')
    begin = commands.add_parser('start')
    begin.add_argument('folder')
    begin.add_argument('--wake', help='The wake token of the run prompt. A run in a chat gives none.')
    for name in ('wake', 'removed'):
        job = commands.add_parser(name)
        job.add_argument('folder')
        job.add_argument('--job', required=True)
    note = commands.add_parser('log')
    note.add_argument('folder')
    note.add_argument('--text', required=True)
    end = commands.add_parser('finish')
    end.add_argument('folder')
    end.add_argument('--status', required=True, choices=('complete', 'blocked'))
    end.add_argument('--text', required=True)
    again = commands.add_parser('resume')
    again.add_argument('folder')
    again.add_argument('--runs', type=int)
    return top


def run(values):
    command = values.command
    if command == 'new':
        return new(values.folder, values.objective, values.done_when, values.runs, values.wait)
    if command == 'start':
        return start(values.folder, values.wake)
    if command == 'wake':
        return record_job(values.folder, values.job)
    if command == 'removed':
        return removed(values.folder, values.job)
    if command == 'log':
        return log(values.folder, values.text)
    if command == 'finish':
        return finish(values.folder, values.status, values.text)
    if command == 'resume':
        return resume(values.folder, values.runs)
    return {'show': show, 'pause': pause, 'clear': clear}[command](values.folder)


def main(argv=None):
    values = parser().parse_args(argv)
    try:
        print(json.dumps(run(values), ensure_ascii=False, indent=2))
    except (OSError, UnicodeError, ValueError, LookupError) as error:
        print(f'Not ready: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
