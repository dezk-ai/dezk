#!/usr/bin/env python3
import argparse
import datetime
import fcntl
import hashlib
from html import escape
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

FILE_LIMIT = 64 * 1024
FILES_LIMIT = 64
TASK_LIMIT = 300
TEXT_LIMIT = 300
DAYS_LIMIT = 1000
BEHIND_MARGIN = 10
NOTE_LIMIT = 20
WEEK_LIMIT = 26
WEEK_DAYS = 5
DATE = r'(\d{4}-\d{2}-\d{2})'
TASK = re.compile(r'^- \[([ ~x-])\] ([TM][1-9][0-9]{0,3}) (.+?)\s*$')
TITLE = re.compile(r'^# (.+?)\s*$')
PHASE = re.compile(r'^## (.+?)\s*$')
NOTE = re.compile(r'^ {2,}(\S.*?)\s*$')
START = re.compile(rf'^start:{DATE}\s*$')
ID = re.compile(r'[TM][1-9][0-9]{0,3}')
NAME = re.compile(r'[a-z0-9][a-z0-9-]{0,47}')
WORD = re.compile(r'[a-z0-9][a-z0-9-]{0,31}')
TOKEN = {'days': re.compile(r'(?<!\S)days:(\d{1,4})(?!\S)'),
         'progress': re.compile(r'(?<!\S)progress:(\d{1,3})(?!\S)'),
         'start': re.compile(rf'(?<!\S)start:{DATE}(?!\S)'),
         'due': re.compile(rf'(?<!\S)due:{DATE}(?!\S)'),
         'done': re.compile(rf'(?<!\S)done:{DATE}(?!\S)'),
         'base': re.compile(rf'(?<!\S)base:{DATE}/{DATE}(?!\S)'),
         'after': re.compile(r'(?<!\S)after:([TM][0-9]+(?:,[TM][0-9]+)*)(?!\S)'),
         'milestone': re.compile(r'(?<!\S)milestone(?!\S)'),
         'person': re.compile(r'(?<!\S)@([a-z0-9][a-z0-9-]*)(?!\S)')}
STATUS = {' ': 'open', '~': 'in_progress', 'x': 'done', '-': 'canceled'}
MARK = {status: mark for mark, status in STATUS.items()}
ACTIVE = ('open', 'in_progress')


def date(text):
    try:
        return datetime.date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def checked_date(text, name):
    value = date(text) if type(text) is str and re.fullmatch(DATE, text) else None
    if value is None:
        raise ValueError(f'{name} must be a date in the form YYYY-MM-DD. Work out the date, then try again.')
    return value


def clean(text, name='The text'):
    value = ' '.join(text.split()) if type(text) is str else ''
    if not 1 <= len(value) <= TEXT_LIMIT:
        raise ValueError(f'{name} must be 1 to {TEXT_LIMIT} characters.')
    if any(pattern.search(value) for pattern in TOKEN.values()):
        raise ValueError(f'{name} cannot hold a field such as days:, due:, after: or @name. Use the options.')
    return value


def notes_of(values):
    if not all(type(value) is str for value in values):
        raise ValueError('A note is text.')
    notes = [' '.join(value.split()) for value in values if value.strip()]
    if len(notes) > NOTE_LIMIT or any(len(note) > TEXT_LIMIT for note in notes):
        raise ValueError(f'A task has at most {NOTE_LIMIT} notes of at most {TEXT_LIMIT} characters each.')
    return notes


def workday(day):
    return day + datetime.timedelta(days=(7 - day.weekday()) % 7 if day.weekday() >= 5 else 0)


def index_of(start, day):
    day = workday(day)
    weeks, rest = divmod((day - start).days, 7)
    count = weeks * 5
    probe = start + datetime.timedelta(days=weeks * 7)
    for _ in range(rest):
        count += probe.weekday() < 5
        probe += datetime.timedelta(days=1)
    return count


def day_of(start, index):
    weeks, rest = divmod(index, 5)
    day = start + datetime.timedelta(days=weeks * 7)
    while rest:
        day += datetime.timedelta(days=1)
        rest -= day.weekday() < 5
    return day


