#!/usr/bin/env python3
"""competitor-watch helper: run a watch in steps that its files record.

    python3 watch.py plan <watch folder>
    python3 watch.py company <watch folder> <company> <events.json | ->
    python3 watch.py finish <watch folder>
    python3 watch.py digest <watch folder>

`plan` starts a run, or prints the pending units of an unfinished run; within
REST minutes of a finished run it starts none and prints that run's digest.
`company` records one company's events and sources from a JSON object
{"events": [...], "sources": [...]}: it skips an event dated before the window
or already recorded, and marks the company done, or gap when no source was read.
`finish` refuses while a company is pending, adds the run to runs.csv and prints
the events of this run for the digest. `digest` prints the last finished run
again and changes nothing. The standard library only; the helper
reads and writes only the watch folder.
"""
import csv
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

COLUMNS = {
    'events.csv': ('event_id', 'company', 'event', 'category', 'event_date', 'confidence', 'source_url', 'publisher', 'first_seen'),
    'checks.csv': ('run_at', 'company', 'source', 'status', 'note'),
    'runs.csv': ('run_at', 'window_start', 'window_end', 'new_events', 'gaps'),
    'progress.csv': ('run_at', 'window_start', 'window_end', 'unit', 'status', 'new_events', 'note'),
}
CONFIDENCE = ('confirmed', 'reported', 'signal')
DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
CONTINUE = 'Do every pending company in this reply without stopping, then run finish.'
REST = 30
REPLY = ('This is the digest: write it in your reply now. There is no digest file. '
         'Do not run plan again in this reply.')


def fail(message):
    print(f'Not done: {message}', file=sys.stderr)
    sys.exit(1)


def rows(folder, name):
    path = folder / name
    if not path.is_file():
        return []
    with path.open(encoding='utf-8', newline='') as handle:
        return list(csv.DictReader(handle))


def write(folder, name, values, columns=None):
    columns = columns or COLUMNS[name]
    with (folder / name).open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(values)


def append(folder, name, values):
    """Add rows after the existing ones; earlier rows are never rewritten."""
    path = folder / name
    if not path.is_file() or not path.read_text(encoding='utf-8').strip():
        write(folder, name, values)
        return
    with path.open(encoding='utf-8', newline='') as handle:
        columns = next(csv.reader(handle))
    text = path.read_bytes()
    with path.open('a', encoding='utf-8', newline='') as handle:
        if text and not text.endswith(b'\n'):
            handle.write('\n')
        csv.DictWriter(handle, fieldnames=columns, extrasaction='ignore').writerows(values)


def moment(text):
    try:
        value = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        fail(f'{text!r} is not an ISO time with an offset.')
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def stamp(value):
    return value.astimezone(timezone.utc).replace(second=0, microsecond=0).isoformat()


def settings(folder):
    values = {row['key']: row['value'] for row in rows(folder, 'settings.csv')}
    try:
        return float(values.get('period_days') or 7), float(values.get('overlap_hours') or 0)
    except ValueError:
        fail('settings.csv needs numbers for period_days and overlap_hours.')


def pending(progress):
    return [row['unit'] for row in progress if row['status'] == 'pending']


def plan(folder):
    progress = rows(folder, 'progress.csv')
    if pending(progress):
        first = progress[0]
        print(f"Resuming run {first['run_at']}. Window {first['window_start']} to {first['window_end']}. "
              f"Pending: {', '.join(pending(progress))}. "
              + (f"Next: {pending(progress)[0]}. {CONTINUE}" if pending(progress) != ['digest'] else 'Next: run finish.'))
        return
    if progress and datetime.now(timezone.utc) - moment(progress[0]['run_at']) < timedelta(minutes=REST):
        print(f"Run {progress[0]['run_at']} finished less than {REST} minutes ago; no new run starts.")
        report(folder, progress)
        return
    companies = [row['company'] for row in rows(folder, 'watchlist.csv') if row.get('company')]
    if not companies:
        fail('watchlist.csv has no companies.')
    period_days, overlap_hours = settings(folder)
    now = datetime.now(timezone.utc)
    clean = [row for row in rows(folder, 'runs.csv') if not row.get('gaps')]
    start = (moment(clean[-1]['window_end']) - timedelta(hours=overlap_hours)) if clean else now - timedelta(days=period_days)
    run_at, window_start = stamp(now), stamp(start)
    units = companies + ['digest']
    write(folder, 'progress.csv', [{'run_at': run_at, 'window_start': window_start, 'window_end': run_at,
                                    'unit': unit, 'status': 'pending', 'new_events': '', 'note': ''} for unit in units])
    print(f'New run {run_at}. Window {window_start} to {run_at}. {len(companies)} companies pending. Next: {companies[0]}. '
          f'The window overlaps the last run on purpose: company skips events that are already recorded. {CONTINUE}')


def slug(text):
    words = re.findall(r'[a-z0-9]+', text.lower())[:6]
    return '-'.join(words) or 'event'


