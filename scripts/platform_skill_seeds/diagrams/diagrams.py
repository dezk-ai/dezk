"""Lay out a flowchart, swimlane, org chart or timeline, and write it as SVG, PNG and an editable slide.

python3 diagrams.py setup [--pptx]
python3 diagrams.py grid picture.png --output grid.png   (a numbered grid, to read where each part is)
python3 diagrams.py --input spec.json --output folder/name [--pptx]
writes name.svg and name.png (and name.pptx), and prints what it wrote and any layout problems.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path
from xml.sax.saxutils import escape


THEMES = {
    'clean': {'accent': '1F4E79', 'soft': 'E8EEF5', 'text': '222222', 'muted': '5A6270', 'line': '8A94A3'},
    'classic': {'accent': '7A1F2B', 'soft': 'F4ECEC', 'text': '1E1E1E', 'muted': '5F5A58', 'line': '9A8F8C'},
    'modern': {'accent': '0F766E', 'soft': 'E6F4F2', 'text': '1F2933', 'muted': '52606D', 'line': '8696A0'},
    'warm': {'accent': 'B45309', 'soft': 'FDF3E7', 'text': '292524', 'muted': '6B5E55', 'line': 'A1938A'},
}
SHAPES = ('box', 'round', 'diamond', 'pill')
KINDS = ('flowchart', 'swimlane', 'org', 'timeline', 'labelled')
HOME = Path('/run/workspace/home')
PIC_W, PIC_H, COL_W, COL_GAP, MAX_CALLOUTS = 480.0, 600.0, 190.0, 40.0, 30
FONT = 'Liberation Sans'
FONT_FILES = ('/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf',
              '/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf',
              '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf')
SIZE, LINE, CHAR = 14, 18, 7.4      # font size, line height and average character width, in points
NODE_W, NODE_H, GAP_X, GAP_Y, PAD = 168, 60, 44, 56, 24
MAX_NODES, MAX_EDGES, MAX_LABEL = 80, 160, 120


def _text(value, limit, name, empty=False):
    if type(value) is not str or len(value) > limit or not (empty or value.strip()):
        raise ValueError(f'invalid {name}')
    return value.strip()


def checked(value):
    if type(value) is not dict or value.get('kind') not in KINDS:
        raise ValueError('kind must be ' + ', '.join(KINDS))
    allowed = {'kind', 'title', 'theme', 'direction', 'nodes', 'edges', 'lanes', 'events', 'image', 'labels'}
    if not set(value) <= allowed:
        raise ValueError('a diagram takes ' + ', '.join(sorted(allowed)))
    theme = value.get('theme', 'clean')
    if theme not in THEMES:
        raise ValueError('theme must be ' + ', '.join(THEMES))
    spec = {'kind': value['kind'], 'title': _text(value.get('title', ''), 200, 'title', empty=True),
            'theme': THEMES[theme], 'direction': value.get('direction', 'TB')}
    if spec['direction'] not in ('TB', 'LR'):
        raise ValueError('direction is TB (top to bottom) or LR (left to right)')
    if spec['kind'] == 'labelled':
        return _labelled_spec(value, spec)
    if spec['kind'] == 'timeline':
        events = value.get('events')
        if type(events) is not list or not 2 <= len(events) <= 30:
            raise ValueError('a timeline needs 2 to 30 events')
        spec['events'] = []
        for event in events:
            if type(event) is not dict or not {'date', 'label'} <= set(event) <= {'date', 'label', 'detail'}:
                raise ValueError('each event has a date, a label and an optional detail')
            spec['events'].append({'date': _text(event['date'], 40, 'date'), 'label': _text(event['label'], MAX_LABEL, 'label'),
                                   'detail': _text(event.get('detail', ''), 160, 'detail', empty=True)})
        return spec
    nodes, edges = value.get('nodes'), value.get('edges', [])
    if type(nodes) is not list or not 1 <= len(nodes) <= MAX_NODES:
        raise ValueError(f'a diagram needs 1 to {MAX_NODES} nodes')
    if type(edges) is not list or len(edges) > MAX_EDGES:
        raise ValueError(f'a diagram takes at most {MAX_EDGES} edges')
    lanes = value.get('lanes', [])
    if spec['kind'] == 'swimlane':
        if type(lanes) is not list or not 2 <= len(lanes) <= 8 or any(
                type(lane) is not dict or set(lane) != {'id', 'label'} for lane in lanes):
            raise ValueError('a swimlane needs 2 to 8 lanes, each with an id and a label')
        lanes = [{'id': _text(lane['id'], 40, 'lane id'), 'label': _text(lane['label'], 60, 'lane label')} for lane in lanes]
    lane_ids = {lane['id'] for lane in lanes}
    seen = {}
    for node in nodes:
        keys = {'id', 'label', 'shape', 'lane', 'note'}
        if type(node) is not dict or not {'id', 'label'} <= set(node) <= keys:
            raise ValueError('each node has an id and a label, and an optional shape, lane and note')
        node_id = _text(node['id'], 40, 'node id')
        if node_id in seen:
            raise ValueError(f'node id {node_id!r} is used twice')
        shape = node.get('shape', 'box')
        if shape not in SHAPES:
            raise ValueError('shape must be ' + ', '.join(SHAPES))
        lane = node.get('lane')
        if spec['kind'] == 'swimlane' and lane not in lane_ids:
            raise ValueError(f'node {node_id!r} needs a lane from the lanes list')
        seen[node_id] = {'id': node_id, 'label': _text(node['label'], MAX_LABEL, 'label'), 'shape': shape, 'lane': lane,
                         'note': _text(node.get('note', ''), 60, 'note', empty=True)}
    links = []
    for edge in edges:
        if type(edge) is not dict or not {'from', 'to'} <= set(edge) <= {'from', 'to', 'label'}:
            raise ValueError('each edge has from, to and an optional label')
        if edge['from'] not in seen or edge['to'] not in seen or edge['from'] == edge['to']:
            raise ValueError(f"edge {edge.get('from')!r} -> {edge.get('to')!r} must join two different nodes")
        links.append({'from': edge['from'], 'to': edge['to'], 'label': _text(edge.get('label', ''), 40, 'edge label', empty=True)})
    if spec['kind'] == 'org':
        parents = {}
        for link in links:
            if link['to'] in parents:
                raise ValueError(f"{link['to']!r} has two managers; an org chart is a tree")
            parents[link['to']] = link['from']
        roots = [n for n in seen if n not in parents]
        if len(roots) != 1:
            raise ValueError('an org chart needs exactly one person at the top')
        node = None
        for start in seen:  # Each chain upward reaches the top, so there is no loop.
            node, steps = start, 0
            while node in parents and steps <= len(seen):
                node, steps = parents[node], steps + 1
            if steps > len(seen):
                raise ValueError('an org chart cannot have a loop')
    spec.update(nodes=list(seen.values()), edges=links, lanes=lanes)
    return spec


def _wrap(text, width):
    """Lines of at most `width` points at the average character width."""
    per = max(4, int(width / CHAR))
    lines, line = [], ''
    for word in text.split():
        while len(word) > per:
            if line:
                lines.append(line)
                line = ''
            lines.append(word[:per - 1] + '-')
            word = word[per - 1:]
        if line and len(line) + 1 + len(word) > per:
            lines.append(line)
            line = word
        else:
            line = (line + ' ' + word).strip()
    if line:
        lines.append(line)
    return lines or ['']


def _sizes(node):
    inner = NODE_W - (36 if node['shape'] == 'diamond' else 20)
    lines = _wrap(node['label'], inner)
    height = max(NODE_H, len(lines) * LINE + (28 if node['shape'] != 'diamond' else 44) + (14 if node['note'] else 0))
    width = NODE_W if node['shape'] != 'diamond' else NODE_W + 24
    return width, height, lines


def _layers(nodes, edges):
    """Longest-path layers after a depth-first pass marks the edges that close a loop."""
    order = [node['id'] for node in nodes]
    out = {n: [] for n in order}
    for edge in edges:
        out[edge['from']].append(edge['to'])
    state, back = {}, set()

    def visit(node):
        state[node] = 1
        for nxt in out[node]:
            if state.get(nxt) == 1:
                back.add((node, nxt))
            elif nxt not in state:
                visit(nxt)
        state[node] = 2
    sys.setrecursionlimit(max(1000, 4 * len(order)))
    for node in order:
        if node not in state:
            visit(node)
    forward = [(e['from'], e['to']) for e in edges if (e['from'], e['to']) not in back]
    layer = {n: 0 for n in order}
    for _ in range(len(order)):
        changed = False
        for a, b in forward:
            if layer[b] < layer[a] + 1:
                layer[b], changed = layer[a] + 1, True
        if not changed:
            break
    return layer, back


def _order(layer, edges, nodes):
    """Nodes in each layer, ordered by the mean place of their neighbours (four sweeps)."""
    rows = {}
    for node in nodes:
        rows.setdefault(layer[node['id']], []).append(node['id'])
    neighbours = {node['id']: [] for node in nodes}
    for edge in edges:
        neighbours[edge['from']].append(edge['to'])
        neighbours[edge['to']].append(edge['from'])
    for sweep in range(4):
        keys = sorted(rows) if sweep % 2 == 0 else sorted(rows, reverse=True)
        place = {n: i for row in rows.values() for i, n in enumerate(row)}
        for key in keys[1:]:
            near = key - 1 if sweep % 2 == 0 else key + 1
            def score(n, place=place, near=near):
                linked = [place[m] for m in neighbours[n] if layer[m] == near]
                return sum(linked) / len(linked) if linked else place[n]
            rows[key].sort(key=score)
            place.update({n: i for i, n in enumerate(rows[key])})
    return rows


def _routes(edges, where, layer, back, across, bands):
    """Each line runs through the gaps between levels and along a channel that no box blocks.
    Coordinates are worked along the levels (main) and across them (cross), so one rule serves both directions."""
    def span(box):
        main = (box['x'], box['x'] + box['w']) if across else (box['y'], box['y'] + box['h'])
        cross = (box['y'], box['y'] + box['h']) if across else (box['x'], box['x'] + box['w'])
        return main, cross
    point = (lambda c, m: (m, c)) if across else (lambda c, m: (c, m))
    levels = {}
    for name, box in where.items():
        (m0, m1), _ = span(box)
        low, high = levels.get(layer[name], (m0, m1))
        levels[layer[name]] = (min(low, m0), max(high, m1))
    edge_of = max([c1 for box in where.values() for _, (c0, c1) in [span(box)]]
                  + [band['y'] + band['h'] if across else band['x'] + band['w'] for band in bands])
    gap = (GAP_X + 20 if across else GAP_Y) * 0.3

    def clear(c, m0, m1, skip):
        for name, box in where.items():
            if name in skip:
                continue
            (b0, b1), (k0, k1) = span(box)
            if k0 - 8 < c < k1 + 8 and b0 < max(m0, m1) and min(m0, m1) < b1:
                return False
        return True
    out, channels = [], 0
    for edge in edges:
        a, b = where[edge['from']], where[edge['to']]
        (a0, a1), (ac0, ac1) = span(a)
        (b0, b1), (bc0, bc1) = span(b)
        ca, cb = (ac0 + ac1) / 2, (bc0 + bc1) / 2
        la, lb = layer[edge['from']], layer[edge['to']]
        loop = (edge['from'], edge['to']) in back or lb <= la
        if not loop and lb == la + 1:
            middle = (levels[la][1] + levels[lb][0]) / 2
            route = [(ca, a1), (ca, middle), (cb, middle), (cb, b0)]
        else:
            after, before = levels[la][1] + gap, levels[lb][0] - gap
            target = cb if not loop else bc0 + (bc1 - bc0) * 0.75
            choices = [] if loop else [cb, ca, (ca + cb) / 2]
            channel = next((c for c in choices if clear(c, after, before, {edge['from'], edge['to']})), None)
            if channel is None:
                channels += 1
                channel = edge_of + 6 + 14 * channels
            route = [(ca, a1), (ca, after), (channel, after), (channel, before), (target, before), (target, b0)]
        points = [point(c, m) for c, m in route]
        out.append({'points': points, 'arrow': True, 'label': edge['label'], 'ends': (edge['from'], edge['to'])})
    return out


def layout(spec):
    """Boxes, lines and labels in points, with the problems that the member would see."""
    problems = []
    boxes, lines, bands, labels = [], [], [], []
    top = PAD + (34 if spec['title'] else 0) + (44 if spec['kind'] == 'swimlane' else 16 if spec['kind'] == 'flowchart' else 0)
    if spec['kind'] == 'timeline':
        events = spec['events']
        step = 150
        width = PAD * 2 + step * (len(events) - 1) + 140
        axis = top + 150
        lines.append({'points': [(PAD, axis), (width - PAD, axis)], 'arrow': True, 'label': ''})
        for i, event in enumerate(events):
            x = PAD + 70 + i * step
            above = i % 2 == 0
            text = _wrap(event['label'], 132)
            detail = _wrap(event['detail'], 132) if event['detail'] else []
            h = 22 + LINE * (len(text) + len(detail))
            y = axis - 24 - h if above else axis + 24
            boxes.append({'x': x - 68, 'y': y, 'w': 136, 'h': h, 'lines': text, 'detail': detail, 'shape': 'round',
                          'title': event['date'], 'kind': 'event'})
            lines.append({'points': [(x, axis), (x, y + (h if above else 0))], 'arrow': False, 'label': ''})
            if len(text) > 4:
                problems.append({'problem': 'a long label', 'node': event['label'][:40]})
        height = axis + 170
        return {'width': width, 'height': height, 'boxes': boxes, 'lines': lines, 'bands': bands, 'labels': labels,
                'problems': problems, 'top': top}
    nodes, edges = spec['nodes'], spec['edges']
    size = {node['id']: _sizes(node) for node in nodes}
    for node in nodes:
        if len(size[node['id']][2]) > 4:
            problems.append({'problem': 'a long label; shorten it', 'node': node['id']})
    across = spec['direction'] == 'LR' and spec['kind'] not in ('org', 'swimlane')  # lanes run down the page
    if spec['kind'] == 'org':
        children = {node['id']: [] for node in nodes}
        for edge in edges:
            children[edge['from']].append(edge['to'])
        root = next(n for n in children if all(n != e['to'] for e in edges))
        depth, x_of, cursor = {}, {}, [0.0]

        def place(node, d):
            depth[node] = d
            kids = children[node]
            if not kids:
                x_of[node] = cursor[0]
                cursor[0] += NODE_W + GAP_X
                return
            for kid in kids:
                place(kid, d + 1)
            x_of[node] = (x_of[kids[0]] + x_of[kids[-1]]) / 2
        place(root, 0)
        layer = depth
        row_h = max(size[n][1] for n in children) + GAP_Y
        position = {n: (PAD + x_of[n], top + depth[n] * row_h) for n in children}
        back = set()
    else:
        layer, back = _layers(nodes, edges)
        rows = _order(layer, edges, nodes)
        lane_of = {node['id']: node['lane'] for node in nodes}
        lane_index = {lane['id']: i for i, lane in enumerate(spec['lanes'])}
        position = {}
        if spec['kind'] == 'swimlane':
            # Steps that share a lane and a level sit side by side, and the lane widens to hold them.
            groups = {}
            for key, row in rows.items():
                for n in row:
                    groups.setdefault((key, lane_index[lane_of[n]]), []).append(n)
            width_of = {i: max([len(group) for (key, lane), group in groups.items() if lane == i] + [1])
                        * (NODE_W + GAP_X) + 30 for i in lane_index.values()}
            lane_x, at = {}, PAD
            for i in sorted(width_of):
                lane_x[i] = at
                at += width_of[i]
            thick = {key: max(size[n][1] for n in row) for key, row in rows.items()}
            offset, at = {}, 0.0
            for key in sorted(rows):
                offset[key] = at
                at += thick[key] + GAP_Y
            for (key, i), group in groups.items():
                total = sum(size[n][0] for n in group) + GAP_X * (len(group) - 1)
                along = lane_x[i] + (width_of[i] - total) / 2
                for n in group:
                    position[n] = (along, top + offset[key] + (thick[key] - size[n][1]) / 2)
                    along += size[n][0] + GAP_X
            span = max((position[n][1] + size[n][1] for n in position), default=top) + GAP_Y / 2
            for lane in spec['lanes']:
                i = lane_index[lane['id']]
                bands.append({'x': lane_x[i], 'y': top - 40, 'w': width_of[i], 'h': span - top + 40,
                              'label': lane['label'], 'shade': i % 2 == 0})
        else:
            thick = {key: max(size[n][0 if across else 1] for n in row) for key, row in rows.items()}
            offset, at = {}, 0.0
            for key in sorted(rows):
                offset[key] = at
                at += thick[key] + (GAP_X if across else GAP_Y) + (20 if across else 0)
            widest = max(sum(size[n][1 if across else 0] for n in row) + (len(row) - 1) * GAP_X for row in rows.values())
            for key, row in rows.items():
                total = sum(size[n][1 if across else 0] for n in row) + (len(row) - 1) * GAP_X
                along = PAD + (widest - total) / 2
                for n in row:
                    w, h, _ = size[n]
                    if across:
                        position[n] = (PAD + offset[key] + (thick[key] - w) / 2, top + along)
                        along += h + GAP_X
                    else:
                        position[n] = (along, top + offset[key] + (thick[key] - h) / 2)
                        along += w + GAP_X
    for node in nodes:
        x, y = position[node['id']]
        w, h, text = size[node['id']]
        boxes.append({'id': node['id'], 'x': x, 'y': y, 'w': w, 'h': h, 'lines': text, 'shape': node['shape'],
                      'note': node['note'], 'kind': 'node'})
    where = {box['id']: box for box in boxes}
    if spec['kind'] == 'org':
        for edge in edges:
            a, b = where[edge['from']], where[edge['to']]
            start, end = (a['x'] + a['w'] / 2, a['y'] + a['h']), (b['x'] + b['w'] / 2, b['y'])
            middle = start[1] + GAP_Y / 2
            lines.append({'points': [start, (start[0], middle), (end[0], middle), end], 'arrow': False,
                          'label': edge['label'], 'ends': (edge['from'], edge['to'])})
    else:
        lines += _routes(edges, where, layer, back, across, bands)
    for i, one in enumerate(boxes):
        for other in boxes[i + 1:]:
            if (one['x'] < other['x'] + other['w'] and other['x'] < one['x'] + one['w']
                    and one['y'] < other['y'] + other['h'] and other['y'] < one['y'] + one['h']):
                problems.append({'problem': 'two boxes overlap', 'nodes': [one.get('id'), other.get('id')]})
    for line in lines:
        for (x1, y1), (x2, y2) in zip(line['points'], line['points'][1:], strict=False):
            for box in boxes:
                if box.get('id') in line.get('ends', ()):
                    continue
                left, top_edge, right_edge, low_edge = box['x'] + 2, box['y'] + 2, box['x'] + box['w'] - 2, box['y'] + box['h'] - 2
                if (min(x1, x2) < right_edge and max(x1, x2) > left and min(y1, y2) < low_edge and max(y1, y2) > top_edge):
                    problems.append({'problem': 'a line runs through a box', 'line': list(line['ends']), 'box': box['id']})
    # A label is centred on its segment, so the canvas holds its whole width too.
    reach = [((a[0] + b[0]) / 2 + len(line['label']) * CHAR * 0.45 + 6)
             for line in lines if line['label'] for a, b in [_label_segment(line['points'])]]
    right = max([box['x'] + box['w'] for box in boxes] + [band['x'] + band['w'] for band in bands]
                + [p[0] for line in lines for p in line['points']] + reach) + PAD
    bottom = max([box['y'] + box['h'] for box in boxes] + [band['y'] + band['h'] for band in bands]
                 + [p[1] for line in lines for p in line['points']]) + PAD
    if right > 2400 or bottom > 2400:
        problems.append({'problem': 'the diagram is very large; split it into two, or use fewer steps'})
    return {'width': right, 'height': bottom, 'boxes': boxes, 'lines': lines, 'bands': bands, 'labels': labels,
            'problems': problems, 'top': top}


def _label_segment(points):
    """Where a line's label sits: the channel of a routed line, or the crossing of an elbow."""
    return (points[2], points[3]) if len(points) == 6 else (points[1], points[2])