def parse_task(mark, task_id, text, number, line):
    task = {'id': task_id, 'line': number, 'digest': digest(line), 'status': STATUS[mark],
            'milestone': bool(TOKEN['milestone'].search(text)), 'people': TOKEN['person'].findall(text), 'after': []}
    for name in ('days', 'progress'):
        found = TOKEN[name].search(text)
        task[name] = int(found[1]) if found else None
    for name in ('start', 'due', 'done'):
        found = TOKEN[name].search(text)
        task[name] = found[1] if found else None
    found = TOKEN['after'].search(text)
    if found:
        task['after'] = list(dict.fromkeys(found[1].split(',')))
    found = TOKEN['base'].search(text)
    task['base'] = [found[1], found[2]] if found else None
    task['notes'] = []
    for pattern in TOKEN.values():
        text = pattern.sub('', text)
    task['text'] = ' '.join(text.split())
    problem = None
    if task['milestone'] != task_id.startswith('M'):
        problem = 'A milestone has an M number and the word milestone; a task has a T number.'
    elif task['milestone'] and task['days'] not in (None, 0):
        problem = 'A milestone takes no days.'
    elif not task['milestone'] and not (task['days'] and task['days'] <= DAYS_LIMIT):
        problem = f'A task needs days:N, from 1 to {DAYS_LIMIT}.'
    elif task['progress'] is not None and task['progress'] > 100:
        problem = 'Progress is 0 to 100.'
    elif any(task[name] and not date(task[name]) for name in ('start', 'due', 'done')) or (
            task['base'] and not (date(task['base'][0]) and date(task['base'][1]) and task['base'][0] <= task['base'][1])):
        problem = 'A date is not real.'
    elif not task['text']:
        problem = 'The task has no text.'
    task['days'] = 0 if task['milestone'] else task['days']
    task['progress'] = 100 if task['status'] == 'done' else (task['progress'] or 0)
    return task, problem


def lines_of(path):
    data = path.read_bytes()
    if len(data) > FILE_LIMIT:
        raise ValueError(f'{path.name} is over {FILE_LIMIT} bytes')
    return data.decode('utf-8').split('\n')


def digest(line):
    return hashlib.sha256(line.encode()).hexdigest()[:16]


def read_plan(path):
    plan = {'name': path.stem, 'title': path.stem, 'start': None, 'tasks': [], 'phases': [], 'problems': []}
    seen, phase, owner, raw = set(), None, None, []
    for number, line in enumerate(lines_of(path), 1):
        heading, start, match, part = TITLE.match(line), START.match(line), TASK.match(line), PHASE.match(line)
        note = NOTE.match(line)
        if note and owner is not None:
            # Indented lines under a task are its notes; the digest covers them, so an edit sees a change.
            if len(owner['notes']) >= NOTE_LIMIT:
                plan['problems'].append({'line': number, 'text': line.strip(),
                                         'problem': f'A task has at most {NOTE_LIMIT} note lines.'})
            owner['notes'].append(note[1])
            raw.append(line)
            owner['digest'] = digest('\n'.join(raw))
            continue
        owner = None
        if heading and not plan['tasks'] and plan['title'] == plan['name']:
            plan['title'] = heading[1]
        elif start and not plan['tasks'] and date(start[1]):
            plan['start'] = start[1]
        elif part:
            phase = part[1]
            if phase in plan['phases']:
                plan['problems'].append({'line': number, 'text': line.strip(), 'problem': f'The phase {phase} is used twice.'})
            plan['phases'].append(phase)
        elif match:
            task, problem = parse_task(match[1], match[2], match[3], number, line)
            task['phase'] = phase
            if task['id'] in seen:
                problem = f'{task["id"]} is used twice.'
            seen.add(task['id'])
            if problem:
                plan['problems'].append({'line': number, 'text': line.strip(), 'problem': problem})
            else:
                plan['tasks'].append(task)
                owner, raw = task, [line]
        elif note:
            plan['problems'].append({'line': number, 'text': line.strip(), 'problem': 'A note line must be right under its task.'})
        elif line.strip():
            plan['problems'].append({'line': number, 'text': line.strip(), 'problem': 'The helper cannot read this line.'})
    if plan['start'] is None:
        plan['problems'].append({'line': 0, 'text': '', 'problem': 'The plan has no start:YYYY-MM-DD line.'})
    ids = {task['id'] for task in plan['tasks']}
    for task in plan['tasks']:
        for other in task['after']:
            if other not in ids or other == task['id']:
                plan['problems'].append({'line': task['line'], 'text': f'{task["id"]} after:{other}',
                                         'problem': f'{task["id"]} waits for {other}, which is not in this plan.'})
        task['after'] = [other for other in task['after'] if other in ids and other != task['id']]
    if plan['start'] and order(plan['tasks']) is None:
        plan['problems'].append({'line': 0, 'text': '', 'problem': 'The dependencies make a loop.'})
    return plan


def order(tasks):
    waiting = {task['id']: set(task['after']) for task in tasks}
    by_id, done = {task['id']: task for task in tasks}, []
    while waiting:
        ready = sorted(key for key, value in waiting.items() if not value)
        if not ready:
            return None
        for key in ready:
            done.append(by_id[key])
            del waiting[key]
        for value in waiting.values():
            value.difference_update(ready)
    return done


