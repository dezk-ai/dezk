#!/usr/bin/env python3
"""dashboard helper: check a page folder and write its page package.

    python3 page.py check pages/<slug>
    python3 page.py plan pages/<slug> <source> [<source> ...]
    python3 page.py build pages/<slug>
    python3 page.py shown pages/<slug>

A folder holds page.tsx and one data file. data.json is a snapshot, and dashboard.json
is the contract of a page that stays current. `build` writes <slug>.page.json for
file.show. A page gets only what it shows: the `sources` object, which says how each
source is read, stays out of the package.
`plan` writes data/progress.csv with one pending row for each source, then build and
show. When data/progress.csv exists, `build` refuses while a source is pending or no
CSV file in data/ has a row, and marks the build row done; `shown` marks show done. The standard library only; the helper reads
and writes only that folder.
"""
import csv
import json
import re
import sys
from pathlib import Path

PAGE_LIMIT = 4 * 1024 * 1024
SOURCE_LIMIT = 256 * 1024
CHANGES_SHOWN = 50
ISO_TIME = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}')
CONTRACT_PAGE = re.compile(r'\bdata\.(attention|freshness|changes)\b')
PAGE_READS = re.compile(r'(?<![\w.?])data\.([A-Za-z_]\w*)')
REQUIRED = ('title', 'purpose', 'updated', 'columns', 'rows', 'freshness', 'attention', 'changes', 'sources')


def fail(message):
    print(f'Not ready: {message}', file=sys.stderr)
    sys.exit(1)