def _diamond(box):
    x, y, w, h = box['x'], box['y'], box['w'], box['h']
    return [(x + w / 2, y), (x + w, y + h / 2), (x + w / 2, y + h), (x, y + h / 2)]


def svg(spec, drawn):
    theme = spec['theme']
    c = lambda key: '#' + theme[key]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{drawn["width"]:.0f}" height="{drawn["height"]:.0f}" '
           f'viewBox="0 0 {drawn["width"]:.0f} {drawn["height"]:.0f}" font-family="{FONT}, Arial, sans-serif" font-size="{SIZE}">',
           '<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto">'
           f'<path d="M0,0 L10,5 L0,10 z" fill="{c("line")}"/></marker></defs>',
           '<rect width="100%" height="100%" fill="#FFFFFF"/>']
    if spec['title']:
        out.append(f'<text x="{PAD}" y="{PAD + 16}" font-size="20" font-weight="bold" fill="{c("accent")}">{escape(spec["title"])}</text>')
    for band in drawn['bands']:
        fill = c('soft') if band['shade'] else '#FFFFFF'
        out.append(f'<rect x="{band["x"]:.1f}" y="{band["y"]:.1f}" width="{band["w"]:.1f}" height="{band["h"]:.1f}" '
                   f'fill="{fill}" stroke="{c("line")}" stroke-width="0.6"/>')
        out.append(f'<text x="{band["x"] + band["w"] / 2:.1f}" y="{band["y"] + 24:.1f}" text-anchor="middle" font-weight="bold" '
                   f'fill="{c("muted")}">{escape(band["label"])}</text>')
    for line in drawn['lines']:
        points = ' '.join(f'{x:.1f},{y:.1f}' for x, y in line['points'])
        marker = ' marker-end="url(#arrow)"' if line['arrow'] else ''
        out.append(f'<polyline points="{points}" fill="none" stroke="{c("line")}" stroke-width="1.6"{marker}/>')
        if line['label']:
            (x1, y1), (x2, y2) = _label_segment(line['points'])
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            width = len(line['label']) * CHAR * 0.86 + 10
            out.append(f'<rect x="{mx - width / 2:.1f}" y="{my - 10:.1f}" width="{width:.1f}" height="18" fill="#FFFFFF"/>')
            out.append(f'<text x="{mx:.1f}" y="{my + 4:.1f}" text-anchor="middle" font-size="12" fill="{c("muted")}">{escape(line["label"])}</text>')
    for box in drawn['boxes']:
        x, y, w, h = box['x'], box['y'], box['w'], box['h']
        fill, stroke, ink = (c('accent'), c('accent'), '#FFFFFF') if box['shape'] == 'pill' else (c('soft'), c('accent'), c('text'))
        if box['shape'] == 'diamond':
            points = ' '.join(f'{px:.1f},{py:.1f}' for px, py in _diamond(box))
            out.append(f'<polygon points="{points}" fill="#FFFFFF" stroke="{stroke}" stroke-width="1.6"/>')
        else:
            radius = {'box': 4, 'round': 12, 'pill': h / 2}[box['shape']]
            out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{radius:.1f}" fill="{fill}" '
                       f'stroke="{stroke}" stroke-width="1.4"/>')
        text = ([box['title']] if box.get('title') else []) + box['lines'] + box.get('detail', [])
        start = y + h / 2 - (len(text) - 1) * LINE / 2 + 5 - (7 if box.get('note') else 0)
        for i, line in enumerate(text):
            bold = ' font-weight="bold"' if box.get('title') and i == 0 else ''
            colour = c('muted') if i >= len(text) - len(box.get('detail', [])) and box.get('detail') else ink
            out.append(f'<text x="{x + w / 2:.1f}" y="{start + i * LINE:.1f}" text-anchor="middle" fill="{colour}"{bold}>{escape(line)}</text>')
        if box.get('note'):
            out.append(f'<text x="{x + w / 2:.1f}" y="{y + h - 9:.1f}" text-anchor="middle" font-size="11" fill="{c("muted")}">{escape(box["note"])}</text>')
    for label in drawn['labels']:
        out.append(f'<text x="{label["x"]:.1f}" y="{label["y"]:.1f}" text-anchor="middle" font-size="12" font-weight="bold" '
                   f'fill="{c("accent")}">{escape(label["text"])}</text>')
    out.append('</svg>')
    return '\n'.join(out)