def percent(tasks):
    work = [task for task in tasks if task['status'] != 'canceled' and not task['milestone']]
    total = sum(task['days'] for task in work)
    return round(sum(task['days'] * task['progress'] for task in work) / total) if total else None


def schedule(plan, today=None):
    if plan['problems']:
        raise ValueError('Fix the plan first: ' + json.dumps(plan['problems'][:10], ensure_ascii=False))
    start = workday(date(plan['start']))
    today = today or datetime.date.today()
    now = index_of(start, today)
    tasks = order(plan['tasks'])
    by_id = {task['id']: task for task in tasks}
    length = {task['id']: 0 if task['status'] == 'canceled' else task['days'] for task in tasks}
    for task in tasks:
        early = max([0] + [by_id[other]['early_finish'] for other in task['after']])
        if task['start']:
            early = max(early, index_of(start, date(task['start'])))
        task['early_start'], task['early_finish'] = early, early + length[task['id']]
    end = max([task['early_finish'] for task in tasks] + [0])
    for task in reversed(tasks):
        later = [by_id[other]['late_start'] for other in by_id if task['id'] in by_id[other]['after']]
        task['late_finish'] = min(later + [end])
        task['late_start'] = task['late_finish'] - length[task['id']]
    for task in tasks:
        task['slack'] = task['late_start'] - task['early_start']
        task['critical'] = task['slack'] == 0 and task['status'] != 'canceled'
        if task['milestone']:
            task['start_date'] = task['finish_date'] = day_of(start, max(task['early_start'] - 1, 0)).isoformat()
        else:
            task['start_date'] = day_of(start, task['early_start']).isoformat()
            task['finish_date'] = day_of(start, task['early_finish'] - 1).isoformat()
        active = task['status'] in ACTIVE
        task['late'] = bool(task['due']) and task['finish_date'] > task['due'] and task['status'] != 'canceled'
        task['days_late'] = (index_of(start, date(task['finish_date'])) - index_of(start, date(task['due']))
                             if task['late'] else 0)
        task['overdue'] = active and bool(task['due']) and today.isoformat() > task['due']
        # Working days between the saved baseline finish and the planned finish; above zero is later.
        task['slip'] = (index_of(start, date(task['finish_date'])) - index_of(start, date(task['base'][1]))
                        if task['base'] else None)
        expected = None
        if active and not task['milestone'] and now > task['early_start']:
            expected = min(100, round(100 * (now - task['early_start']) / task['days']))
        task['expected_progress'] = expected
        task['behind'] = expected is not None and task['progress'] + BEHIND_MARGIN < expected
    critical = [task['id'] for task in tasks if task['critical']]
    finish = day_of(start, max(end - 1, 0))
    bases = [task['base'][1] for task in tasks if task['base']]
    baseline = {'finish': max(bases), 'slip': index_of(start, finish) - index_of(start, date(max(bases)))} if bases else None
    phases = []
    for name in [None, *plan['phases']]:
        inside = [task for task in tasks if task.get('phase') == name]
        if inside:
            phases.append({'name': name, 'tasks': [task['id'] for task in sorted(inside, key=lambda task: task['line'])],
                           'start': min(task['start_date'] for task in inside),
                           'finish': max(task['finish_date'] for task in inside),
                           'percent_done': percent(inside), 'critical': any(task['critical'] for task in inside),
                           'late': any(task['late'] or task['overdue'] or task['behind'] for task in inside
                                       if task['status'] in ACTIVE)})
    return {'name': plan['name'], 'title': plan['title'], 'start': start.isoformat(), 'today': today.isoformat(),
            'finish': finish.isoformat(), 'working_days': end, 'baseline': baseline,
            'percent_done': percent(tasks), 'critical_path': critical, 'phases': phases,
            'tasks': sorted(tasks, key=lambda task: (task['early_start'], task['line']))}


NO_FOLDER = ('The folder {} does not exist. Nothing changed. Use the full path of the Project folder that your '
             'instructions name. If that folder is new, run new with that path, then run this again.')
NOT_OWN = ('{} holds the plans of every agent. Nothing changed. Use the Project folder that your instructions '
           'name.')


def own_folder(folder):
    folder = Path(folder)
    if (folder / 'plan.py').exists():
        raise ValueError(NOT_OWN.format(folder))
    if not folder.is_dir():
        raise ValueError(NO_FOLDER.format(folder))
    return folder


