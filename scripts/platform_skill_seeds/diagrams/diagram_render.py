"""Theme palettes, SVG/PNG/PPTX rendering, and labelled-picture helpers."""
import math
import os
import re
from pathlib import Path
from xml.sax.saxutils import escape


THEMES = {k: dict(zip(('bg', 'card', 'soft', 'accent', 'text', 'muted', 'line', 'dark'), v, strict=True)) for k, v in {
    'clean': ('FFFFFF', 'FFFFFF', 'E8EEF5', '1F4E79', '222222', '525B68', '8A94A3', False),
    'classic': ('FFFFFF', 'FFFFFF', 'F4ECEC', '7A1F2B', '1E1E1E', '5F5A58', '9A8F8C', False),
    'modern': ('FFFFFF', 'FFFFFF', 'E6F4F2', '0F766E', '1F2933', '52606D', '8696A0', False),
    'warm': ('FFFFFF', 'FFFFFF', 'FDF3E7', 'B45309', '292524', '6B5E55', 'A1938A', False),
    'editorial': ('FAF9F5', 'FFFFFF', 'F2EFE9', '2B5B84', '1F1E1C', '625E56', '9B9589', False),
    'slate-dark': ('141413', '1F1E1C', '262522', '7DB0E8', 'F3F1EA', 'B8B2A6', '6F6A61', True),
}.items()}
DARK_ACCENTS = {'clean': '7DB0E8', 'classic': 'F098A4', 'modern': '5EEAD4', 'warm': 'FBBF24', 'editorial': '7DB0E8'}
TONES = {mode: {k: dict(zip(('fill', 'band', 'stroke', 'ink'), v, strict=True)) for k, v in entries.items()} for mode, entries in {
    'light': {
        'neutral': ('F3F2EE', 'F8F7F4', '9C968B', '1F1E1C'), 'blue': ('E6F1FB', 'F2F7FC', '2B6CB0', '0C447C'),
        'teal': ('E1F5EE', 'F0FAF6', '0F6E56', '085041'), 'green': ('EAF3DE', 'F4F9ED', '3B6D11', '27500A'),
        'amber': ('FAEEDA', 'FDF7ED', 'B45309', '633806'), 'coral': ('FAECE7', 'FDF5F2', '993C1D', '712B13'),
        'violet': ('EEEDFE', 'F6F5FE', '534AB7', '3C3489'),
    },
    'dark': {
        'neutral': ('2B2A27', '1D1C1A', '7C766D', 'E6E3DA'), 'blue': ('162B45', '121F30', '60A5FA', 'DCEBFF'),
        'teal': ('12312A', '10221E', '4FD1C5', 'CCFBF1'), 'green': ('1A3216', '142212', '7ED348', 'E2F6D3'),
        'amber': ('3B2710', '261B0E', 'F5B742', 'FEF0D3'), 'coral': ('3E1D15', '281511', 'F28B6D', 'FDE2DA'),
        'violet': ('26234A', '1B1931', 'A5A0F6', 'EAE8FE'),
    },
}.items()}
BACKGROUNDS = ('light', 'dark', 'transparent')
SHAPES = ('box', 'round', 'diamond', 'pill', 'database', 'external')
KINDS = ('flowchart', 'swimlane', 'org', 'timeline', 'labelled', 'architecture', 'cycle', 'matrix')
HOME = Path('/run/workspace/home')
PIC_W, PIC_H, COL_W, COL_GAP, MAX_CALLOUTS = 480.0, 600.0, 190.0, 40.0, 30
FONT = 'Liberation Sans'
FONT_FILES = ('/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf',
              '/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf',
              '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf')
SIZE, LINE, CHAR = 14, 18, 7.4
NODE_W, MAX_NODE_W, NODE_H, GAP_X, GAP_Y, PAD = 168, 220, 60, 44, 56, 24
MAX_NODES, MAX_EDGES, MAX_LABEL = 80, 160, 120