def read(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        fail(f'{path.name} cannot be read as JSON ({error}).')


def checked_snapshot(data):
    if type(data) is not dict or type(data.get('title')) is not str or not data['title'].strip():
        fail('data.json needs one object with a non-empty "title".')
    # A date with no time shows as the day before in a time zone west of UTC.
    if type(data.get('asOf')) is not str or not ISO_TIME.match(data['asOf']):
        fail('data.json needs "asOf", the ISO time of its data, such as 2026-11-06T09:00:00-05:00.')
    return data


def checked_contract(state):
    if type(state) is not dict or sorted(set(REQUIRED) - set(state)):
        fail('dashboard.json needs ' + ', '.join(REQUIRED) + '.')
    columns, rows, freshness = state['columns'], state['rows'], state['freshness']
    if type(columns) is not list or not columns or any(
            type(c) is not dict or not {'key', 'label', 'source'} <= set(c) for c in columns):
        fail('each column needs key, label and source.')
    keys = [column['key'] for column in columns]
    if len(set(keys)) != len(keys) or 'id' in keys:
        fail('column keys must be unique and must not be "id".')
    unnamed = sorted({column['source'] for column in columns} - set(state['sources']))
    if unnamed:
        fail('name how each source is read in "sources": ' + ', '.join(unnamed) + '.')
    if type(rows) is not list or any(type(row) is not dict or type(row.get('id')) is not str for row in rows):
        fail('each row needs a string "id".')
    missing = [key for key in keys if type(freshness.get(key)) is not dict or 'asOf' not in freshness[key]
               or type(freshness[key].get('stale')) is not bool]
    if missing:
        fail('give each column a freshness entry with asOf and stale: ' + ', '.join(missing) + '.')
    return state


def read_fields(folder, data):
    """Refuse a page.tsx that reads a top-level field the data does not have."""
    try:
        source = (folder / 'page.tsx').read_text(encoding='utf-8')
    except OSError:
        return
    # The snapshot starter with a data.json that had no "items" built a page that broke on .map.
    absent = sorted(set(PAGE_READS.findall(source)) - set(data))
    if absent:
        fail('page.tsx reads ' + ', '.join('data.' + name for name in absent) + ', which the data file does not have. '
             'Add each field to the data file, or change page.tsx to read only the fields that the data file has.')


def load(folder):
    """The page data, and a line that describes it. A contract wins over a snapshot."""
    if (folder / 'dashboard.json').is_file():
        state = checked_contract(read(folder / 'dashboard.json'))
        data = {'title': state['title'], 'purpose': state['purpose'], 'updated': state['updated'],
                'columns': [{key: column[key] for key in ('key', 'label', 'source')} for column in state['columns']],
                'rows': state['rows'], 'freshness': state['freshness'], 'attention': state['attention'],
                'changes': state['changes'][:CHANGES_SHOWN]}
        read_fields(folder, data)
        return data, f'{len(state["rows"])} rows, {len(state["attention"])} need attention'
    # The kept-current starter reads the fields of dashboard.json; with data.json it showed a broken page.
    try:
        starter = CONTRACT_PAGE.search((folder / 'page.tsx').read_text(encoding='utf-8'))
    except OSError:
        starter = None
    if starter:
        fail('page.tsx reads data.' + starter.group(1) + ', which only dashboard.json has. '
             'For a snapshot, copy page.tsx from the bundle; for a page that stays current, write dashboard.json.')
    data = checked_snapshot(read(folder / 'data.json'))
    read_fields(folder, data)
    return data, f'snapshot of {data["asOf"]}'


def progress_rows(folder):
    path = folder / 'data' / 'progress.csv'
    if not path.is_file():
        return None
    with path.open(encoding='utf-8', newline='') as handle:
        return list(csv.DictReader(handle))


def mark(folder, rows, unit):
    for row in rows:
        if row.get('unit') == unit:
            row['status'] = 'done'
    with (folder / 'data' / 'progress.csv').open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=('unit', 'status', 'note'), extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def plan(folder, sources):
    rows = progress_rows(folder)
    if rows and any(row.get('status') == 'pending' and row.get('unit') not in ('build', 'show') for row in rows):
        print('Pending: ' + ', '.join(row['unit'] for row in rows if row.get('status') == 'pending') + '.')
        return
    if not sources or {'build', 'show'} & set(sources):
        fail('name each source, such as each company\'s earnings release; "build" and "show" are added for you.')
    (folder / 'data').mkdir(exist_ok=True)
    mark(folder, [{'unit': unit, 'status': 'pending', 'note': ''} for unit in [*sources, 'build', 'show']], None)
    print(f'Planned {len(sources)} sources. Next: {sources[0]}.')


def checked_sources(folder, rows):
    """A planned page is built only from its read sources: typed values and empty CSV files fail."""
    waiting = [row['unit'] for row in rows if row.get('status') == 'pending' and row.get('unit') not in ('build', 'show')]
    if waiting:
        fail('data/progress.csv has pending sources: ' + ', '.join(waiting) + '. Read each one into its CSV file first.')
    tables = [path for path in sorted((folder / 'data').glob('*.csv')) if path.name != 'progress.csv']
    if not any(len(path.read_text(encoding='utf-8').strip().splitlines()) > 1 for path in tables):
        fail('no CSV file in data/ has a row. Write the values of each source to its CSV file, then the data file from them.')


def build(folder):
    rows = progress_rows(folder)
    if rows is not None:
        checked_sources(folder, rows)
    data, line = load(folder)
    try:
        source = (folder / 'page.tsx').read_text(encoding='utf-8')
    except OSError:
        fail('page.tsx is missing; copy the starter page into the folder first.')
    if len(source.encode('utf-8')) > SOURCE_LIMIT:
        fail(f'page.tsx is over {SOURCE_LIMIT // 1024} KiB.')
    package = {'page': 1, 'title': str(data['title'])[:200], 'source': source, 'data': data}
    encoded = json.dumps(package, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(encoded) > PAGE_LIMIT:
        fail('the page data is over 4 MiB; show less data.')
    target = folder / f'{folder.name}.page.json'
    target.write_bytes(encoded)
    if rows is not None:
        mark(folder, rows, 'build')
    print(f'Wrote {target} ({line}). Show it with file.show, then run shown.')


def main(argv):
    if len(argv) < 2 or argv[0] not in ('check', 'plan', 'build', 'shown') or (argv[0] != 'plan') != (len(argv) == 2):
        fail('use "check <folder>", "plan <folder> <source>...", "build <folder>" or "shown <folder>".')
    # "." has no name, so the package was written as .page.json and shown as JSON.
    folder = Path(argv[1]).resolve()
    if not folder.is_dir():
        fail(f'{folder} is not a folder.')
    if argv[0] == 'check':
        print(f'Ready: {load(folder)[1]}.')
    elif argv[0] == 'plan':
        plan(folder, argv[2:])
    elif argv[0] == 'shown':
        rows = progress_rows(folder)
        if rows is None:
            fail('data/progress.csv is missing; plan the page first.')
        mark(folder, rows, 'show')
        print('Marked show done.')
    else:
        build(folder)


if __name__ == '__main__':
    main(sys.argv[1:])