def new_folder(path=None):
    """``path`` is the agent's fixed folder that the host names; making it again changes nothing.
    Without a path, one random folder for a host that names none."""
    root = Path(__file__).resolve().parent
    if path is not None:
        folder = Path(path)
        if folder.is_symlink() or folder.parent.resolve() != root or not re.fullmatch('[a-z0-9][a-z0-9-]{0,47}', folder.name):  # The agent's name
            raise ValueError(f'Give the exact Project folder path from your instructions, such as {root}/contract-desk.')
        folder.mkdir(exist_ok=True)
        return {'folder': str(folder), 'next': 'Use this folder. Your instructions name it each turn, so do not save it '
                                               'in your note.'}
    while True:
        folder = root / ''.join(secrets.choice('abcdefghijklmnopqrstuvwxyz0123456789') for _ in range(8))
        try:
            folder.mkdir()
        except FileExistsError:
            continue
        return {'folder': str(folder),
                'note': f'Project folder: {folder}. Read the project-plan skill before you use it.',
                'next': 'Add the note line with memory, target memory, now. Without it, your next turn cannot find '
                        'these plans.'}


def inside(folder, path):
    return path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(folder.resolve())


def plan_path(folder, name):
    if type(name) is not str or not NAME.fullmatch(name):
        raise ValueError('A plan name uses lowercase letters, digits and hyphens, such as website-launch.')
    return Path(folder) / f'{name}.md'


def plans_of(folder):
    folder = own_folder(folder)
    paths = [path for path in sorted(folder.glob('*.md')) if inside(folder, path)]
    if len(paths) > FILES_LIMIT:
        raise ValueError(f'The folder has more than {FILES_LIMIT} plans.')
    return [read_plan(path) for path in paths]


def plan_of(folder, name):
    folder, path = own_folder(folder), plan_path(folder, name)
    if not inside(folder, path):
        raise ValueError(f'There is no plan called {name}. The plans are: '
                         + ', '.join(plan['name'] for plan in plans_of(folder)))
    return read_plan(path)


def summary(folder, today=None):
    today = date(today) if today else datetime.date.today()
    result, people, scheduled = {'today': today.isoformat(), 'plans': [], 'people': {}}, {}, []
    for plan in plans_of(folder):
        if plan['problems']:
            result['plans'].append({'name': plan['name'], 'title': plan['title'], 'problems': plan['problems']})
            continue
        facts = schedule(plan, today)
        scheduled.append(dict(facts))
        tasks = facts.pop('tasks')
        brief = lambda task, plan=plan: {'plan': plan['name'], 'id': task['id'], 'text': task['text'],
                              'start': task['start_date'], 'finish': task['finish_date'], 'due': task['due'],
                              'days_late': task['days_late'], 'progress': task['progress']}
        active = [task for task in tasks if task['status'] in ACTIVE]
        result['plans'].append({**facts, 'counts': {status: sum(task['status'] == status for task in tasks)
                                                    for status in STATUS.values()},
                                'overdue': [brief(task) for task in active if task['overdue']],
                                'late': [brief(task) for task in active if task['late']],
                                'behind': [brief(task) for task in active if task['behind']],
                                'unassigned': [task['id'] for task in active if not task['people']],
                                'next_milestones': [brief(task) for task in active if task['milestone']][:5]})
        for task in active:
            for person in task['people']:
                entry = people.setdefault(person, {'now': [], 'next': [], 'late': []})
                if task['overdue'] or task['late'] or task['behind']:
                    entry['late'].append(brief(task))
                if task['start_date'] <= today.isoformat() <= task['finish_date']:
                    entry['now'].append(brief(task))
                elif task['start_date'] > today.isoformat():
                    entry['next'].append(brief(task))
    for entry in people.values():
        entry['next'] = sorted(entry['next'], key=lambda task: task['start'])[:5]
    result['people'] = dict(sorted(people.items()))
    result['workload'] = workload(scheduled, today)
    return result


def check(folder):
    return {'problems': [{'plan': plan['name'], **problem} for plan in plans_of(folder) for problem in plan['problems']]}


class locked:

    def __init__(self, folder):
        self.path = Path(folder) / '.lock'

    def __enter__(self):
        own_folder(self.path.parent)
        self.handle = open(self.path, 'w')
        fcntl.flock(self.handle, fcntl.LOCK_EX)

    def __exit__(self, *details):
        self.handle.close()


def write(path, text):
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix='.plan-')
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as output:
            output.write(text)
        os.replace(temporary, path)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


