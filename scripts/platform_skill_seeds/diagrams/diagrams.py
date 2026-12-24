"""Lay out a flowchart, swimlane, org chart, timeline, architecture, cycle or matrix, and write SVG, PNG and PPTX.

python3 diagrams.py setup [--pptx]
python3 diagrams.py grid picture.png --output grid.png   (a numbered grid, to read where each part is)
python3 diagrams.py --input spec.json --output folder/name [--pptx]
writes name.svg and name.png (and name.pptx), and prints what it wrote and any layout problems.
"""
import argparse
import importlib.util
import json
import math
import os
import re
import sys
from pathlib import Path


def _load_render():
    spec = importlib.util.spec_from_file_location('diagram_render', Path(__file__).resolve().with_name('diagram_render.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_R = _load_render()
BACKGROUNDS, CHAR, DARK_ACCENTS, FONT, FONT_FILES = _R.BACKGROUNDS, _R.CHAR, _R.DARK_ACCENTS, _R.FONT, _R.FONT_FILES
GAP_X, GAP_Y, HOME, KINDS, LINE = _R.GAP_X, _R.GAP_Y, _R.HOME, _R.KINDS, _R.LINE
MAX_EDGES, MAX_LABEL, MAX_NODES, MAX_NODE_W, NODE_H, NODE_W, PAD = (
    _R.MAX_EDGES, _R.MAX_LABEL, _R.MAX_NODES, _R.MAX_NODE_W, _R.NODE_H, _R.NODE_W, _R.PAD)
SHAPES, SIZE, THEMES, TONES = _R.SHAPES, _R.SIZE, _R.THEMES, _R.TONES
_label_segment, _labelled_files, _labelled_spec, _resolve_theme, _text, _tone_arg, _wrap = (
    _R._label_segment, _R._labelled_files, _R._labelled_spec, _R._resolve_theme, _R._text, _R._tone_arg, _R._wrap)
grid, png, pptx, svg = _R.grid, _R.png, _R.pptx, _R.svg


def checked(value):
    if type(value) is not dict or value.get('kind') not in KINDS:
        raise ValueError('kind must be ' + ', '.join(KINDS))
    kind = value['kind']
    extra_keys = {'flowchart': {'direction', 'nodes', 'edges'}, 'org': {'direction', 'nodes', 'edges'},
                  'swimlane': {'direction', 'nodes', 'edges', 'lanes'}, 'architecture': {'direction', 'nodes', 'edges', 'zones'},
                  'timeline': {'events'}, 'labelled': {'image', 'labels'}, 'cycle': {'steps'},
                  'matrix': {'x_axis', 'y_axis', 'quadrants'}}
    allowed = {'kind', 'title', 'theme', 'background'} | extra_keys[kind]
    if not set(value) <= allowed:
        raise ValueError('a diagram takes ' + ', '.join(sorted(allowed)))
    theme, bg = value.get('theme', 'clean'), value.get('background')
    if theme not in THEMES:
        raise ValueError('theme must be ' + ', '.join(THEMES))
    if bg is not None and bg not in BACKGROUNDS:
        raise ValueError('background must be ' + ', '.join(BACKGROUNDS))
    spec = {'kind': kind, 'title': _text(value.get('title', ''), 200, 'title', empty=True),
            'theme': _resolve_theme(theme, bg), 'direction': value.get('direction', 'TB')}
    if spec['direction'] not in ('TB', 'LR'):
        raise ValueError('direction is TB (top to bottom) or LR (left to right)')
    if kind == 'labelled':
        return _labelled_spec(value, spec)
    if kind == 'timeline':
        events = value.get('events')
        if type(events) is not list or not 2 <= len(events) <= 30 or any(
                type(e) is not dict or not {'date', 'label'} <= set(e) <= {'date', 'label', 'detail'} for e in events):
            raise ValueError('a timeline needs 2 to 30 events with date, label and optional detail')
        spec['events'] = [{'date': _text(e['date'], 40, 'date'), 'label': _text(e['label'], MAX_LABEL, 'label'),
                           'detail': _text(e.get('detail', ''), 160, 'detail', empty=True)} for e in events]
        return spec
    if kind == 'cycle':
        steps = value.get('steps')
        if type(steps) is not list or not 3 <= len(steps) <= 8 or any(
                type(s) is not dict or not {'label'} <= set(s) <= {'label', 'note', 'tone'} for s in steps):
            raise ValueError('a cycle needs 3 to 8 steps with label and optional note and tone')
        spec['steps'] = [{'label': _text(s['label'], MAX_LABEL, 'step label'), 'note': _text(s.get('note', ''), 60, 'note', empty=True),
                          'tone': _tone_arg(s)} for s in steps]
        return spec
    if kind == 'matrix':
        axes = {}
        for k, ends in (('x_axis', ('left', 'right')), ('y_axis', ('bottom', 'top'))):
            ax = value.get(k)
            if type(ax) is not dict or not set(ends) <= set(ax) <= set(ends) | {'label'}:
                raise ValueError(f'{k} needs {" and ".join(ends)} and optional label')
            axes[k] = {**{e: _text(ax[e], 40, f'{k} {e}') for e in ends}, 'label': _text(ax.get('label', ''), 50, f'{k} label', empty=True)}
        quads, qmap = value.get('quadrants'), {}
        if type(quads) is not list or len(quads) != 4:
            raise ValueError('a matrix needs 4 quadrants (tl, tr, bl, br)')
        for q in quads:
            if type(q) is not dict or not {'position', 'label'} <= set(q) <= {'position', 'label', 'items', 'tone'}:
                raise ValueError('each quadrant needs position, label and optional items and tone')
            pos, items = q.get('position'), q.get('items', [])
            if pos not in ('tl', 'tr', 'bl', 'br') or pos in qmap or type(items) is not list or len(items) > 6:
                raise ValueError('quadrants need unique tl/tr/bl/br positions and at most 6 items')
            qmap[pos] = {'position': pos, 'label': _text(q['label'], 60, 'quadrant label'),
                         'items': [_text(it, 80, 'quadrant item') for it in items], 'tone': _tone_arg(q)}
        spec.update(x_axis=axes['x_axis'], y_axis=axes['y_axis'], quadrants=[qmap[p] for p in ('tl', 'tr', 'bl', 'br')])
        return spec
    nodes, edges = value.get('nodes'), value.get('edges', [])
    if type(nodes) is not list or not 1 <= len(nodes) <= MAX_NODES or type(edges) is not list or len(edges) > MAX_EDGES:
        raise ValueError(f'a diagram needs 1 to {MAX_NODES} nodes and at most {MAX_EDGES} edges')
    lanes, zones = value.get('lanes', []), value.get('zones', [])
    if kind == 'swimlane':
        if type(lanes) is not list or not 2 <= len(lanes) <= 8 or any(type(l) is not dict or set(l) != {'id', 'label'} for l in lanes):
            raise ValueError('a swimlane needs 2 to 8 lanes with id and label')
        lanes = [{'id': _text(l['id'], 40, 'lane id'), 'label': _text(l['label'], 60, 'lane label')} for l in lanes]
    if kind == 'architecture':
        if type(zones) is not list or not 1 <= len(zones) <= 8:
            raise ValueError('an architecture diagram needs 1 to 8 zones')
        zlist, zseen = [], set()
        for z in zones:
            if type(z) is not dict or not {'id', 'label'} <= set(z) <= {'id', 'label', 'tone'}:
                raise ValueError('each zone needs id, label and optional tone')
            zid = _text(z['id'], 40, 'zone id')
            if zid in zseen:
                raise ValueError(f'zone id {zid!r} is used twice')
            zseen.add(zid)
            zlist.append({'id': zid, 'label': _text(z['label'], 60, 'zone label'), 'tone': _tone_arg(z)})
        zones = zlist
    lane_ids, zone_ids, seen = {l['id'] for l in lanes}, {z['id'] for z in zones}, {}
    for n in nodes:
        if type(n) is not dict or not {'id', 'label'} <= set(n) <= {'id', 'label', 'shape', 'lane', 'zone', 'note', 'tone'}:
            raise ValueError('each node needs id, label and optional shape, lane, zone, note and tone')
        nid, shape, lane, zone = _text(n['id'], 40, 'node id'), n.get('shape', 'box'), n.get('lane'), n.get('zone')
        if nid in seen or shape not in SHAPES:
            raise ValueError(f'invalid or duplicate node {nid!r}')
        if (kind == 'swimlane' and lane not in lane_ids) or (kind == 'architecture' and zone not in zone_ids):
            raise ValueError(f'node {nid!r} needs a valid lane or zone')
        seen[nid] = {'id': nid, 'label': _text(n['label'], MAX_LABEL, 'label'), 'shape': shape, 'lane': lane, 'zone': zone,
                     'tone': _tone_arg(n), 'note': _text(n.get('note', ''), 60, 'note', empty=True)}
    links = []
    for e in edges:
        if type(e) is not dict or not {'from', 'to'} <= set(e) <= {'from', 'to', 'label', 'style'}:
            raise ValueError('each edge needs from, to and optional label and style')
        if e['from'] not in seen or e['to'] not in seen or e['from'] == e['to'] or e.get('style', 'solid') not in ('solid', 'dashed'):
            raise ValueError(f"invalid edge {e.get('from')!r} -> {e.get('to')!r}")
        links.append({'from': e['from'], 'to': e['to'], 'style': e.get('style', 'solid'),
                      'label': _text(e.get('label', ''), 40, 'edge label', empty=True)})
    if kind == 'org':
        parents = {}
        for link in links:
            if link['to'] in parents:
                raise ValueError(f"{link['to']!r} has two managers; an org chart is a tree")
            parents[link['to']] = link['from']
        if len([n for n in seen if n not in parents]) != 1:
            raise ValueError('an org chart needs exactly one person at the top')
        for start in seen:
            node, steps = start, 0
            while node in parents and steps <= len(seen):
                node, steps = parents[node], steps + 1
            if steps > len(seen):
                raise ValueError('an org chart cannot have a loop')
    spec.update(nodes=list(seen.values()), edges=links, lanes=lanes, zones=zones)
    return spec


def _sizes(node):
    shape = node['shape']
    note = node.get('note', '')
    want_label = len(node['label']) * CHAR + (44 if shape == 'diamond' else 28)
    want_note = (len(note) * 6.2 + 28) if note else 0
    want = min(MAX_NODE_W, max(NODE_W, want_label, want_note))
    inner = want - (36 if shape == 'diamond' else 22)
    lines = _wrap(node['label'], inner)
    extra = 44 if shape == 'diamond' else (36 if shape == 'database' else 28)
    height = max(NODE_H, len(lines) * LINE + extra + (16 if note else 0))
    width = want if shape != 'diamond' else min(MAX_NODE_W + 24, want + 24)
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
        out.append({'points': points, 'arrow': True, 'label': edge['label'], 'ends': (edge['from'], edge['to']),
                    'style': edge.get('style', 'solid')})
    return out


def _point_in_box(x, y, box, margin=2):
    return (box['x'] - margin <= x <= box['x'] + box['w'] + margin
            and box['y'] - margin <= y <= box['y'] + box['h'] + margin)


def _clip_segment_end(p_in, p_out, box, margin=2):
    """Binary-search along segment [p_in -> p_out] to find point just outside `box` + `margin`."""
    lo, hi = 0.0, 1.0
    for _ in range(18):
        mid = (lo + hi) / 2
        mx = p_in[0] + (p_out[0] - p_in[0]) * mid
        my = p_in[1] + (p_out[1] - p_in[1]) * mid
        if _point_in_box(mx, my, box, margin):
            lo = mid
        else:
            hi = mid
    return (p_in[0] + (p_out[0] - p_in[0]) * hi, p_in[1] + (p_out[1] - p_in[1]) * hi)


def _trim_arc(pts, start_box, end_box):
    """Keep only the portion of sampled curve `pts` outside start_box and end_box."""
    outside = [i for i, (x, y) in enumerate(pts)
               if not _point_in_box(x, y, start_box, 2) and not _point_in_box(x, y, end_box, 2)]
    if not outside:
        return [pts[0], pts[-1]]
    i0, i1 = outside[0], outside[-1]
    out = []
    if i0 > 0:
        out.append(_clip_segment_end(pts[i0 - 1], pts[i0], start_box, 2))
    out.extend(pts[i0:i1 + 1])
    if i1 < len(pts) - 1:
        out.append(_clip_segment_end(pts[i1 + 1], pts[i1], end_box, 2))
    return out if len(out) >= 2 else [pts[0], pts[-1]]


def _layout_cycle(spec, top, problems):
    steps, n = spec['steps'], len(spec['steps'])
    sizes = [_sizes({'label': s['label'], 'shape': 'round', 'note': s['note']}) for s in steps]
    mw, mh = max(w for w, _, _ in sizes), max(h for _, h, _ in sizes)
    sep = max(1.0, 2 * math.sin(math.pi / n))
    rx, ry = max(160.0, (mw + 54) / sep, n * (mw + 40) / (2 * math.pi)), max(130.0, (mh + 48) / sep, n * (mh + 36) / (2 * math.pi))
    ang = [-math.pi / 2 + 2 * math.pi * i / n for i in range(n)]
    for _ in range(4):
        cx0, cy0 = PAD + rx + mw / 2, top + ry + mh / 2
        rects = [(cx0 + rx * math.cos(a) - sizes[i][0] / 2, cy0 + ry * math.sin(a) - sizes[i][1] / 2, sizes[i][0], sizes[i][1])
                 for i, a in enumerate(ang)]
        if not any(rects[i][0] - 24 < rects[j][0] + rects[j][2] and rects[j][0] - 24 < rects[i][0] + rects[i][2]
                   and rects[i][1] - 24 < rects[j][1] + rects[j][3] and rects[j][1] - 24 < rects[i][1] + rects[i][3]
                   for i in range(n) for j in range(i + 1, n)):
            break
        rx, ry = rx * 1.18, ry * 1.18
    cx, cy = PAD + rx + mw / 2 + 12, top + ry + mh / 2 + 12
    boxes, lines = [], []
    for i, (step, (w, h, text), a) in enumerate(zip(steps, sizes, ang, strict=True)):
        if len(text) > 4:
            problems.append({'problem': 'a long label; shorten it', 'node': f'step_{i + 1}'})
        boxes.append({'id': f'step_{i}', 'x': cx + rx * math.cos(a) - w / 2, 'y': cy + ry * math.sin(a) - h / 2,
                      'w': w, 'h': h, 'lines': text, 'shape': 'round', 'note': step['note'], 'tone': step['tone'], 'kind': 'node'})
    for i in range(n):
        j, t0 = (i + 1) % n, ang[i]
        t1 = t0 + 2 * math.pi / n
        pts = _trim_arc([(cx + rx * math.cos(t0 + (t1 - t0) * k / 18), cy + ry * math.sin(t0 + (t1 - t0) * k / 18))
                         for k in range(19)], boxes[i], boxes[j])
        ma = (t0 + t1) / 2
        lines.append({'points': pts, 'arrow': True, 'label': '', 'ends': (boxes[i]['id'], boxes[j]['id']),
                      'style': 'solid', 'arc': (cx + rx * 1.06 * math.cos(ma), cy + ry * 1.06 * math.sin(ma))})
    return {'width': max(b['x'] + b['w'] for b in boxes) + PAD + 12,
            'height': max(b['y'] + b['h'] for b in boxes) + PAD + 12,
            'boxes': boxes, 'lines': lines, 'bands': [], 'labels': [], 'problems': problems, 'top': top}


def _layout_matrix(spec, top, problems):
    xa, ya, col_w, gutter = spec['x_axis'], spec['y_axis'], 270, 16
    wrapped = []
    for q in spec['quadrants']:
        tl = _wrap(q['label'], col_w - 36)
        it = [('• ' if idx == 0 else '  ') + p for item in q['items'] for idx, p in enumerate(_wrap(item, col_w - 48))]
        wrapped.append((q, tl, it))
    row_h = max([156] + [38 + len(tl) * (LINE + 2) + len(it) * LINE for _, tl, it in wrapped])
    y_col = max(110, int(max(len(ya['top']), len(ya['bottom']), len(ya['label'])) * 7.0) + 28)
    gx, gy = PAD + y_col, top + 34
    slots = {'tl': (gx, gy), 'tr': (gx + col_w + gutter, gy), 'bl': (gx, gy + row_h + gutter), 'br': (gx + col_w + gutter, gy + row_h + gutter)}
    boxes = [{'id': q['position'], 'x': slots[q['position']][0], 'y': slots[q['position']][1], 'w': col_w, 'h': row_h,
              'lines': tl, 'items': it, 'shape': 'round', 'tone': q['tone'], 'kind': 'quadrant'} for q, tl, it in wrapped]
    vx, hy = gx + col_w + gutter / 2, gy + row_h + gutter / 2
    lines = [{'points': [(gx - 8, hy), (gx + col_w * 2 + gutter + 8, hy)], 'arrow': True, 'label': '', 'ends': (), 'style': 'solid', 'axis': True},
             {'points': [(vx, gy + row_h * 2 + gutter + 8), (vx, gy - 8)], 'arrow': True, 'label': '', 'ends': (), 'style': 'solid', 'axis': True}]
    labels = [{'x': gx, 'y': gy + row_h * 2 + gutter + 28, 'text': xa['left'], 'anchor': 'start', 'muted': True},
              {'x': gx + col_w * 2 + gutter, 'y': gy + row_h * 2 + gutter + 28, 'text': xa['right'], 'anchor': 'end', 'muted': True},
              {'x': gx - 14, 'y': gy + 16, 'text': ya['top'], 'anchor': 'end', 'muted': True},
              {'x': gx - 14, 'y': gy + row_h * 2 + gutter - 4, 'text': ya['bottom'], 'anchor': 'end', 'muted': True}]
    if xa['label']:
        labels.append({'x': vx, 'y': gy + row_h * 2 + gutter + 48, 'text': xa['label'], 'anchor': 'middle', 'muted': False})
    if ya['label']:
        labels.append({'x': gx - 14, 'y': hy + 4, 'text': ya['label'], 'anchor': 'end', 'muted': False})
    return {'width': gx + col_w * 2 + gutter + PAD + 12,
            'height': gy + row_h * 2 + gutter + (64 if xa['label'] else 44) + PAD,
            'boxes': boxes, 'lines': lines, 'bands': [], 'labels': labels, 'problems': problems, 'top': top}


def _layout_architecture(spec, nodes, edges, size, top, across):
    zones = spec['zones']
    by_zone = {z['id']: [n for n in nodes if n['zone'] == z['id']] for z in zones}
    global_layer, layer_zone, next_idx = {}, {}, 0
    for zone in zones:
        znodes = by_zone[zone['id']]
        if not znodes:
            continue
        zids = {n['id'] for n in znodes}
        zlayer, _ = _layers(znodes, [e for e in edges if e['from'] in zids and e['to'] in zids])
        for sub in sorted(set(zlayer.values())):
            for nid in zlayer:
                if zlayer[nid] == sub:
                    global_layer[nid] = next_idx
            layer_zone[next_idx] = zone['id']
            next_idx += 1
    ordered = _order(global_layer, edges, nodes)
    zone_rows = {z['id']: [] for z in zones}
    for k in sorted(ordered):
        zone_rows[layer_zone[k]].append((k, ordered[k]))
    _, back = _layers(nodes, edges)
    position, bands, inner_pad, header_h = {}, [], 22, 34
    # Main axis steps between zones; cross axis centres every sub-row across the zone span.
    m_i, c_i = (0, 1) if across else (1, 0)
    gap_m, gap_c = (GAP_X, GAP_Y) if across else (GAP_Y, GAP_X)
    cross_max = max([sum(size[n][c_i] for n in row) + gap_c * (len(row) - 1)
                     for z in zones for _, row in zone_rows[z['id']]] + [NODE_H if across else NODE_W])
    cursor = PAD if across else (top + 8)
    for zone in zones:
        z0 = cursor
        cursor += inner_pad if across else header_h
        rows = zone_rows[zone['id']]
        if not rows:
            cursor += 80 if across else 40
        else:
            for ri, (_, row) in enumerate(rows):
                thick = max(size[n][m_i] for n in row)
                total = sum(size[n][c_i] for n in row) + gap_c * (len(row) - 1)
                c_at = (top + header_h if across else PAD + inner_pad) + (cross_max - total) / 2
                for n in row:
                    w, h, _ = size[n]
                    m_pos = cursor + (thick - (w if across else h)) / 2
                    position[n] = (m_pos, c_at) if across else (c_at, m_pos)
                    c_at += (h if across else w) + gap_c
                cursor += thick + (gap_m if ri < len(rows) - 1 else inner_pad)
        if across:
            bands.append({'x': z0, 'y': top, 'w': cursor - z0, 'h': header_h + cross_max + inner_pad,
                          'label': zone['label'], 'tone': zone['tone'], 'header': 'center', 'shade': True})
            cursor += GAP_X + 14
        else:
            bands.append({'x': PAD, 'y': z0, 'w': cross_max + inner_pad * 2, 'h': cursor - z0,
                          'label': zone['label'], 'tone': zone['tone'], 'header': 'left', 'shade': True})
            cursor += GAP_Y + 12
    return position, bands, global_layer, back


def layout(spec):
    """Boxes, lines and labels in points, with the problems that the member would see."""
    problems = []
    boxes, lines, bands, labels = [], [], [], []
    top = PAD + (34 if spec['title'] else 0) + (44 if spec['kind'] == 'swimlane' else 16 if spec['kind'] in ('flowchart', 'architecture') else 0)
    if spec['kind'] == 'cycle':
        return _layout_cycle(spec, top, problems)
    if spec['kind'] == 'matrix':
        return _layout_matrix(spec, top, problems)
    if spec['kind'] == 'timeline':
        events = spec['events']
        step = 150
        width = PAD * 2 + step * (len(events) - 1) + 140
        axis = top + 150
        lines.append({'points': [(PAD, axis), (width - PAD, axis)], 'arrow': True, 'label': '', 'style': 'solid'})
        for i, event in enumerate(events):
            x = PAD + 70 + i * step
            above = i % 2 == 0
            text = _wrap(event['label'], 132)
            detail = _wrap(event['detail'], 132) if event['detail'] else []
            h = 22 + LINE * (len(text) + len(detail))
            y = axis - 24 - h if above else axis + 24
            boxes.append({'x': x - 68, 'y': y, 'w': 136, 'h': h, 'lines': text, 'detail': detail, 'shape': 'round',
                          'title': event['date'], 'kind': 'event'})
            lines.append({'points': [(x, axis), (x, y + (h if above else 0))], 'arrow': False, 'label': '', 'style': 'solid'})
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
        depth, cx_of, cursor = {}, {}, [0.0]

        def place(node, d):
            depth[node] = d
            kids = children[node]
            if not kids:
                w = size[node][0]
                cx_of[node] = cursor[0] + w / 2
                cursor[0] += w + GAP_X
                return
            for kid in kids:
                place(kid, d + 1)
            cx_of[node] = (cx_of[kids[0]] + cx_of[kids[-1]]) / 2
        place(root, 0)
        layer = depth
        row_h = max(size[n][1] for n in children) + GAP_Y
        position = {n: (PAD + cx_of[n] - size[n][0] / 2, top + depth[n] * row_h) for n in children}
        back = set()
    elif spec['kind'] == 'architecture':
        position, bands, layer, back = _layout_architecture(spec, nodes, edges, size, top, across)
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
            width_of = {i: max([sum(size[n][0] for n in group) + GAP_X * (len(group) - 1)
                                for (key, lane), group in groups.items() if lane == i] + [NODE_W]) + 44
                        for i in lane_index.values()}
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
                              'label': lane['label'], 'shade': i % 2 == 0, 'header': 'center'})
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
                      'note': node['note'], 'tone': node.get('tone'), 'kind': 'node'})
    where = {box['id']: box for box in boxes}
    if spec['kind'] == 'org':
        for edge in edges:
            a, b = where[edge['from']], where[edge['to']]
            start, end = (a['x'] + a['w'] / 2, a['y'] + a['h']), (b['x'] + b['w'] / 2, b['y'])
            middle = start[1] + GAP_Y / 2
            lines.append({'points': [start, (start[0], middle), (end[0], middle), end], 'arrow': False,
                          'label': edge['label'], 'ends': (edge['from'], edge['to']), 'style': edge.get('style', 'solid')})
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