def _resolve_theme(name, bg):
    base = dict(THEMES[name])
    if bg == 'dark' and not base['dark']:
        base = {**THEMES['slate-dark'], 'accent': DARK_ACCENTS.get(name, THEMES['slate-dark']['accent'])}
    elif bg == 'light' and base['dark']:
        base = dict(THEMES['editorial'])
    base['transparent'] = bg == 'transparent'
    return base


def _tone_palette(spec, tone):
    return TONES['dark' if spec['theme']['dark'] else 'light'][tone] if tone else None


def _tone_arg(item):
    tone = item.get('tone')
    if tone is not None and tone not in TONES['light']:
        raise ValueError('tone must be ' + ', '.join(TONES['light']))
    return tone


def _text(value, limit, name, empty=False):
    if type(value) is not str or len(value) > limit or not (empty or value.strip()):
        raise ValueError(f'invalid {name}')
    return value.strip()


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


def _label_segment(points):
    """Where a line's label sits: the channel of a routed line, or the crossing of an elbow."""
    return (points[2], points[3]) if len(points) == 6 else (points[1], points[2])


def _diamond(box):
    x, y, w, h = box['x'], box['y'], box['w'], box['h']
    return [(x + w / 2, y), (x + w, y + h / 2), (x + w / 2, y + h), (x, y + h / 2)]


def _box_colors(spec, box):
    t = spec['theme']
    if box.get('tone'):
        tp = _tone_palette(spec, box['tone'])
        return tp['fill'], tp['stroke'], tp['ink']
    if box['shape'] == 'pill':
        return t['accent'], t['accent'], t['bg'] if t['dark'] else 'FFFFFF'
    if box['shape'] in ('diamond', 'external') or box.get('kind') == 'quadrant':
        return t['card'], t['line'] if box.get('kind') == 'quadrant' else t['accent'], t['text']
    return t['soft'], t['accent'], t['text']


def _band_colors(spec, band):
    t = spec['theme']
    if band.get('tone'):
        tp = _tone_palette(spec, band['tone'])
        return tp['band'], tp['stroke'], tp['ink']
    return (t['soft'] if band.get('shade') else t['card']), t['line'], t['muted']