def task_line(task):
    tokens = [task['id'], task['text']]
    tokens += ['milestone'] if task['milestone'] else [f'days:{task["days"]}']
    if task['progress'] and task['status'] != 'done' and not task['milestone']:
        tokens.append(f'progress:{task["progress"]}')
    for name in ('start', 'due', 'done'):
        if task[name]:
            tokens.append(f'{name}:{task[name]}')
    if task['after']:
        tokens.append('after:' + ','.join(task['after']))
    if task.get('base'):
        tokens.append('base:' + '/'.join(task['base']))
    tokens += ['@' + person for person in task['people']]
    return f'- [{MARK[task["status"]]}] ' + ' '.join(tokens)


def people_of(values):
    for value in values:
        if not WORD.fullmatch(value):
            raise ValueError('A person is a short name in lowercase letters, digits and hyphens, such as dana.')
    return list(dict.fromkeys(values))


def changed(folder, name, change, expected=None):
    folder, path = Path(folder), plan_path(folder, name)
    with locked(folder):
        plan = plan_of(folder, name)
        if plan['problems']:
            raise ValueError('Fix the plan first: ' + json.dumps(plan['problems'][:10], ensure_ascii=False))
        lines = lines_of(path)
        task = change(plan)
        if expected is not None and expected != task.get('digest'):
            raise LookupError('This task changed. Read the plan again, then try again.')
        if order(plan['tasks']) is None:
            raise ValueError('That makes a loop: a task would wait for itself. Nothing changed.')
        if len(plan['tasks']) > TASK_LIMIT:
            raise ValueError(f'A plan holds at most {TASK_LIMIT} tasks.')
        line = task_line(task)
        if task.get('line'):
            # The task's line and its note lines, as they were read, give way to the new ones.
            kept = 1 + (task['old_notes'] if 'old_notes' in task else len(task.get('notes', [])))
            lines[task['line'] - 1:task['line'] - 1 + kept] = [line] + ['  ' + text for text in task.get('notes', [])]
        else:
            insert(lines, line, task.get('phase'))
        write(path, '\n'.join(lines))
        check_plan = read_plan(path)
        if check_plan['problems']:
            raise ValueError('The saved plan has a problem: ' + json.dumps(check_plan['problems'][:3]))
    return {'plan': name, 'saved': line}


def insert(lines, line, phase):
    start = next((index + 1 for index, text in enumerate(lines) if PHASE.match(text) and PHASE.match(text)[1] == phase),
                 None) if phase else None
    if phase and start is None:
        at = len(lines)
        while at and not lines[at - 1].strip():
            at -= 1
        lines[at:at] = ['', f'## {phase}', '', line]
        return
    at = len(lines) if start is None else next((index for index in range(start, len(lines)) if PHASE.match(lines[index])),
                                               len(lines))
    if start is None:
        at = next((index for index, text in enumerate(lines) if PHASE.match(text)), len(lines))
    while at and not lines[at - 1].strip():
        at -= 1
    if at and (START.match(lines[at - 1]) or PHASE.match(lines[at - 1])):
        lines[at:at] = ['', line]
    else:
        lines[at:at] = [line]


def create(folder, name, title, start):
    folder, path = own_folder(folder), plan_path(folder, name)
    start = checked_date(start, 'The start date')
    with locked(folder):
        if path.exists():
            raise ValueError(f'A plan called {name} already exists.')
        if len(plans_of(folder)) >= FILES_LIMIT:
            raise ValueError(f'The folder has {FILES_LIMIT} plans already.')
        write(path, f'# {clean(title, "The title")}\nstart:{start.isoformat()}\n\n')
    return {'plan': name, 'start': start.isoformat()}


def find(plan, task_id):
    found = [task for task in plan['tasks'] if task['id'] == task_id]
    if not found:
        raise ValueError(f'{plan["name"]} has no task {task_id}. Run schedule to see the tasks.')
    return found[0]


def add(folder, name, text, days=None, milestone=False, after=(), start=None, due=None, people=(), phase=None):
    if milestone == (days is not None):
        raise ValueError('Give --days for a task, or --milestone for a milestone.')
    if days is not None and not 1 <= days <= DAYS_LIMIT:
        raise ValueError(f'A task takes 1 to {DAYS_LIMIT} working days.')

    def change(plan):
        prefix = 'M' if milestone else 'T'
        number = max([int(task['id'][1:]) for task in plan['tasks'] if task['id'][0] == prefix] + [0]) + 1
        for other in after:
            find(plan, other)
        task = {'id': f'{prefix}{number}', 'text': clean(text), 'status': 'open', 'milestone': milestone,
                'days': 0 if milestone else days, 'progress': 0, 'after': list(dict.fromkeys(after)),
                'start': start and checked_date(start, 'The start date').isoformat(),
                'due': due and checked_date(due, 'The due date').isoformat(), 'done': None,
                'people': people_of(people), 'phase': phase and clean(phase, 'The phase')}
        plan['tasks'].append(task)
        return task
    return changed(folder, name, change)