def png(spec, drawn, path, scale=2):
    """The same drawing as a PNG, drawn with Pillow, for Word, PDF and vision_analyze."""
    from PIL import Image, ImageDraw, ImageFont
    theme = spec['theme']
    rgb = lambda key: tuple(int(theme[key][i:i + 2], 16) for i in (0, 2, 4))
    font_file = next((f for f in FONT_FILES if os.path.exists(f)), None)
    font = (lambda size, bold=False: ImageFont.truetype(font_file.replace('Regular', 'Bold') if bold and 'Liberation' in font_file
                                                         else font_file, int(size * scale))) if font_file else (lambda *a, **k: ImageFont.load_default())
    image = Image.new('RGB', (int(drawn['width'] * scale), int(drawn['height'] * scale)), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    s = lambda v: v * scale
    if spec['title']:
        draw.text((s(PAD), s(PAD)), spec['title'], font=font(20, True), fill=rgb('accent'))
    for band in drawn['bands']:
        draw.rectangle([s(band['x']), s(band['y']), s(band['x'] + band['w']), s(band['y'] + band['h'])],
                       fill=rgb('soft') if band['shade'] else (255, 255, 255), outline=rgb('line'), width=1)
        draw.text((s(band['x'] + band['w'] / 2), s(band['y'] + 18)), band['label'], font=font(SIZE, True), fill=rgb('muted'), anchor='mm')
    for line in drawn['lines']:
        points = [(s(x), s(y)) for x, y in line['points']]
        draw.line(points, fill=rgb('line'), width=int(1.6 * scale), joint='curve')
        if line['arrow']:
            (x1, y1), (x2, y2) = points[-2], points[-1]
            dx, dy = x2 - x1, y2 - y1
            length = max(1e-6, (dx * dx + dy * dy) ** 0.5)
            ux, uy = dx / length, dy / length
            a = s(8)
            draw.polygon([(x2, y2), (x2 - a * ux + a * 0.5 * uy, y2 - a * uy - a * 0.5 * ux),
                          (x2 - a * ux - a * 0.5 * uy, y2 - a * uy + a * 0.5 * ux)], fill=rgb('line'))
        if line['label']:
            (x1, y1), (x2, y2) = _label_segment(line['points'])
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            box = draw.textbbox((s(mx), s(my)), line['label'], font=font(12), anchor='mm')
            draw.rectangle([box[0] - s(4), box[1] - s(2), box[2] + s(4), box[3] + s(2)], fill=(255, 255, 255))
            draw.text((s(mx), s(my)), line['label'], font=font(12), fill=rgb('muted'), anchor='mm')
    for box in drawn['boxes']:
        x, y, w, h = box['x'], box['y'], box['w'], box['h']
        pill = box['shape'] == 'pill'
        if box['shape'] == 'diamond':
            draw.polygon([(s(px), s(py)) for px, py in _diamond(box)], fill=(255, 255, 255), outline=rgb('accent'), width=int(1.6 * scale))
        else:
            radius = {'box': 4, 'round': 12, 'pill': h / 2}[box['shape']]
            draw.rounded_rectangle([s(x), s(y), s(x + w), s(y + h)], radius=s(radius), fill=rgb('accent') if pill else rgb('soft'),
                                   outline=rgb('accent'), width=int(1.4 * scale))
        text = ([box['title']] if box.get('title') else []) + box['lines'] + box.get('detail', [])
        start = y + h / 2 - (len(text) - 1) * LINE / 2 - (7 if box.get('note') else 0)
        for i, line in enumerate(text):
            detail = box.get('detail') and i >= len(text) - len(box['detail'])
            colour = (255, 255, 255) if pill else rgb('muted') if detail else rgb('text')
            draw.text((s(x + w / 2), s(start + i * LINE)), line, font=font(SIZE, bool(box.get('title')) and i == 0),
                      fill=colour, anchor='mm')
            if draw.textlength(line, font=font(SIZE)) > s(w - 8) and box['shape'] != 'diamond':
                drawn['problems'].append({'problem': 'a label is wider than its box', 'text': line[:40]})
        if box.get('note'):
            draw.text((s(x + w / 2), s(y + h - 12)), box['note'], font=font(11), fill=rgb('muted'), anchor='mm')
    for label in drawn['labels']:
        draw.text((s(label['x']), s(label['y'] - 4)), label['text'], font=font(12, True), fill=rgb('accent'), anchor='mm')
    image.save(path, optimize=True)


def pptx(spec, drawn, path):
    """An editable slide: each box is a shape and each line a connector, so the member can change it."""
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
    from pptx.util import Emu, Pt
    theme = spec['theme']
    rgb = lambda key: RGBColor.from_string(theme[key])
    deck = Presentation()
    ratio = drawn['width'] / drawn['height']
    deck.slide_width = Emu(12192000)
    deck.slide_height = Emu(int(min(12192000 / ratio, 12192000)))
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    k = min(deck.slide_width / drawn['width'], deck.slide_height / drawn['height'])
    e = lambda v: Emu(int(v * k))
    if spec['title']:
        frame = slide.shapes.add_textbox(e(PAD), e(PAD - 6), e(drawn['width'] - 2 * PAD), e(30)).text_frame
        run = frame.paragraphs[0].add_run()
        run.text, run.font.size, run.font.bold, run.font.color.rgb, run.font.name = spec['title'], Pt(18), True, rgb('accent'), FONT
    for band in drawn['bands']:
        shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, e(band['x']), e(band['y']), e(band['w']), e(band['h']))
        shape.fill.solid()
        shape.fill.fore_color.rgb = rgb('soft') if band['shade'] else RGBColor(255, 255, 255)
        shape.line.color.rgb = rgb('line')
        frame = shape.text_frame
        frame.vertical_anchor = 1  # top
        run = frame.paragraphs[0].add_run()
        run.text, run.font.size, run.font.bold, run.font.color.rgb, run.font.name = band['label'], Pt(12), True, rgb('muted'), FONT
    kinds = {'box': MSO_SHAPE.RECTANGLE, 'round': MSO_SHAPE.ROUNDED_RECTANGLE, 'pill': MSO_SHAPE.ROUNDED_RECTANGLE,
             'diamond': MSO_SHAPE.DIAMOND}
    for line in drawn['lines']:
        for (x1, y1), (x2, y2) in zip(line['points'], line['points'][1:], strict=False):
            connector = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, e(x1), e(y1), e(x2), e(y2))
            connector.line.color.rgb, connector.line.width = rgb('line'), Pt(1.25)
        if line['arrow']:
            tail = connector.line._get_or_add_ln()
            from pptx.oxml.ns import qn
            from lxml import etree
            end = etree.SubElement(tail, qn('a:tailEnd'))
            end.set('type', 'triangle')
        if line['label']:
            (x1, y1), (x2, y2) = _label_segment(line['points'])
            frame = slide.shapes.add_textbox(e((x1 + x2) / 2 - 60), e((y1 + y2) / 2 - 10), e(120), e(20)).text_frame
            run = frame.paragraphs[0].add_run()
            run.text, run.font.size, run.font.color.rgb, run.font.name = line['label'], Pt(10), rgb('muted'), FONT
            frame.paragraphs[0].alignment = 2  # centre
    for box in drawn['boxes']:
        shape = slide.shapes.add_shape(kinds[box['shape']], e(box['x']), e(box['y']), e(box['w']), e(box['h']))
        shape.fill.solid()
        shape.fill.fore_color.rgb = rgb('accent') if box['shape'] == 'pill' else (
            RGBColor(255, 255, 255) if box['shape'] == 'diamond' else rgb('soft'))
        shape.line.color.rgb = rgb('accent')
        frame = shape.text_frame
        frame.word_wrap = True
        text = ([box['title']] if box.get('title') else []) + [' '.join(box['lines'])] + (
            [' '.join(box['detail'])] if box.get('detail') else []) + ([box['note']] if box.get('note') else [])
        for i, value in enumerate(text):
            paragraph = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
            paragraph.alignment = 2
            run = paragraph.add_run()
            run.text, run.font.size, run.font.name = value, Pt(11 if i else 12), FONT
            run.font.bold = bool(box.get('title')) and i == 0
            run.font.color.rgb = RGBColor(255, 255, 255) if box['shape'] == 'pill' else rgb('text')
    deck.save(path)
    return len(deck.slides)