def _svg_path(line):
    pts = list(line['points'])
    cleaned = [p for i, p in enumerate(pts) if i == 0 or math.hypot(p[0] - pts[i - 1][0], p[1] - pts[i - 1][1]) >= 0.5]
    if len(cleaned) < 2:
        return ''
    if line.get('arc') and len(cleaned) >= 3:
        (x0, y0), (x1, y1), (mx, my) = cleaned[0], cleaned[-1], cleaned[len(cleaned) // 2]
        return f'M{x0:.1f},{y0:.1f} Q{2 * mx - 0.5 * (x0 + x1):.1f},{2 * my - 0.5 * (y0 + y1):.1f} {x1:.1f},{y1:.1f}'
    cmds = [f'M{cleaned[0][0]:.1f},{cleaned[0][1]:.1f}']
    for i in range(1, len(cleaned) - 1):
        (ax, ay), (bx, by), (cx, cy) = cleaned[i - 1], cleaned[i], cleaned[i + 1]
        d1, d2 = math.hypot(bx - ax, by - ay), math.hypot(cx - bx, cy - by)
        r = min(8.0, d1 * 0.45, d2 * 0.45)
        if d1 > 1 and d2 > 1 and r >= 1.5:
            cmds.append(f'L{bx - (bx - ax) / d1 * r:.1f},{by - (by - ay) / d1 * r:.1f} Q{bx:.1f},{by:.1f} '
                        f'{bx + (cx - bx) / d2 * r:.1f},{by + (cy - by) / d2 * r:.1f}')
        else:
            cmds.append(f'L{bx:.1f},{by:.1f}')
    return ' '.join(cmds + [f'L{cleaned[-1][0]:.1f},{cleaned[-1][1]:.1f}'])


def _dashed_segments(points, dash=8, gap=5):
    for (x1, y1), (x2, y2) in zip(points, points[1:], strict=False):
        length = math.hypot(x2 - x1, y2 - y1)
        if length < 0.5:
            continue
        ux, uy, pos = (x2 - x1) / length, (y2 - y1) / length, 0.0
        while pos < length:
            end = min(length, pos + dash)
            yield (x1 + ux * pos, y1 + uy * pos), (x1 + ux * end, y1 + uy * end)
            pos += dash + gap


def _text_block(box):
    text = ([box['title']] if box.get('title') else []) + box['lines'] + box.get('detail', [])
    shift = 4 if box['shape'] == 'database' else 0
    start = box['y'] + shift + box['h'] / 2 - (len(text) - 1) * LINE / 2 - (7 if box.get('note') else 0)
    return text, start


def svg(spec, drawn):
    t = spec['theme']
    hx = lambda code: '#' + code
    op = '0.24' if t['dark'] else '0.08'
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{drawn["width"]:.0f}" height="{drawn["height"]:.0f}" '
           f'viewBox="0 0 {drawn["width"]:.0f} {drawn["height"]:.0f}" font-family="{FONT}, Arial, sans-serif" font-size="{SIZE}">',
           f'<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto">'
           f'<path d="M0,0 L10,5 L0,10 z" fill="{hx(t["line"])}"/></marker><filter id="sh" x="-6%" y="-6%" width="112%" height="118%">'
           f'<feDropShadow dx="0" dy="2" stdDeviation="3" flood-color="#000000" flood-opacity="{op}"/></filter></defs>']
    if not t.get('transparent'):
        out.append(f'<rect width="100%" height="100%" fill="{hx(t["bg"])}"/>')
    if spec['title']:
        out.append(f'<text x="{PAD}" y="{PAD + 16}" font-size="20" font-weight="bold" fill="{hx(t["accent"])}">{escape(spec["title"])}</text>')
    for b in drawn['bands']:
        bf, bs, bi = _band_colors(spec, b)
        rx = ' rx="10"' if b.get('header') == 'left' or b.get('tone') else ''
        fa = 'none' if (t.get('transparent') and not b.get('shade') and not b.get('tone')) else hx(bf)
        out.append(f'<rect x="{b["x"]:.1f}" y="{b["y"]:.1f}" width="{b["w"]:.1f}" height="{b["h"]:.1f}"{rx} fill="{fa}" stroke="{hx(bs)}" stroke-width="0.9"/>')
        left_h = b.get('header') == 'left'
        tx, ty, an, fs = (b['x'] + 16, b['y'] + 23, 'start', 13) if left_h else (b['x'] + b['w'] / 2, b['y'] + 24, 'middle', SIZE)
        out.append(f'<text x="{tx:.1f}" y="{ty:.1f}" text-anchor="{an}" font-size="{fs}" font-weight="bold" fill="{hx(bi)}">{escape(b["label"])}</text>')
    for ln in drawn['lines']:
        d = _svg_path(ln)
        if not d:
            continue
        mk = ' marker-end="url(#arrow)"' if ln['arrow'] else ''
        ds = ' stroke-dasharray="6,4"' if ln.get('style') == 'dashed' else ''
        out.append(f'<path d="{d}" fill="none" stroke="{hx(t["line"])}" stroke-width="1.6"{ds}{mk}/>')
        if ln['label']:
            (x1, y1), (x2, y2) = _label_segment(ln['points'])
            mx, my, lw = (x1 + x2) / 2, (y1 + y2) / 2, len(ln['label']) * CHAR * 0.86 + 14
            out.append(f'<rect x="{mx - lw / 2:.1f}" y="{my - 10:.1f}" width="{lw:.1f}" height="20" rx="10" fill="{hx(t["card"])}" stroke="{hx(t["line"])}" stroke-width="0.7"/>'
                       f'<text x="{mx:.1f}" y="{my + 4:.1f}" text-anchor="middle" font-size="11.5" fill="{hx(t["muted"])}">{escape(ln["label"])}</text>')
    for b in drawn['boxes']:
        x, y, w, h = b['x'], b['y'], b['w'], b['h']
        fill, stroke, ink = (hx(v) for v in _box_colors(spec, b))
        if b['shape'] == 'diamond':
            pts = ' '.join(f'{px:.1f},{py:.1f}' for px, py in _diamond(b))
            out.append(f'<polygon points="{pts}" fill="{fill}" stroke="{stroke}" stroke-width="1.5" filter="url(#sh)"/>')
        elif b['shape'] == 'database':
            rx_c, ry_c = w / 2, 7.0
            body = f'M{x:.1f},{y + ry_c:.1f} A{rx_c:.1f},{ry_c:.1f} 0 0,1 {x + w:.1f},{y + ry_c:.1f} L{x + w:.1f},{y + h - ry_c:.1f} A{rx_c:.1f},{ry_c:.1f} 0 0,1 {x:.1f},{y + h - ry_c:.1f} Z'
            out.append(f'<g filter="url(#sh)"><path d="{body}" fill="{fill}" stroke="{stroke}" stroke-width="1.4"/>'
                       f'<ellipse cx="{x + w / 2:.1f}" cy="{y + ry_c:.1f}" rx="{rx_c:.1f}" ry="{ry_c:.1f}" fill="{fill}" stroke="{stroke}" stroke-width="1.4"/></g>')
        else:
            rad = {'box': 6, 'round': 12, 'pill': h / 2, 'external': 10}[b['shape']]
            ds = ' stroke-dasharray="5,4"' if b['shape'] == 'external' else ''
            out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{rad:.1f}" fill="{fill}" stroke="{stroke}" stroke-width="1.4"{ds} filter="url(#sh)"/>')
        if b.get('kind') == 'quadrant':
            for i, line in enumerate(b['lines']):
                out.append(f'<text x="{x + 16:.1f}" y="{y + 26 + i * (LINE + 2):.1f}" font-weight="bold" fill="{ink}">{escape(line)}</text>')
            iy = y + 32 + len(b['lines']) * (LINE + 2)
            for i, line in enumerate(b.get('items', [])):
                out.append(f'<text x="{x + 16:.1f}" y="{iy + i * LINE:.1f}" font-size="13" fill="{hx(t["text"])}">{escape(line)}</text>')
            continue
        text, start = _text_block(b)
        for i, line in enumerate(text):
            bold = ' font-weight="bold"' if b.get('title') and i == 0 else ''
            col = hx(t['muted']) if b.get('detail') and i >= len(text) - len(b['detail']) else ink
            out.append(f'<text x="{x + w / 2:.1f}" y="{start + 5 + i * LINE:.1f}" text-anchor="middle" fill="{col}"{bold}>{escape(line)}</text>')
        if b.get('note'):
            out.append(f'<text x="{x + w / 2:.1f}" y="{y + h - 9:.1f}" text-anchor="middle" font-size="11" fill="{ink if b.get("tone") else hx(t["muted"])}">{escape(b["note"])}</text>')
    for lb in drawn['labels']:
        col, wt = (hx(t['muted']), 'normal') if lb.get('muted') else (hx(t['accent']), 'bold')
        out.append(f'<text x="{lb["x"]:.1f}" y="{lb["y"]:.1f}" text-anchor="{lb.get("anchor", "middle")}" font-size="12" font-weight="{wt}" fill="{col}">{escape(lb["text"])}</text>')
    return '\n'.join(out + ['</svg>'])


def png(spec, drawn, path, scale=2):
    """The same drawing as a PNG, drawn with Pillow, for Word, PDF and vision_analyze."""
    from PIL import Image, ImageDraw, ImageFont
    t, rgb = spec['theme'], lambda code: tuple(int(code[i:i + 2], 16) for i in (0, 2, 4))
    ff = next((f for f in FONT_FILES if os.path.exists(f)), None)
    font = (lambda sz, bold=False: ImageFont.truetype(ff.replace('Regular', 'Bold') if bold and 'Liberation' in ff else ff, int(sz * scale))) if ff else (lambda *a, **k: ImageFont.load_default())
    tr = bool(t.get('transparent'))
    image = Image.new('RGBA' if tr else 'RGB', (int(drawn['width'] * scale), int(drawn['height'] * scale)), (0, 0, 0, 0) if tr else rgb(t['bg']))
    draw, s = ImageDraw.Draw(image), lambda v: v * scale
    if spec['title']:
        draw.text((s(PAD), s(PAD)), spec['title'], font=font(20, True), fill=rgb(t['accent']))
    for b in drawn['bands']:
        bf, bs, bi = _band_colors(spec, b)
        fv = None if (tr and not b.get('shade') and not b.get('tone')) else rgb(bf)
        cr = [s(b['x']), s(b['y']), s(b['x'] + b['w']), s(b['y'] + b['h'])]
        if b.get('header') == 'left' or b.get('tone'):
            draw.rounded_rectangle(cr, radius=s(10), fill=fv, outline=rgb(bs), width=max(1, int(scale * 0.9)))
        else:
            draw.rectangle(cr, fill=fv, outline=rgb(bs), width=1)
        if b.get('header') == 'left':
            draw.text((s(b['x'] + 16), s(b['y'] + 18)), b['label'], font=font(13, True), fill=rgb(bi), anchor='lm')
        else:
            draw.text((s(b['x'] + b['w'] / 2), s(b['y'] + 18)), b['label'], font=font(SIZE, True), fill=rgb(bi), anchor='mm')
    for ln in drawn['lines']:
        pts, wl = [(s(x), s(y)) for x, y in ln['points']], max(1, int(1.6 * scale))
        if ln.get('style') == 'dashed':
            for p0, p1 in _dashed_segments(pts, dash=s(6), gap=s(4)):
                draw.line([p0, p1], fill=rgb(t['line']), width=wl)
        else:
            draw.line(pts, fill=rgb(t['line']), width=wl, joint='curve')
        if ln['arrow']:
            (x1, y1), (x2, y2) = pts[-2], pts[-1]
            dx, dy = x2 - x1, y2 - y1
            lg = max(1e-6, (dx * dx + dy * dy) ** 0.5)
            ux, uy, a = dx / lg, dy / lg, s(8)
            draw.polygon([(x2, y2), (x2 - a * ux + a * 0.5 * uy, y2 - a * uy - a * 0.5 * ux),
                          (x2 - a * ux - a * 0.5 * uy, y2 - a * uy + a * 0.5 * ux)], fill=rgb(t['line']))
        if ln['label']:
            (x1, y1), (x2, y2) = _label_segment(ln['points'])
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            bb = draw.textbbox((s(mx), s(my)), ln['label'], font=font(11.5), anchor='mm')
            draw.rounded_rectangle([bb[0] - s(7), bb[1] - s(3), bb[2] + s(7), bb[3] + s(3)], radius=s(9), fill=rgb(t['card']), outline=rgb(t['line']), width=1)
            draw.text((s(mx), s(my)), ln['label'], font=font(11.5), fill=rgb(t['muted']), anchor='mm')
    for b in drawn['boxes']:
        x, y, w, h = b['x'], b['y'], b['w'], b['h']
        fc, sc, ic = (rgb(v) for v in _box_colors(spec, b))
        if b['shape'] == 'diamond':
            draw.polygon([(s(px), s(py)) for px, py in _diamond(b)], fill=fc, outline=sc, width=int(1.5 * scale))
        elif b['shape'] == 'database':
            ry = 7.0
            draw.rectangle([s(x), s(y + ry), s(x + w), s(y + h - ry)], fill=fc)
            draw.ellipse([s(x), s(y + h - 2 * ry), s(x + w), s(y + h)], fill=fc, outline=sc, width=int(1.4 * scale))
            draw.rectangle([s(x), s(y + ry), s(x + w), s(y + h - ry)], fill=fc)
            for cx in (x, x + w):
                draw.line([(s(cx), s(y + ry)), (s(cx), s(y + h - ry))], fill=sc, width=int(1.4 * scale))
            draw.ellipse([s(x), s(y), s(x + w), s(y + 2 * ry)], fill=fc, outline=sc, width=int(1.4 * scale))
        elif b['shape'] == 'external':
            draw.rounded_rectangle([s(x), s(y), s(x + w), s(y + h)], radius=s(10), fill=fc)
            rp = [(s(x + 4), s(y)), (s(x + w - 4), s(y)), (s(x + w), s(y + 4)), (s(x + w), s(y + h - 4)),
                  (s(x + w - 4), s(y + h)), (s(x + 4), s(y + h)), (s(x), s(y + h - 4)), (s(x), s(y + 4)), (s(x + 4), s(y))]
            for p0, p1 in _dashed_segments(rp, dash=s(5), gap=s(4)):
                draw.line([p0, p1], fill=sc, width=int(1.4 * scale))
        else:
            draw.rounded_rectangle([s(x), s(y), s(x + w), s(y + h)], radius=s({'box': 6, 'round': 12, 'pill': h / 2}[b['shape']]),
                                   fill=fc, outline=sc, width=int(1.4 * scale))
        if b.get('kind') == 'quadrant':
            for i, line in enumerate(b['lines']):
                draw.text((s(x + 16), s(y + 20 + i * (LINE + 2))), line, font=font(SIZE, True), fill=ic, anchor='lm')
            iy = y + 26 + len(b['lines']) * (LINE + 2)
            for i, line in enumerate(b.get('items', [])):
                draw.text((s(x + 16), s(iy + i * LINE)), line, font=font(13), fill=rgb(t['text']), anchor='lm')
            continue
        text, start = _text_block(b)
        for i, line in enumerate(text):
            col = rgb(t['muted']) if b.get('detail') and i >= len(text) - len(b['detail']) else ic
            draw.text((s(x + w / 2), s(start + i * LINE)), line, font=font(SIZE, bool(b.get('title')) and i == 0), fill=col, anchor='mm')
            if draw.textlength(line, font=font(SIZE)) > s(w - 8) and b['shape'] != 'diamond':
                drawn['problems'].append({'problem': 'a label is wider than its box', 'text': line[:40]})
        if b.get('note'):
            draw.text((s(x + w / 2), s(y + h - 12)), b['note'], font=font(11), fill=ic if b.get('tone') else rgb(t['muted']), anchor='mm')
    for lb in drawn['labels']:
        anc = {'start': 'lm', 'end': 'rm', 'middle': 'mm'}.get(lb.get('anchor', 'middle'), 'mm')
        draw.text((s(lb['x']), s(lb['y'] - 4)), lb['text'], font=font(12, not lb.get('muted')),
                  fill=rgb(t['muted']) if lb.get('muted') else rgb(t['accent']), anchor=anc)
    image.save(path, optimize=True)


def pptx(spec, drawn, path):
    """An editable slide: each box is a shape and each line a connector, so the member can change it."""
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.dml import MSO_LINE_DASH_STYLE
    from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
    from pptx.util import Emu, Pt
    t, rgb = spec['theme'], RGBColor.from_string
    deck = Presentation()
    deck.slide_width = Emu(12192000)
    deck.slide_height = Emu(int(min(12192000 / (drawn['width'] / drawn['height']), 12192000)))
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    if not t.get('transparent') and t['bg'] != 'FFFFFF':
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = rgb(t['bg'])
    k = min(deck.slide_width / drawn['width'], deck.slide_height / drawn['height'])
    e = lambda v: Emu(int(v * k))
    if spec['title']:
        r = slide.shapes.add_textbox(e(PAD), e(PAD - 6), e(drawn['width'] - 2 * PAD), e(30)).text_frame.paragraphs[0].add_run()
        r.text, r.font.size, r.font.bold, r.font.color.rgb, r.font.name = spec['title'], Pt(18), True, rgb(t['accent']), FONT
    for b in drawn['bands']:
        bf, bs, bi = _band_colors(spec, b)
        sh = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE if (b.get('header') == 'left' or b.get('tone')) else MSO_SHAPE.RECTANGLE,
                                    e(b['x']), e(b['y']), e(b['w']), e(b['h']))
        sh.fill.solid()
        sh.fill.fore_color.rgb, sh.line.color.rgb = rgb(bf), rgb(bs)
        fr = sh.text_frame
        fr.vertical_anchor, fr.paragraphs[0].alignment = 1, 1 if b.get('header') == 'left' else 2
        r = fr.paragraphs[0].add_run()
        r.text, r.font.size, r.font.bold, r.font.color.rgb, r.font.name = b['label'], Pt(12), True, rgb(bi), FONT
    kinds = {'box': MSO_SHAPE.RECTANGLE, 'round': MSO_SHAPE.ROUNDED_RECTANGLE, 'pill': MSO_SHAPE.ROUNDED_RECTANGLE,
             'diamond': MSO_SHAPE.DIAMOND, 'database': MSO_SHAPE.CAN, 'external': MSO_SHAPE.ROUNDED_RECTANGLE}
    for ln in drawn['lines']:
        pts, conn = ln['points'], None
        if ln.get('arc') and len(pts) >= 2:
            fb = slide.shapes.build_freeform(e(pts[0][0]), e(pts[0][1]))
            fb.add_line_segments([(e(px), e(py)) for px, py in pts[1:]], close=False)
            conn = fb.convert_to_shape()
            conn.fill.background()
            conn.line.color.rgb, conn.line.width = rgb(t['line']), Pt(1.25)
            if ln.get('style') == 'dashed':
                conn.line.dash_style = MSO_LINE_DASH_STYLE.DASH
        else:
            for (x1, y1), (x2, y2) in zip(pts, pts[1:], strict=False):
                conn = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, e(x1), e(y1), e(x2), e(y2))
                conn.line.color.rgb, conn.line.width = rgb(t['line']), Pt(1.25)
                if ln.get('style') == 'dashed':
                    conn.line.dash_style = MSO_LINE_DASH_STYLE.DASH
        if ln['arrow'] and conn is not None:
            from lxml import etree
            from pptx.oxml.ns import qn
            etree.SubElement(conn.line._get_or_add_ln(), qn('a:tailEnd')).set('type', 'triangle')
        if ln['label']:
            (x1, y1), (x2, y2) = _label_segment(ln['points'])
            fr = slide.shapes.add_textbox(e((x1 + x2) / 2 - 60), e((y1 + y2) / 2 - 10), e(120), e(20)).text_frame
            fr.paragraphs[0].alignment, r = 2, fr.paragraphs[0].add_run()
            r.text, r.font.size, r.font.color.rgb, r.font.name = ln['label'], Pt(10), rgb(t['muted']), FONT
    for b in drawn['boxes']:
        bf, bs, bi = _box_colors(spec, b)
        sh = slide.shapes.add_shape(kinds[b['shape']], e(b['x']), e(b['y']), e(b['w']), e(b['h']))
        sh.fill.solid()
        sh.fill.fore_color.rgb, sh.line.color.rgb = rgb(bf), rgb(bs)
        if b['shape'] == 'external':
            sh.line.dash_style = MSO_LINE_DASH_STYLE.DASH
        fr = sh.text_frame
        fr.word_wrap = True
        if b.get('kind') == 'quadrant':
            fr.vertical_anchor, p0 = 1, fr.paragraphs[0]
            p0.alignment, r0 = 1, p0.add_run()
            r0.text, r0.font.size, r0.font.bold, r0.font.color.rgb, r0.font.name = ' '.join(b['lines']), Pt(12), True, rgb(bi), FONT
            for item in b.get('items', []):
                p = fr.add_paragraph()
                p.alignment, r = 1, p.add_run()
                r.text, r.font.size, r.font.color.rgb, r.font.name = item, Pt(10), rgb(t['text']), FONT
            continue
        text = ([b['title']] if b.get('title') else []) + [' '.join(b['lines'])] + (
            [' '.join(b['detail'])] if b.get('detail') else []) + ([b['note']] if b.get('note') else [])
        for i, val in enumerate(text):
            p = fr.paragraphs[0] if i == 0 else fr.add_paragraph()
            p.alignment, r = 2, p.add_run()
            r.text, r.font.size, r.font.name, r.font.bold, r.font.color.rgb = val, Pt(11 if i else 12), FONT, bool(b.get('title')) and i == 0, rgb(bi)
    for lb in drawn['labels']:
        fr = slide.shapes.add_textbox(e(lb['x'] - 70), e(lb['y'] - 10), e(140), e(20)).text_frame
        fr.paragraphs[0].alignment = {'start': 1, 'end': 3, 'middle': 2}.get(lb.get('anchor', 'middle'), 2)
        r = fr.paragraphs[0].add_run()
        r.text, r.font.size, r.font.bold, r.font.color.rgb, r.font.name = (
            lb['text'], Pt(10), not lb.get('muted'), rgb(t['muted'] if lb.get('muted') else t['accent']), FONT)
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
        for i in range(len(boxes) - 1, -1, -1):
            limit = floor if i == len(boxes) - 1 else boxes[i + 1]['y'] - 8
            if boxes[i]['y'] + boxes[i]['h'] > limit:
                boxes[i]['y'] = limit - boxes[i]['h']
        if boxes and boxes[0]['y'] < top - 24:
            problems.append({'problem': f'too many labels on the {side}; move some to the other side', 'side': side})
        for box in boxes:
            item = box['item']
            tx, ty = px + item['x'] * pw, top + item['y'] * ph
            middle = box['y'] + box['h'] / 2
            edge, elbow = (PAD + COL_W + 4, px - 6) if side == 'left' else (px + pw + COL_GAP - 4, px + pw + 6)
            placed.append({'side': side, 'lines': box['lines'], 'x': PAD if side == 'left' else px + pw + COL_GAP,
                           'y': box['y'], 'h': box['h'], 'points': [(edge, middle), (elbow, middle), (tx, ty)],
                           'target': (tx, ty)})
    for i, one in enumerate(placed):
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
    return turn(p3, p4, p1) * turn(p3, p4, p2) < 0 and turn(p1, p2, p3) * turn(p1, p2, p4) < 0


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
    tr = bool(theme.get('transparent'))
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{drawn["width"]:.0f}" height="{drawn["height"]:.0f}" '
           f'font-family="{FONT}, Arial, sans-serif" font-size="13">']
    if not tr:
        out.append(f'<rect width="100%" height="100%" fill="{c("bg")}"/>')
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
    image = Image.new('RGBA' if tr else 'RGB', (int(s(drawn['width'])), int(s(drawn['height']))), (0, 0, 0, 0) if tr else rgb('bg'))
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
        if not tr and theme['bg'] != 'FFFFFF':
            sheet.background.fill.solid()
            sheet.background.fill.fore_color.rgb = RGBColor.from_string(theme['bg'])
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
            run.font.color.rgb = RGBColor.from_string(theme['text'])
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
    output.parent.mkdir(parents=True, exist_ok=True)
    for colours in (None, 128, 64):
        (image if colours is None else image.quantize(colours)).save(output, optimize=True)
        if output.stat().st_size <= 250 * 1024:
            break
    return {'grid': str(output), 'next': ('Look at the grid once with vision_analyze. For each part, read x across the top '
                                          'and y down the side, as fractions from 0 to 1, and use them as the label x and y '
                                          'in a labelled spec. Do not write the names into the picture.')}