def edit(folder, name, task_id, expected=None, text=None, days=None, progress=None, status=None, start=None,
         due=None, people=None, today=None, notes=None, add_notes=()):
    if status is not None and status not in MARK:
        raise ValueError('Choose open, in_progress, done or canceled.')
    if progress is not None and (type(progress) is not int or not 0 <= progress <= 100):
        raise ValueError('Progress is a whole number from 0 to 100.')
    if days is not None and (type(days) is not int or not 1 <= days <= DAYS_LIMIT):
        raise ValueError(f'A task takes 1 to {DAYS_LIMIT} working days.')
    today = date(today) if today else datetime.date.today()

    def change(plan):
        task = find(plan, task_id)
        if text is not None:
            task['text'] = clean(text)
        if days is not None:
            if task['milestone']:
                raise ValueError('A milestone takes no days.')
            task['days'] = days
        for key, value in (('start', start), ('due', due)):
            if value is not None:
                task[key] = None if value == 'none' else checked_date(value, f'The {key} date').isoformat()
        if people is not None:
            task['people'] = people_of(people)
        if notes is not None or add_notes:
            # Notes replace the task's notes, add_notes go after them.
            task['old_notes'] = len(task['notes'])
            task['notes'] = notes_of((task['notes'] if notes is None else list(notes)) + list(add_notes))
        if progress is not None:
            task['progress'] = progress
            if status is None and task['status'] == 'open' and progress:
                task['status'] = 'in_progress'
        if status is not None:
            task['status'] = status
            if status != 'done' and task['done']:
                task['progress'] = min(task['progress'], 99)
        if task['status'] == 'done':
            task['progress'], task['done'] = 100, task['done'] or today.isoformat()
        else:
            task['done'] = None
        return task
    return changed(folder, name, change, expected)


def baseline(folder, name, clear=False):
    """Save each task's planned dates on its line as base:START/FINISH, or remove them with ``clear``.
    A new baseline replaces the old one. A canceled task keeps no baseline."""
    folder, path = Path(folder), plan_path(folder, name)
    with locked(folder):
        plan = plan_of(folder, name)
        facts = {task['id']: task for task in schedule(plan)['tasks']}
        lines = lines_of(path)
        for task in plan['tasks']:
            fact = facts[task['id']]
            task['base'] = None if clear or task['status'] == 'canceled' else [fact['start_date'], fact['finish_date']]
            lines[task['line'] - 1] = task_line(task)
        write(path, '\n'.join(lines))
        if read_plan(path)['problems']:
            raise ValueError('The saved plan has a problem. Run check.')
    facts = schedule(plan_of(folder, name))
    return {'plan': name, 'baseline': facts['baseline'],
            'tasks': sum(task['base'] is not None for task in facts['tasks'])}


def workload(plans, today):
    """Each person's working days of open and in-progress tasks in each week, from the week of the first one.
    A task with two people gives each of them its days. More than five days in a week is more than one person can do."""
    days = {}
    for plan in plans:
        start = date(plan['start'])
        for task in plan['tasks']:
            if task['status'] not in ACTIVE or task['milestone']:
                continue
            for index in range(task['early_start'], task['early_finish']):
                monday = day_of(start, index)
                monday -= datetime.timedelta(days=monday.weekday())
                for person in task['people']:
                    week = days.setdefault(person, {}).setdefault(monday.isoformat(), {'days': 0, 'tasks': []})
                    week['days'] += 1
                    label = f'{plan["name"]} {task["id"]}'
                    if label not in week['tasks']:
                        week['tasks'].append(label)
    found = sorted({week for person in days.values() for week in person})
    this = (today - datetime.timedelta(days=today.weekday())).isoformat()
    if len(found) > WEEK_LIMIT:
        found = [week for week in found if week >= this][:WEEK_LIMIT] or found[-WEEK_LIMIT:]
    if not found:
        return {'weeks': [], 'people': {}, 'limit': WEEK_DAYS}
    weeks, monday = [], date(found[0])
    while monday.isoformat() <= found[-1]:
        weeks.append(monday.isoformat())
        monday += datetime.timedelta(days=7)
    people = {person: [entry.get(week, {'days': 0, 'tasks': []}) for week in weeks] for person, entry in sorted(days.items())}
    return {'weeks': weeks, 'people': people, 'limit': WEEK_DAYS,
            'over': {person: [week for week, cell in zip(weeks, cells, strict=True) if cell['days'] > WEEK_DAYS]
                     for person, cells in people.items() if any(cell['days'] > WEEK_DAYS for cell in cells)}}