def _labelled_spec(value, spec):
    """A picture and the labels that point at its parts, each at a fraction of its width and height."""
    found = Path(_text(value.get('image', ''), 500, 'image'))
    if not found.is_absolute():
        found = HOME / found
    try:
        found = found.resolve(strict=True)
    except OSError:
        raise ValueError(f"picture not found: {value.get('image')}") from None
    if (HOME.exists() and HOME.resolve() not in found.parents) or not found.is_file() or found.stat().st_size > 10 * 1024 * 1024:
        raise ValueError('the picture must be a file of at most 10 MiB in your workspace home')
    if found.suffix.lower() not in ('.png', '.jpg', '.jpeg', '.svg'):
        raise ValueError('the picture must be PNG, JPEG or SVG')
    labels = value.get('labels')
    if type(labels) is not list or not 1 <= len(labels) <= MAX_CALLOUTS:
        raise ValueError(f'a labelled picture needs 1 to {MAX_CALLOUTS} labels')
    spec['image'], spec['labels'] = str(found), []
    # Haiku once drew a cell with its names written into the SVG, then moved each
    # name by hand and spent the turn's four vision_analyze pictures on it. Words belong in labels.
    spec['worded'] = found.suffix.lower() == '.svg' and re.search(rb'<text[\s>]', found.read_bytes()) is not None
    for label in labels:
        if type(label) is not dict or not {'text', 'x', 'y'} <= set(label) <= {'text', 'x', 'y', 'side'}:
            raise ValueError('each label has text, x and y, and an optional side')
        for axis in ('x', 'y'):
            if type(label[axis]) not in (int, float) or not 0 <= label[axis] <= 1:
                raise ValueError('x and y are fractions of the picture, from 0 (left or top) to 1 (right or bottom)')
        if label.get('side', 'auto') not in ('auto', 'left', 'right'):
            raise ValueError('side is left or right')
        spec['labels'].append({'text': _text(label['text'], 60, 'label'), 'x': float(label['x']), 'y': float(label['y']),
                               'side': label.get('side', 'auto')})
    return spec


