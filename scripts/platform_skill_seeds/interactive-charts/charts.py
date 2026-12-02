#!/usr/bin/env python3
"""interactive-charts helper: turn a CSV into chart data, then package the chart page.

    python3 charts.py data <file.csv> pages/<slug> --title "..." [chart options]
    python3 charts.py check pages/<slug>
    python3 charts.py build pages/<slug>

Chart options (give one or more):
    --scatter X,Y[,GROUP]     2D points; GROUP splits the points into series
    --heatmap COL,COL,...     Pearson correlation of the named columns, pairwise complete,
                              with the pair counts; an undefined value stays empty
    --points3d X,Y,Z[,GROUP]  3D points
    --surface X,Y,Z           a surface over the grid of X and Y values

`data` writes pages/<slug>/data.json; `build` writes <slug>.page.json for file.show.
The standard library only; the helper reads the CSV and writes only that folder.
"""
import argparse
import csv
import json
import math
import sys
from pathlib import Path

ROW_LIMIT = 200_000
POINT_LIMIT = 5000
GRID_LIMIT = 120
SERIES_LIMIT = 6
PAGE_LIMIT = 4 * 1024 * 1024
SOURCE_LIMIT = 256 * 1024


CHARTS = ('scatter', 'heatmap', 'points3d', 'surface')


def fail(message):
    print(f'Not ready: {message}', file=sys.stderr)
    sys.exit(1)


def number(text):
    """A finite number, or None for a blank or non-numeric cell."""
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def read(path):
    try:
        with open(path, newline='', encoding='utf-8-sig') as stream:
            rows = csv.DictReader(stream)
            header = rows.fieldnames or []
            table = []
            for index, row in enumerate(rows):
                if index >= ROW_LIMIT:
                    fail(f'the CSV has more than {ROW_LIMIT} rows; sample or aggregate it first.')
                table.append(row)
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        fail(f'{path} cannot be read as CSV ({error}).')
    if len(set(header)) != len(header):
        fail('the CSV has duplicate column names.')
    return header, table


def columns(spec, header, sizes):
    names = [name.strip() for name in spec.split(',')]
    if len(names) not in sizes:
        fail(f'"{spec}" needs {" or ".join(map(str, sizes))} column names.')
    missing = [name for name in names if name not in header]
    if missing:
        fail(f'no column named {", ".join(missing)}; the columns are {", ".join(header)}.')
    return names


def series_of(table, names, group):
    """Points grouped into at most six series, with the counts of skipped and cut rows."""
    groups, skipped = {}, 0
    for row in table:
        values = [number(row[name]) for name in names]
        if None in values:
            skipped += 1
            continue
        key = row[group].strip() if group else 'all'
        groups.setdefault(key, []).append(values)
    if len(groups) > SERIES_LIMIT:
        fail(f'"{group}" has {len(groups)} groups; a chart shows at most {SERIES_LIMIT}.')
    series, cut = [], 0
    for label, points in groups.items():
        cut += max(0, len(points) - POINT_LIMIT)
        points = points[:POINT_LIMIT]
        series.append({'label': label, **{axis: [point[at] for point in points] for at, axis in enumerate('xyz'[:len(names)])}})
    return series, skipped, cut


def pearson(pairs):
    count = len(pairs)
    if count < 3:
        return None, count
    mx, my = sum(p[0] for p in pairs) / count, sum(p[1] for p in pairs) / count
    sx = sum((p[0] - mx) ** 2 for p in pairs)
    sy = sum((p[1] - my) ** 2 for p in pairs)
    if sx == 0 or sy == 0:
        return None, count
    return sum((p[0] - mx) * (p[1] - my) for p in pairs) / math.sqrt(sx * sy), count


def heatmap(table, names):
    values, counts = [], []
    for a in names:
        row_values, row_counts = [], []
        for b in names:
            pairs = [(number(row[a]), number(row[b])) for row in table]
            r, n = pearson([pair for pair in pairs if None not in pair])
            row_values.append(None if r is None else round(r, 6))
            row_counts.append(n)
        values.append(row_values)
        counts.append(row_counts)
    return {'rows': names, 'columns': names, 'values': values, 'counts': counts, 'method': 'Pearson, pairwise complete',
            'missing': 'Empty: fewer than 3 pairs, or a column with one value'}


def surface(table, names):
    cells, skipped = {}, 0
    for row in table:
        x, y, z = (number(row[name]) for name in names)
        if None in (x, y):
            skipped += 1
            continue
        if (x, y) in cells:
            fail(f'more than one row has {names[0]}={x:g}, {names[1]}={y:g}; aggregate the duplicates first.')
        cells[(x, y)] = z
    xs, ys = sorted({key[0] for key in cells}), sorted({key[1] for key in cells})
    if len(xs) > GRID_LIMIT or len(ys) > GRID_LIMIT:
        fail(f'the grid is {len(xs)} by {len(ys)}; a surface shows at most {GRID_LIMIT} by {GRID_LIMIT}. Bin it first.')
    grid = [[cells.get((x, y)) for x in xs] for y in ys]
    gaps = sum(value is None for line in grid for value in line)
    return {'x': xs, 'y': ys, 'z': grid, 'labels': names, 'gaps': gaps}, skipped