def link(folder, name, task_id, after, remove=False):
    def change(plan):
        task, other = find(plan, task_id), find(plan, after)
        if remove:
            task['after'] = [value for value in task['after'] if value != other['id']]
        elif other['id'] == task['id']:
            raise ValueError('A task cannot wait for itself.')
        elif other['id'] not in task['after']:
            task['after'].append(other['id'])
        return task
    return changed(folder, name, change)


def remove(folder, name, task_id, expected=None):
    """Delete a task and its notes. A task that waited for it waits for what the deleted task waited for,
    so the order of the rest of the plan stays the same."""
    folder, path = Path(folder), plan_path(folder, name)
    with locked(folder):
        plan = plan_of(folder, name)
        if plan['problems']:
            raise ValueError('Fix the plan first: ' + json.dumps(plan['problems'][:10], ensure_ascii=False))
        task = find(plan, task_id)
        if expected is not None and expected != task['digest']:
            raise LookupError('This task changed. Read the plan again, then try again.')
        lines, waiting = lines_of(path), []
        for other in plan['tasks']:
            if task['id'] in other['after']:
                other['after'] = list(dict.fromkeys(
                    item for value in other['after'] for item in (task['after'] if value == task['id'] else [value])))
                lines[other['line'] - 1] = task_line(other)
                waiting.append(other['id'])
        del lines[task['line'] - 1:task['line'] + len(task['notes'])]
        write(path, '\n'.join(lines))
        if read_plan(path)['problems']:
            raise ValueError('The saved plan has a problem. Run check.')
    return {'plan': name, 'deleted': task['id'], 'now_wait_for': {other: task['after'] for other in waiting}}