def company(folder, name, source):
    progress = rows(folder, 'progress.csv')
    unit = next((row for row in progress if row['unit'] == name), None)
    if unit is None or name == 'digest':
        fail(f'{name!r} is not a company of this run; run plan first, and use the name in watchlist.csv.')
    if unit['status'] != 'pending':
        fail(f'{name} is already {unit["status"]} in this run.')
    try:
        payload = json.loads(sys.stdin.read() if source == '-' else Path(source).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        fail(f'the events JSON cannot be read ({error}).')
    if type(payload) is not dict or type(payload.get('events', [])) is not list or type(payload.get('sources', [])) is not list:
        fail('give one object with an "events" list and a "sources" list.')
    run_at, first_day = unit['run_at'], unit['window_start'][:10]
    recorded = rows(folder, 'events.csv')
    known = {row['event_id'] for row in recorded} | {(row['company'], row['event_date'], row['source_url']) for row in recorded}
    added, old, repeated = [], 0, 0
    for event in payload.get('events', []):
        if type(event) is not dict or not str(event.get('event', '')).strip():
            fail('each event needs "event", "category", "event_date", "confidence", "source_url" and "publisher".')
        day = str(event.get('event_date', ''))
        if not DATE.match(day):
            fail(f'event_date {day!r} is not a date such as 2026-11-20.')
        if event.get('confidence') not in CONFIDENCE:
            fail('confidence is confirmed, reported or signal.')
        if day < first_day:
            old += 1
            continue
        event_id = f'{name}-{day}-{slug(str(event.get("slug") or event["event"]))}'
        key = (name, day, str(event.get('source_url', '')))
        if event_id in known or key in known:
            repeated += 1
            continue
        known |= {event_id, key}
        added.append({'event_id': event_id, 'company': name, 'event': event['event'], 'category': event.get('category', ''),
                      'event_date': day, 'confidence': event['confidence'], 'source_url': event.get('source_url', ''),
                      'publisher': event.get('publisher', ''), 'first_seen': run_at})
    checks = [{'run_at': run_at, 'company': name, 'source': str(item.get('source', '')),
               'status': 'ok' if item.get('status') == 'ok' else 'failed', 'note': str(item.get('note', ''))}
              for item in payload.get('sources', []) if type(item) is dict]
    append(folder, 'events.csv', added)
    append(folder, 'checks.csv', checks)
    read = any(check['status'] == 'ok' for check in checks)
    unit.update(status='done' if read else 'gap', new_events=str(len(added)), note='' if read else 'no source could be read')
    write(folder, 'progress.csv', progress)
    print(f'{name}: {unit["status"]}, {len(added)} new, {old} before the window, {repeated} already recorded. '
          + ('Events before the window or already recorded were reported by an earlier run: 0 new is a normal result. '
             if not added and (old or repeated) else '')
          + (f'Next: {pending(progress)[0]}. {CONTINUE}' if pending(progress) != ['digest'] else 'Next: run finish.'))


def finish(folder):
    progress = rows(folder, 'progress.csv')
    if not progress:
        fail('no run is planned; run plan first.')
    waiting = [unit for unit in pending(progress) if unit != 'digest']
    if waiting:
        fail('these companies are still pending: ' + ', '.join(waiting) + '. Do each one first.')
    first = progress[0]
    gaps = [row['unit'] for row in progress if row['status'] == 'gap']
    new = [row for row in rows(folder, 'events.csv') if row['first_seen'] == first['run_at']]
    if not any(row['run_at'] == first['run_at'] for row in rows(folder, 'runs.csv')):
        append(folder, 'runs.csv', [{'run_at': first['run_at'], 'window_start': first['window_start'],
                                     'window_end': first['window_end'], 'new_events': str(len(new)), 'gaps': ';'.join(gaps)}])
    for row in progress:
        if row['unit'] == 'digest':
            row.update(status='done', new_events=str(len(new)))
    write(folder, 'progress.csv', progress)
    report(folder, progress)


def report(folder, progress):
    first = progress[0]
    gaps = [row['unit'] for row in progress if row['status'] == 'gap']
    new = [row for row in rows(folder, 'events.csv') if row['first_seen'] == first['run_at']]
    print(f"Run {first['run_at']}, window {first['window_start']} to {first['window_end']}: "
          f"{len(new)} new events, {len(progress) - 1} companies checked.")
    for row in new:
        print(' | '.join((row['company'], row['event_date'], row['confidence'], row['event'], row['source_url'])))
    print('Gaps: ' + (', '.join(gaps) or 'none') + '.')
    print(REPLY)


def digest(folder):
    progress = rows(folder, 'progress.csv')
    if not progress or pending(progress):
        fail('no finished run to print; run plan, and do what it prints.')
    report(folder, progress)


def main(argv):
    if len(argv) < 2 or argv[0] not in ('plan', 'company', 'finish', 'digest') or (argv[0] == 'company') != (len(argv) == 4):
        fail('use "plan <folder>", "company <folder> <company> <events.json | ->", "finish <folder>" or "digest <folder>".')
    folder = Path(argv[1]).expanduser().resolve()
    if not (folder / 'watchlist.csv').is_file():
        fail(f'{folder} is not a watch folder (no watchlist.csv).')
    if argv[0] == 'plan':
        plan(folder)
    elif argv[0] == 'company':
        company(folder, argv[2], argv[3])
    elif argv[0] == 'finish':
        finish(folder)
    else:
        digest(folder)


if __name__ == '__main__':
    main(sys.argv[1:])