def _picture(path):
    """The picture as an RGB image; an SVG is printed by LibreOffice and rendered by pypdfium2."""
    from PIL import Image
    if not path.lower().endswith('.svg'):
        image = Image.open(path)
        image.load()
        return image.convert('RGBA').convert('RGB') if image.mode in ('P', 'LA', 'RGBA') else image.convert('RGB')
    import shutil
    import subprocess
    import tempfile
    office = shutil.which('soffice') or shutil.which('libreoffice')
    if office is None:
        raise ValueError('an SVG picture needs LibreOffice (soffice); give a PNG instead')
    import pypdfium2
    with tempfile.TemporaryDirectory() as folder:
        done = subprocess.run([office, f'-env:UserInstallation=file://{folder}/profile', '--headless', '--norestore',
                               '--convert-to', 'pdf', '--outdir', folder, path], capture_output=True, text=True, timeout=120)
        pdf = Path(folder) / (Path(path).stem + '.pdf')
        if done.returncode != 0 or not pdf.is_file():
            raise ValueError('LibreOffice could not render the SVG picture')
        document = pypdfium2.PdfDocument(str(pdf))
        page = document[0]
        width, _ = page.get_size()
        image = page.render(scale=1200 / max(width, 1)).to_pil().convert('RGB')
        page.close()
        document.close()
    # LibreOffice prints the SVG on a page; keep only what was drawn.
    from PIL import ImageChops
    box = ImageChops.difference(image, Image.new('RGB', image.size, (255, 255, 255))).getbbox()
    return image.crop(box) if box else image