def make_data(arguments):
    header, table = read(arguments.csv)
    folder = Path(arguments.folder)
    folder.mkdir(parents=True, exist_ok=True)
    data = {'title': arguments.title, 'source': Path(arguments.csv).name, 'rows': len(table), 'notes': []}
    if arguments.purpose:
        data['purpose'] = arguments.purpose
    if arguments.scatter:
        names = columns(arguments.scatter, header, (2, 3))
        series, skipped, cut = series_of(table, names[:2], names[2] if len(names) == 3 else None)
        data['scatter'] = {'series': series, 'xLabel': names[0], 'yLabel': names[1]}
        data['notes'] += [f'Scatter: {skipped} rows without both values left out.'] * bool(skipped)
        data['notes'] += [f'Scatter: {cut} points past {POINT_LIMIT} a series left out.'] * bool(cut)
    if arguments.heatmap:
        names = [name.strip() for name in arguments.heatmap.split(',')]
        columns(arguments.heatmap, header, range(2, GRID_LIMIT + 1))
        data['heatmap'] = heatmap(table, names)
    if arguments.points3d:
        names = columns(arguments.points3d, header, (3, 4))
        series, skipped, cut = series_of(table, names[:3], names[3] if len(names) == 4 else None)
        data['points3d'] = {'series': series, 'xLabel': names[0], 'yLabel': names[1], 'zLabel': names[2]}
        data['notes'] += [f'3D points: {skipped} rows without all three values left out.'] * bool(skipped)
        data['notes'] += [f'3D points: {cut} points past {POINT_LIMIT} a series left out.'] * bool(cut)
    if arguments.surface:
        names = columns(arguments.surface, header, (3,))
        grid, skipped = surface(table, names)
        data['surface'] = grid
        data['notes'] += [f'Surface: {grid["gaps"]} grid cells have no value and show as gaps.'] * bool(grid['gaps'])
        data['notes'] += [f'Surface: {skipped} rows without both grid values left out.'] * bool(skipped)
    if not any(key in data for key in CHARTS):
        fail('give at least one of --scatter, --heatmap, --points3d or --surface.')
    (folder / 'data.json').write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    print(f'Wrote {folder / "data.json"}: {", ".join(key for key in CHARTS if key in data)}.')
    for note in data['notes']:
        print(note)


def load(folder):
    try:
        data = json.loads((folder / 'data.json').read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        fail(f'data.json cannot be read as JSON ({error}).')
    if type(data) is not dict or type(data.get('title')) is not str or not data['title'].strip():
        fail('data.json needs one object with a non-empty "title".')
    # A bar chart request once got a hand-written data.json and a page with no chart.
    if not any(isinstance(data.get(key), dict) for key in CHARTS):
        fail('data.json has no chart. This skill draws only scatter, heatmap, 3D points and surface charts, made '
             'with "charts.py data". For a bar, line or pie chart, use the dashboard skill.')
    return data


def build(folder):
    data = load(folder)
    try:
        source = (folder / 'page.tsx').read_text(encoding='utf-8')
    except OSError:
        fail('page.tsx is missing; copy the starter page into the folder first.')
    if len(source.encode('utf-8')) > SOURCE_LIMIT:
        fail(f'page.tsx is over {SOURCE_LIMIT // 1024} KiB.')
    package = {'page': 1, 'title': data['title'][:200], 'source': source, 'data': data}
    encoded = json.dumps(package, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(encoded) > PAGE_LIMIT:
        fail('the page data is over 4 MiB; show less data.')
    target = folder / f'{folder.name}.page.json'
    target.write_bytes(encoded)
    print(f'Wrote {target}. Show it with file.show.')


def main(argv):
    if argv[:1] == ['data']:
        parser = argparse.ArgumentParser(prog='charts.py data')
        parser.add_argument('csv')
        parser.add_argument('folder')
        parser.add_argument('--title', required=True)
        parser.add_argument('--purpose')
        for option in ('--scatter', '--heatmap', '--points3d', '--surface'):
            parser.add_argument(option)
        make_data(parser.parse_args(argv[1:]))
        return
    if len(argv) != 2 or argv[0] not in ('check', 'build'):
        fail('use "data <file.csv> <folder> ...", "check <folder>" or "build <folder>".')
    # "." has no name, so the package was written as .page.json and shown as JSON.
    folder = Path(argv[1]).resolve()
    if not folder.is_dir():
        fail(f'{folder} is not a folder.')
    if argv[0] == 'check':
        print(f'Ready: {load(folder)["title"]}.')
    else:
        build(folder)


if __name__ == '__main__':
    main(sys.argv[1:])