def local_status(port, headers=None):
    request = urllib.request.Request(f'http://127.0.0.1:{port}/api/state', headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except OSError:
        return None


def start_app(folder):
    folder = own_folder(folder).resolve()
    root = Path(__file__).resolve().parent
    port = 8900 + int(hashlib.sha256(folder.name.encode()).hexdigest()[:6], 16) % 800
    command = ['python3', 'plan_app.py', '--port', str(port), '--folder', str(folder)]
    owner = {'X-Dezk-App-Owner': '1'}
    pid = None
    if local_status(port, owner) != 200:
        with open(root / 'app.log', 'ab') as log:
            pid = subprocess.Popen([sys.executable, *command[1:]], cwd=root, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True).pid
        for _ in range(100):
            if local_status(port, owner) == 200:
                break
            time.sleep(0.1)
    if local_status(port, owner) != 200 or local_status(port) != 403:
        raise ValueError(f'The app did not start on port {port}. Read {root}/app.log.')
    return {'checked': True, 'pid': pid, 'next': 'Call app.run now with these exact arguments.',
            'arguments': {'name': 'project-plan', 'port': port, 'command': command, 'cwd': 'projects'}}


def mail(folder, name, today=None):
    plan = schedule(plan_of(folder, name), today)
    start, end = date(plan['start']), plan['working_days']
    step = 1 if end <= 30 else 5 if end <= 150 else 20
    cols = range(0, max(end, 1), step)
    td = '<td style="padding:1px 4px;white-space:nowrap">'
    form = '%d' if step == 1 else '%m-%d'
    head = ''.join(f'<th style="font-size:9px;white-space:nowrap">{day_of(start, c):{form}}</th>' for c in cols)
    rows, lines = [], []
    for t in plan['tasks']:
        if t['status'] == 'canceled':
            continue
        flag = 'late' if t['late'] or t['overdue'] else 'behind' if t['behind'] else ''
        color = '#9ca3af' if t['status'] == 'done' else '#dc2626' if t['critical'] else '#3b82f6'
        cells = ''
        for c in cols:
            if t['milestone']:
                on = c <= t['early_start'] - 1 < c + step or c == t['early_start'] == 0
                cells += f'<td style="color:{color}">{"&#9670;" if on else ""}</td>'
            else:
                on = t['early_start'] < c + step and c < t['early_finish']
                cells += f'<td style="width:12px;background:{color}"></td>' if on else '<td></td>'
        who = ', '.join(t['people'])
        rows.append(f'<tr>{td}{t["id"]} {escape(t["text"])}</td>{td}{escape(who)}</td>{td}{t["finish_date"]}</td>'
                    f'{cells}{td}<b style="color:#dc2626">{flag}</b></td></tr>')
        lines.append(f'{t["id"]} {t["text"]}: {t["start_date"]} to {t["finish_date"]}'
                     + (f' ({who})' if who else '') + (f' {flag.upper()}' if flag else ''))
    facts = (f'Finish {plan["finish"]}. {plan["percent_done"] or 0}% done. '
             f'Critical path: {", ".join(plan["critical_path"]) or "none"}.')
    html = (f'<div style="font:13px sans-serif"><h2>{escape(plan["title"])}</h2><p>{escape(facts)}</p>'
            f'<table style="border-collapse:collapse"><tr><th></th><th></th><th>Finish</th>{head}<th></th></tr>'
            + ''.join(rows) + '</table><p style="color:#666">Red: critical path. Grey: done. '
            f'&#9670;: milestone. Columns: {("days", "weeks", "months")[(step > 1) + (step > 5)]}.</p></div>')
    if len(html) > 95000:
        raise ValueError('The plan is too large for one email. Send the summary as text instead.')
    return {'subject': f'{plan["title"]}: plan to {plan["finish"]}', 'text': '\n'.join([plan['title'], facts, ''] + lines),
            'html': html}


def parser():
    top = argparse.ArgumentParser(description='Read and change project plans.')
    commands = top.add_subparsers(dest='command', required=True)
    commands.add_parser('new').add_argument('folder', nargs='?')
    for name in ('app', 'check'):
        commands.add_parser(name).add_argument('folder')
    facts = commands.add_parser('summary')
    facts.add_argument('folder')
    facts.add_argument('--today')
    made = commands.add_parser('create')
    made.add_argument('folder')
    made.add_argument('--plan', required=True)
    made.add_argument('--title', required=True)
    made.add_argument('--start', required=True)
    saved = commands.add_parser('baseline')
    saved.add_argument('folder')
    saved.add_argument('--plan', required=True)
    saved.add_argument('--clear', action='store_true')
    for name in ('schedule', 'email'):
        shown = commands.add_parser(name)
        shown.add_argument('folder')
        shown.add_argument('--plan', required=True)
        shown.add_argument('--today')
    item = commands.add_parser('add')
    item.add_argument('folder')
    item.add_argument('--plan', required=True)
    item.add_argument('--text', required=True)
    item.add_argument('--days', type=int)
    item.add_argument('--milestone', action='store_true')
    item.add_argument('--after', action='append', default=[])
    item.add_argument('--start')
    item.add_argument('--due')
    item.add_argument('--person', action='append', default=[])
    item.add_argument('--phase')
    change = commands.add_parser('set')
    change.add_argument('folder')
    change.add_argument('--plan', required=True)
    change.add_argument('--task', required=True)
    change.add_argument('--text')
    change.add_argument('--days', type=int)
    change.add_argument('--progress', type=int)
    change.add_argument('--status', choices=tuple(MARK))
    change.add_argument('--start')
    change.add_argument('--due')
    change.add_argument('--person', action='append')
    change.add_argument('--no-person', action='store_true')
    change.add_argument('--note', action='append', default=[])
    change.add_argument('--no-notes', action='store_true')
    joined = commands.add_parser('link')
    joined.add_argument('folder')
    joined.add_argument('--plan', required=True)
    joined.add_argument('--task', required=True)
    joined.add_argument('--after', required=True)
    joined.add_argument('--remove', action='store_true')
    dropped = commands.add_parser('delete')
    dropped.add_argument('folder')
    dropped.add_argument('--plan', required=True)
    dropped.add_argument('--task', required=True)
    return top


def run(values):
    if values.command == 'new':
        return new_folder(values.folder)
    if values.command == 'app':
        return start_app(values.folder)
    if values.command == 'check':
        return check(values.folder)
    if values.command == 'summary':
        return summary(values.folder, values.today and checked_date(values.today, 'Today').isoformat())
    if values.command == 'create':
        return create(values.folder, values.plan, values.title, values.start)
    if values.command in ('schedule', 'email'):
        today = values.today and checked_date(values.today, 'Today')
        if values.command == 'email':
            return mail(values.folder, values.plan, today)
        return schedule(plan_of(values.folder, values.plan), today)
    if values.command == 'add':
        return add(values.folder, values.plan, values.text, values.days, values.milestone, values.after,
                   values.start, values.due, values.person, values.phase)
    if values.command == 'link':
        return link(values.folder, values.plan, values.task, values.after, values.remove)
    if values.command == 'baseline':
        return baseline(values.folder, values.plan, values.clear)
    if values.command == 'delete':
        return remove(values.folder, values.plan, values.task)
    people = [] if values.no_person else values.person
    notes = [] if values.no_notes else None
    if all(value is None for value in (values.text, values.days, values.progress, values.status, values.start,
                                       values.due, people, notes)) and not values.note:
        raise ValueError('Give at least one change.')
    return edit(values.folder, values.plan, values.task, text=values.text, days=values.days, progress=values.progress,
                status=values.status, start=values.start, due=values.due, people=people, notes=notes,
                add_notes=values.note)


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