def _labelled_layout(spec, picture):
    """Labels in a column on each side, in the order of their targets, with leader lines that do not cross."""
    width, height = picture.size
    scale = min(PIC_W / width, PIC_H / height)
    pw, ph = width * scale, height * scale
    top = PAD + (34 if spec['title'] else 0) + 10
    px = PAD + COL_W + COL_GAP
    problems, placed = [], []
    if spec.get('worded'):
        problems.append({'problem': 'the SVG picture has its own words; if you drew it, draw it again with no '
                                    'text, and give every name as a label'})
    sides = {'left': [], 'right': []}
    for label in spec['labels']:
        side = label['side'] if label['side'] != 'auto' else ('left' if label['x'] < 0.5 else 'right')
        sides[side].append(label)
    for side, items in sides.items():
        items.sort(key=lambda item: item['y'])
        boxes = []
        for item in items:
            lines = _wrap(item['text'], COL_W - 8)
            h = len(lines) * LINE
            want = top + item['y'] * ph - h / 2
            y = max(want, boxes[-1]['y'] + boxes[-1]['h'] + 8) if boxes else want
            boxes.append({'item': item, 'lines': lines, 'y': y, 'h': h})
        floor = top + ph + 24
        for i in range(len(boxes) - 1, -1, -1):  # Push back up a column that runs past the picture.
            limit = floor if i == len(boxes) - 1 else boxes[i + 1]['y'] - 8
            if boxes[i]['y'] + boxes[i]['h'] > limit:
                boxes[i]['y'] = limit - boxes[i]['h']
        if boxes and boxes[0]['y'] < top - 24:
            problems.append({'problem': f'too many labels on the {side}; move some to the other side', 'side': side})
        for box in boxes:
            item = box['item']
            tx, ty = px + item['x'] * pw, top + item['y'] * ph
            middle = box['y'] + box['h'] / 2
            if side == 'left':
                edge, elbow = PAD + COL_W + 4, px - 6
            else:
                edge, elbow = px + pw + COL_GAP - 4, px + pw + 6
            placed.append({'side': side, 'lines': box['lines'], 'x': PAD if side == 'left' else px + pw + COL_GAP,
                           'y': box['y'], 'h': box['h'], 'points': [(edge, middle), (elbow, middle), (tx, ty)],
                           'target': (tx, ty)})
    for i, one in enumerate(placed):  # A leader that crosses another one points the reader at the wrong part.
        for other in placed[i + 1:]:
            if _crosses(one['points'][1:], other['points'][1:]):
                problems.append({'problem': 'two leader lines cross; check the x and y of these labels',
                                 'labels': [' '.join(one['lines']), ' '.join(other['lines'])]})
    bottom = max([top + ph] + [item['y'] + item['h'] for item in placed]) + PAD
    return {'width': px + pw + COL_GAP + COL_W + PAD, 'height': bottom, 'picture': (px, top, pw, ph),
            'labels': placed, 'problems': problems}


def _crosses(a, b):
    def turn(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    (p1, p2), (p3, p4) = a, b
    d1, d2, d3, d4 = turn(p3, p4, p1), turn(p3, p4, p2), turn(p1, p2, p3), turn(p1, p2, p4)
    return d1 * d2 < 0 and d3 * d4 < 0


def _labelled_files(spec, targets, slide):
    import base64
    import io
    picture = _picture(spec['image'])
    drawn = _labelled_layout(spec, picture)
    theme = spec['theme']
    c = lambda key: '#' + theme[key]
    px, py, pw, ph = drawn['picture']
    embedded = picture.copy()
    embedded.thumbnail((1000, 1000))
    data = io.BytesIO()
    embedded.save(data, 'PNG', optimize=True)
    url = 'data:image/png;base64,' + base64.b64encode(data.getvalue()).decode()
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{drawn["width"]:.0f}" height="{drawn["height"]:.0f}" '
           f'font-family="{FONT}, Arial, sans-serif" font-size="13"><rect width="100%" height="100%" fill="#FFFFFF"/>']
    if spec['title']:
        out.append(f'<text x="{PAD}" y="{PAD + 16}" font-size="20" font-weight="bold" fill="{c("accent")}">{escape(spec["title"])}</text>')
    out.append(f'<image href="{url}" x="{px:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph:.1f}"/>')
    for label in drawn['labels']:
        points = ' '.join(f'{x:.1f},{y:.1f}' for x, y in label['points'])
        out.append(f'<polyline points="{points}" fill="none" stroke="{c("text")}" stroke-width="1"/>')
        out.append(f'<circle cx="{label["target"][0]:.1f}" cy="{label["target"][1]:.1f}" r="3" fill="{c("accent")}"/>')
        anchor, x = ('end', label['x'] + COL_W) if label['side'] == 'left' else ('start', label['x'])
        for i, line in enumerate(label['lines']):
            out.append(f'<text x="{x:.1f}" y="{label["y"] + 13 + i * LINE:.1f}" text-anchor="{anchor}" font-weight="bold" '
                       f'fill="{c("text")}">{escape(line)}</text>')
    out.append('</svg>')
    targets[0].write_text('\n'.join(out), encoding='utf-8')
    from PIL import Image, ImageDraw, ImageFont
    scale = 2
    s = lambda v: v * scale
    rgb = lambda key: tuple(int(theme[key][i:i + 2], 16) for i in (0, 2, 4))
    font_file = next((f for f in FONT_FILES if os.path.exists(f)), None)
    bold = font_file.replace('Regular', 'Bold') if font_file and 'Liberation' in font_file else font_file
    font = (lambda size, heavy=False: ImageFont.truetype(bold if heavy else font_file, int(size * scale))) if font_file \
        else (lambda *a, **k: ImageFont.load_default())
    image = Image.new('RGB', (int(s(drawn['width'])), int(s(drawn['height']))), (255, 255, 255))
    image.paste(picture.resize((int(s(pw)), int(s(ph)))), (int(s(px)), int(s(py))))
    draw = ImageDraw.Draw(image)
    if spec['title']:
        draw.text((s(PAD), s(PAD)), spec['title'], font=font(20, True), fill=rgb('accent'))
    for label in drawn['labels']:
        draw.line([(s(x), s(y)) for x, y in label['points']], fill=rgb('text'), width=scale)
        tx, ty = label['target']
        draw.ellipse([s(tx - 3), s(ty - 3), s(tx + 3), s(ty + 3)], fill=rgb('accent'))
        for i, line in enumerate(label['lines']):
            y = s(label['y'] + 7 + i * LINE)
            if label['side'] == 'left':
                draw.text((s(label['x'] + COL_W), y), line, font=font(13, True), fill=rgb('text'), anchor='rm')
            else:
                draw.text((s(label['x']), y), line, font=font(13, True), fill=rgb('text'), anchor='lm')
    image.save(targets[1], optimize=True)
    if slide:
        from pptx import Presentation
        from pptx.dml.color import RGBColor
        from pptx.enum.shapes import MSO_CONNECTOR
        from pptx.util import Emu, Pt
        deck = Presentation()
        deck.slide_width = Emu(12192000)
        deck.slide_height = Emu(int(12192000 * drawn['height'] / drawn['width']))
        sheet = deck.slides.add_slide(deck.slide_layouts[6])
        k = deck.slide_width / drawn['width']
        e = lambda v: Emu(int(v * k))
        sheet.shapes.add_picture(io.BytesIO(data.getvalue()), e(px), e(py), e(pw), e(ph))
        for label in drawn['labels']:
            for (x1, y1), (x2, y2) in zip(label['points'], label['points'][1:], strict=False):
                line = sheet.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, e(x1), e(y1), e(x2), e(y2))
                line.line.color.rgb, line.line.width = RGBColor.from_string(theme['text']), Pt(0.75)
            frame = sheet.shapes.add_textbox(e(label['x']), e(label['y'] - 4), e(COL_W), e(label['h'] + 8)).text_frame
            frame.word_wrap = True
            run = frame.paragraphs[0].add_run()
            run.text, run.font.size, run.font.bold, run.font.name = ' '.join(label['lines']), Pt(10), True, FONT
            frame.paragraphs[0].alignment = 3 if label['side'] == 'left' else 1
        if spec['title']:
            run = sheet.shapes.add_textbox(e(PAD), e(PAD - 6), e(drawn['width'] - 2 * PAD), e(30)).text_frame.paragraphs[0].add_run()
            run.text, run.font.size, run.font.bold, run.font.name = spec['title'], Pt(18), True, FONT
            run.font.color.rgb = RGBColor.from_string(theme['accent'])
        deck.save(targets[2])
    return drawn


def grid(source, output):
    """The picture with a numbered grid of tenths over it, so a model can read where each part is."""
    from PIL import Image, ImageDraw, ImageFont
    picture = _picture(str(source))
    picture.thumbnail((960, 960))
    margin = 30
    image = Image.new('RGB', (picture.width + 2 * margin, picture.height + 2 * margin), (255, 255, 255))
    image.paste(picture, (margin, margin))
    draw = ImageDraw.Draw(image, 'RGBA')
    font_file = next((f for f in FONT_FILES if os.path.exists(f)), None)
    font = ImageFont.truetype(font_file, 13) if font_file else ImageFont.load_default()
    for step in range(11):
        x = margin + picture.width * step / 10
        y = margin + picture.height * step / 10
        draw.line([(x, margin), (x, margin + picture.height)], fill=(220, 30, 30, 110), width=1)
        draw.line([(margin, y), (margin + picture.width, y)], fill=(220, 30, 30, 110), width=1)
        draw.text((x, margin / 2), f'{step / 10:.1f}', font=font, fill=(200, 20, 20), anchor='mm')
        draw.text((margin / 2, y), f'{step / 10:.1f}', font=font, fill=(200, 20, 20), anchor='mm')
    output = Path(output)
    if output.exists():
        raise FileExistsError(f'{output} exists; choose a new name')
    output.parent.mkdir(parents=True, exist_ok=True)  # The agent's Diagrams records folder
    for colours in (None, 128, 64):
        (image if colours is None else image.quantize(colours)).save(output, optimize=True)
        if output.stat().st_size <= 250 * 1024:
            break
    return {'grid': str(output), 'next': ('Look at the grid once with vision_analyze. For each part, read x across the top '
                                          'and y down the side, as fractions from 0 to 1, and use them as the label x and y '
                                          'in a labelled spec. Do not write the names into the picture.')}


def build(value, output, slide=False):
    spec = checked(value)
    output = Path(output)
    if output.suffix:
        raise ValueError('give --output without an extension; the helper adds .svg, .png and .pptx')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', output.name):
        raise ValueError('the output name uses letters, digits, hyphens and underscores')
    targets = [output.with_suffix(suffix) for suffix in ('.svg', '.png') + (('.pptx',) if slide else ())]
    taken = [str(path) for path in targets if path.exists() or path.is_symlink()]
    if taken:
        raise FileExistsError('these files exist; choose a new name: ' + ', '.join(taken))
    output.parent.mkdir(parents=True, exist_ok=True)
    if spec['kind'] == 'labelled':
        drawn = _labelled_files(spec, targets, slide)
    else:
        drawn = layout(spec)
        targets[0].write_text(svg(spec, drawn), encoding='utf-8')
        png(spec, drawn, targets[1])
        if slide:
            pptx(spec, drawn, targets[2])
    result = {'svg': str(targets[0]), 'png': str(targets[1]), 'width': round(drawn['width']), 'height': round(drawn['height'])}
    if slide:
        result['pptx'] = str(targets[2])
    problems, seen = [], set()
    for problem in drawn['problems']:
        key = json.dumps(problem, sort_keys=True)
        if key not in seen:
            seen.add(key)
            problems.append(problem)
    result['problems'] = problems
    result['next'] = ('Look at the PNG with vision_analyze. Fix every problem and anything that looks wrong: crossing '
                      'lines, crowded boxes, labels that are hard to read. Then build it again under a new name.')
    if spec['kind'] == 'labelled':
        result['next'] += (' To move a label, change its x, y or side in the spec; do not edit the picture or the SVG '
                           'by hand. A turn can look at four pictures, so fix all you saw before you look again.')
    return result


def pinned(frozen):
    """Each package that is already installed, at its version, as pip constraint lines."""
    return [line.strip() for line in frozen.splitlines()
            if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9.+!_-]+', line.strip())]


def setup(slide=False):
    """Install only what is missing, and keep each installed package at its version."""
    import importlib.util
    import subprocess
    import tempfile
    wanted = {'PIL': 'pillow', 'pypdfium2': 'pypdfium2', **({'pptx': 'python-pptx'} if slide else {})}
    missing = [package for module, package in wanted.items() if importlib.util.find_spec(module) is None]
    if missing:
        frozen = subprocess.run([sys.executable, '-m', 'pip', 'freeze', '--all'], capture_output=True, text=True,
                                timeout=120).stdout
        with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False) as handle:
            handle.write('\n'.join(pinned(frozen)) + '\n')
        try:
            done = subprocess.run([sys.executable, '-m', 'pip', 'install', '--quiet', '-c', handle.name, *missing],
                                  capture_output=True, text=True, timeout=600)
        finally:
            os.unlink(handle.name)
        if done.returncode != 0:
            raise ValueError('pip could not install ' + ', '.join(missing) + ': ' + (done.stderr or done.stdout)[-400:])
        importlib.invalidate_caches()
    ready = all(importlib.util.find_spec(module) is not None for module in wanted)
    return {'installed': missing, 'ready': ready, 'fonts': any(os.path.exists(f) for f in FONT_FILES)}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ['setup']:
        print(json.dumps(setup('--pptx' in argv[1:]), separators=(',', ':')))
        return 0
    if argv[:1] == ['grid']:
        parser = argparse.ArgumentParser(description='Draw a numbered grid over a picture.')
        parser.add_argument('command')
        parser.add_argument('picture', type=Path)
        parser.add_argument('--output', required=True, type=Path)
        args = parser.parse_args(argv)
        print(json.dumps(grid(args.picture, args.output), separators=(',', ':')))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--pptx', action='store_true', help='also write an editable PowerPoint slide')
    args = parser.parse_args(argv)
    if args.input.stat().st_size > 256 * 1024:
        parser.error('input exceeds 256 KiB')
    print(json.dumps(build(json.loads(args.input.read_text()), args.output, args.pptx), separators=(',', ':')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
