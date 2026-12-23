"""Build a themed document, reopen it, and report its hash; check how a document looks. Never overwrite.

setup: python3 documents.py setup [--charts]
build: python3 documents.py --format docx|pdf|pptx|xlsx --input spec.json --output out.docx
check: python3 documents.py check out.docx --sheets sheets-folder
"""
import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


TABLE_ROWS = 12  # Data rows on one pptx table slide; the header repeats on each.
HOME = Path('/run/workspace/home')
# Only fonts that the computer has, so LibreOffice does not substitute them.
THEMES = {
    'clean': {'body': 'Liberation Sans', 'heading': 'Liberation Sans', 'accent': '1F4E79', 'soft': 'E8EEF5',
              'text': '222222', 'muted': '5A6270'},
    'classic': {'body': 'Liberation Serif', 'heading': 'Liberation Serif', 'accent': '7A1F2B', 'soft': 'F4ECEC',
                'text': '1E1E1E', 'muted': '5F5A58'},
    'modern': {'body': 'DejaVu Sans', 'heading': 'DejaVu Sans', 'accent': '0F766E', 'soft': 'E6F4F2',
               'text': '1F2933', 'muted': '52606D'},
    'warm': {'body': 'Liberation Sans', 'heading': 'Liberation Serif', 'accent': 'B45309', 'soft': 'FDF3E7',
             'text': '292524', 'muted': '6B5E55'},
}
TONES = {'info': None, 'warning': 'B45309', 'success': '15803D', 'risk': 'B91C1C'}
BLOCKS = {
    'heading': ({'type', 'text'}, {'level'}), 'paragraph': ({'type', 'text'}, set()),
    'bullets': ({'type', 'items'}, set()), 'numbered': ({'type', 'items'}, set()),
    'callout': ({'type', 'text'}, {'title', 'tone'}), 'quote': ({'type', 'text'}, {'source'}),
    'kpis': ({'type', 'items'}, set()), 'table': ({'type', 'rows'}, {'caption'}),
    'image': ({'type', 'path'}, {'caption', 'width'}), 'chart': ({'type', 'kind', 'labels', 'series'}, {'title'}),
    'pagebreak': ({'type'}, set()),
}
SLIDE_KEYS = {'title', 'bullets', 'notes', 'kpis', 'table', 'chart', 'quote', 'image'}
SPEC_KEYS = {'title', 'paragraphs', 'rows', 'slides', 'theme', 'subtitle', 'author', 'date', 'blocks', 'cover'}


def _text(value, limit, name, empty=False):
    if type(value) is not str or len(value) > limit or not (empty or value.strip()):
        raise ValueError(f'invalid {name}')
    return value


def _cells(rows, name='table'):
    if type(rows) is not list or not 1 <= len(rows) <= 10000 or any(type(row) is not list or not 1 <= len(row) <= 64 for row in rows):
        raise ValueError(f'invalid {name}')
    if any(len(row) != len(rows[0]) for row in rows):
        raise ValueError('inconsistent table width')
    if any(type(cell) not in (str, int, float) or type(cell) is float and not math.isfinite(cell)
           or type(cell) is str and len(cell) > 10000 for row in rows for cell in row):
        raise ValueError('invalid table cell')
    return rows


def _items(value, name, limit=50):
    if type(value) is not list or not 1 <= len(value) <= limit:
        raise ValueError(f'invalid {name}')
    return [_text(item, 2000, name) for item in value]


def _kpis(value):
    if type(value) is not list or not 1 <= len(value) <= 6 or any(
            type(item) is not dict or not {'label', 'value'} <= set(item) <= {'label', 'value', 'note'} for item in value):
        raise ValueError('invalid kpis')
    for item in value:
        _text(item['label'], 80, 'kpi label'), _text(item['value'], 40, 'kpi value')
        _text(item.get('note', ''), 120, 'kpi note', empty=True)
    return value


def _chart(value):
    if value['kind'] not in ('bar', 'line', 'pie'):
        raise ValueError('chart kind must be bar, line or pie')
    labels = _items(value['labels'], 'chart labels', 60)
    series = value['series']
    if type(series) is not list or not 1 <= len(series) <= (1 if value['kind'] == 'pie' else 6):
        raise ValueError('invalid chart series')
    for item in series:
        if (type(item) is not dict or set(item) != {'name', 'values'} or type(item['values']) is not list
                or len(item['values']) != len(labels)
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in item['values'])):
            raise ValueError('each chart series needs a name and one finite value per label')
        _text(item['name'], 80, 'series name')
    _text(value.get('title', ''), 200, 'chart title', empty=True)
    return value


def _image(path):
    found = Path(path)
    if not found.is_absolute():
        found = HOME / found
    try:
        found = found.resolve(strict=True)
    except OSError:
        raise ValueError(f'image not found: {path}') from None
    if (HOME.exists() and HOME.resolve() not in found.parents) or not found.is_file() or found.stat().st_size > 10 * 1024 * 1024:
        raise ValueError('an image must be a file of at most 10 MiB in your workspace home')
    if found.suffix.lower() not in ('.png', '.jpg', '.jpeg'):
        raise ValueError('an image must be PNG or JPEG')
    return str(found)


def _block(block):
    if type(block) is not dict or block.get('type') not in BLOCKS:
        raise ValueError('each block needs a known type: ' + ', '.join(BLOCKS))
    required, optional = BLOCKS[block['type']]
    if not required <= set(block) <= required | optional:
        raise ValueError(f"{block['type']} block takes {sorted(required | optional)}")
    kind = block['type']
    if kind in ('heading', 'paragraph', 'callout', 'quote'):
        _text(block['text'], 10000, kind)
        if kind == 'heading' and block.get('level', 1) not in (1, 2, 3):
            raise ValueError('heading level must be 1, 2 or 3')
        if kind == 'callout' and block.get('tone', 'info') not in TONES:
            raise ValueError('callout tone must be ' + ', '.join(TONES))
        _text(block.get('title', block.get('source', '')), 200, 'block title', empty=True)
    elif kind in ('bullets', 'numbered'):
        _items(block['items'], kind)
    elif kind == 'kpis':
        _kpis(block['items'])
    elif kind == 'table':
        _cells(block['rows'])
        _text(block.get('caption', ''), 300, 'caption', empty=True)
    elif kind == 'image':
        block = {**block, 'path': _image(block['path'])}
        _text(block.get('caption', ''), 300, 'caption', empty=True)
        if block.get('width', 1.0) not in (0.5, 0.75, 1.0):
            raise ValueError('image width is 0.5, 0.75 or 1.0 of the page')
    elif kind == 'chart':
        _chart(block)
    return block


def _slide(slide):
    if type(slide) is not dict or not {'title'} <= set(slide) <= SLIDE_KEYS:
        raise ValueError('invalid slides')
    _text(slide['title'], 300, 'slide title')
    if 'bullets' in slide:
        if type(slide['bullets']) is not list or len(slide['bullets']) > 20 or any(
                type(b) is not str or not 1 <= len(b) <= 1000 for b in slide['bullets']):
            raise ValueError('invalid slides')
    _text(slide.get('notes', ''), 10000, 'notes', empty=True)
    if 'kpis' in slide:
        _kpis(slide['kpis'])
    if 'table' in slide:
        _cells(slide['table'])
    if 'chart' in slide:
        if type(slide['chart']) is not dict or not {'kind', 'labels', 'series'} <= set(slide['chart']) <= {'kind', 'labels', 'series', 'title'}:
            raise ValueError('invalid slide chart')
        _chart(slide['chart'])
    if 'quote' in slide:
        _text(slide['quote'], 1000, 'quote')
    if 'image' in slide:
        slide = {**slide, 'image': _image(slide['image'])}
    if sum(key in slide for key in ('bullets', 'kpis', 'table', 'chart', 'quote', 'image')) > 1:
        raise ValueError('a slide holds one of bullets, kpis, table, chart, quote or image')
    return slide


def checked(value):
    """The spec in one form: the simple title, paragraphs and rows, or themed blocks."""
    if type(value) is not dict or 'title' not in value or not set(value) <= SPEC_KEYS:
        raise ValueError('expected title, then paragraphs or blocks, and optional rows, slides, theme, subtitle, '
                         'author, date and cover')
    if 'paragraphs' not in value and 'blocks' not in value:
        raise ValueError('expected paragraphs or blocks')
    _text(value['title'], 500, 'title')
    paragraphs = value.get('paragraphs', [])
    if type(paragraphs) is not list or len(paragraphs) > 1000 or any(type(p) is not str or len(p) > 10000 for p in paragraphs):
        raise ValueError('invalid paragraphs')
    rows = value.get('rows', [])
    if rows:
        _cells(rows)
    if type(value.get('slides', [])) is not list or len(value.get('slides', [])) > 200:
        raise ValueError('invalid slides')
    slides = [_slide(slide) for slide in value.get('slides', [])]
    blocks = value.get('blocks', [])
    if type(blocks) is not list or len(blocks) > 2000:
        raise ValueError('invalid blocks')
    blocks = [_block(block) for block in blocks]
    # The member says "navy"; the theme of that colour is clean.
    theme = {'navy': 'clean', 'blue': 'clean', 'burgundy': 'classic', 'teal': 'modern', 'amber': 'warm'}.get(
        value.get('theme', 'clean'), value.get('theme', 'clean'))
    if theme not in THEMES:
        raise ValueError('theme must be ' + ', '.join(THEMES))
    for key in ('subtitle', 'author', 'date'):
        _text(value.get(key, ''), 300, key, empty=True)
    if type(value.get('cover', bool(blocks))) is not bool:
        raise ValueError('cover is true or false')
    # The simple form is a plain document; paragraphs and rows become blocks after any themed ones.
    blocks += [{'type': 'paragraph', 'text': p} for p in paragraphs if p.strip()]
    if rows:
        blocks.append({'type': 'table', 'rows': rows})
    return {'title': value['title'], 'subtitle': value.get('subtitle', ''), 'author': value.get('author', ''),
            'date': value.get('date', ''), 'theme': THEMES[theme], 'cover': value.get('cover', bool(value.get('blocks'))),
            'blocks': blocks, 'slides': slides, 'paragraphs': paragraphs, 'rows': rows}


def _shown(value):
    """A table value as text: thousands separators from 10,000, so a year such as 2026 stays as it is."""
    if type(value) is int and abs(value) >= 10000:
        return f'{value:,}'
    if type(value) is float and abs(value) >= 10000:
        return f'{value:,.2f}'.rstrip('0').rstrip('.')
    return str(value)


def _numeric_columns(rows):
    return [len(rows) > 1 and all(type(row[j]) in (int, float) for row in rows[1:]) for j in range(len(rows[0]))]


def _font(font, name):
    """Set a font for every script, so the document theme's own font does not replace it."""
    from docx.oxml.ns import qn
    font.name = name
    fonts = font._element.get_or_add_rPr().get_or_add_rFonts()
    for key in ('w:ascii', 'w:hAnsi', 'w:cs', 'w:eastAsia'):
        fonts.set(qn(key), name)
    for key in ('w:asciiTheme', 'w:hAnsiTheme', 'w:cstheme', 'w:eastAsiaTheme'):
        fonts.attrib.pop(qn(key), None)


def _rgb(hex_text):
    return tuple(int(hex_text[i:i + 2], 16) for i in (0, 2, 4))


def _chart_png(chart, theme, folder):
    """A DOCX has no native chart, so a chart becomes a PNG drawn with matplotlib."""
    try:
        import matplotlib
        matplotlib.use('Agg')
        from matplotlib import pyplot
    except ImportError:
        raise ValueError('A chart in a Word or PDF document needs matplotlib: run python3 -m pip install matplotlib') from None
    palette = ['#' + theme['accent'], '#' + theme['muted'], '#94A3B8', '#CBD5E1', '#64748B', '#0F172A']
    figure, axes = pyplot.subplots(figsize=(6.4, 3.4), dpi=200)
    if chart['kind'] == 'pie':
        axes.pie(chart['series'][0]['values'], labels=chart['labels'], colors=palette, startangle=90,
                 wedgeprops={'linewidth': 1, 'edgecolor': 'white'})
        axes.axis('equal')
    else:
        width = 0.8 / len(chart['series'])
        for n, series in enumerate(chart['series']):
            positions = [i + (n - (len(chart['series']) - 1) / 2) * width for i in range(len(chart['labels']))]
            if chart['kind'] == 'bar':
                axes.bar(positions, series['values'], width, label=series['name'], color=palette[n % len(palette)])
            else:
                axes.plot(range(len(chart['labels'])), series['values'], marker='o', label=series['name'],
                          color=palette[n % len(palette)], linewidth=2)
        axes.set_xticks(range(len(chart['labels'])), chart['labels'])
        for side in ('top', 'right'):
            axes.spines[side].set_visible(False)
        axes.grid(axis='y', color='#E5E7EB')
        axes.set_axisbelow(True)
        if len(chart['series']) > 1:
            axes.legend(frameon=False)
    if chart.get('title'):
        axes.set_title(chart['title'], loc='left', fontsize=11, color='#' + theme['text'])
    figure.tight_layout()
    path = Path(folder) / f'chart-{len(list(Path(folder).glob("chart-*.png")))}.png'
    figure.savefig(path)
    pyplot.close(figure)
    return str(path)


def _shade(cell, fill):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    properties = cell._tc.get_or_add_tcPr()
    shading = OxmlElement('w:shd')
    shading.set(qn('w:val'), 'clear')
    shading.set(qn('w:color'), 'auto')
    shading.set(qn('w:fill'), fill)
    properties.append(shading)


def _borders(table, color, inner=True):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    properties = table._tbl.tblPr
    borders = OxmlElement('w:tblBorders')
    for edge in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
        element = OxmlElement(f'w:{edge}')
        visible = edge in ('top', 'bottom', 'insideH') if inner else edge == 'left'
        element.set(qn('w:val'), 'single' if visible else 'nil')
        element.set(qn('w:sz'), '4' if inner else '24')
        element.set(qn('w:color'), color)
        borders.append(element)
    properties.append(borders)


def _page_field(paragraph):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    run = paragraph.add_run()
    for kind, text in (('begin', None), (None, 'PAGE'), ('end', None)):
        if kind:
            element = OxmlElement('w:fldChar')
            element.set(qn('w:fldCharType'), kind)
        else:
            element = OxmlElement('w:instrText')
            element.set(qn('xml:space'), 'preserve')
            element.text = text
        run._r.append(element)


def build_docx(spec, output, scratch):
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
    from docx.shared import Cm, Pt, RGBColor
    theme = spec['theme']
    document = Document()
    for section in document.sections:
        section.top_margin = section.bottom_margin = Cm(2.2)
        section.left_margin = section.right_margin = Cm(2.3)
    styles = document.styles
    normal = styles['Normal']
    _font(normal.font, theme['body'])
    normal.font.size, normal.font.color.rgb = Pt(10.5), RGBColor(*_rgb(theme['text']))
    normal.paragraph_format.space_after, normal.paragraph_format.line_spacing = Pt(6), 1.2
    for level, size in ((1, 18), (2, 14), (3, 12)):
        style = styles[f'Heading {level}']
        _font(style.font, theme['heading'])
        style.font.size, style.font.bold = Pt(size), True
        style.font.color.rgb = RGBColor(*_rgb(theme['accent'] if level < 3 else theme['text']))
        style.paragraph_format.space_before, style.paragraph_format.space_after = Pt(16 if level == 1 else 10), Pt(4)
        style.paragraph_format.keep_with_next = True
    title_style = styles['Title']
    _font(title_style.font, theme['heading'])
    title_style.font.size = Pt(30)
    title_style.font.color.rgb = RGBColor(*_rgb(theme['accent']))
    section = document.sections[0]
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    footer.add_run(spec['title'][:80] + '   ·   ')
    _page_field(footer)
    for run in footer.runs:
        run.font.size, run.font.color.rgb = Pt(8), RGBColor(*_rgb(theme['muted']))
    expected = [spec['title']]
    if spec['cover']:
        section.different_first_page_header_footer = True
        for _ in range(6):
            document.add_paragraph()
        bar = document.add_table(rows=1, cols=1)
        _shade(bar.rows[0].cells[0], theme['accent'])
        bar.rows[0].height = Cm(0.25)
        document.add_paragraph(spec['title'], style='Title')
        if spec['subtitle']:
            run = document.add_paragraph().add_run(spec['subtitle'])
            run.font.size, run.font.color.rgb = Pt(15), RGBColor(*_rgb(theme['muted']))
            expected.append(spec['subtitle'])
        byline = ' · '.join(item for item in (spec['author'], spec['date']) if item)
        if byline:
            run = document.add_paragraph().add_run(byline)
            run.font.size, run.font.color.rgb = Pt(10.5), RGBColor(*_rgb(theme['muted']))
            expected.append(byline)
        document.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
    else:
        document.add_paragraph(spec['title'], style='Title')
        # A one-page document has no cover, and its subtitle was dropped without a word.
        for text, size in ((spec['subtitle'], 13), (' · '.join(item for item in (spec['author'], spec['date']) if item), 9.5)):
            if text:
                run = document.add_paragraph().add_run(text)
                run.font.size, run.font.color.rgb = Pt(size), RGBColor(*_rgb(theme['muted']))
                expected.append(text)
    for block in spec['blocks']:
        kind = block['type']
        if kind == 'heading':
            document.add_heading(block['text'], block.get('level', 1))
            expected.append(block['text'])
        elif kind == 'paragraph':
            document.add_paragraph(block['text'])
            expected.append(block['text'])
        elif kind in ('bullets', 'numbered'):
            for item in block['items']:
                document.add_paragraph(item, style='List Bullet' if kind == 'bullets' else 'List Number')
                expected.append(item)
        elif kind in ('callout', 'quote'):
            box = document.add_table(rows=1, cols=1)
            box.alignment = WD_TABLE_ALIGNMENT.CENTER
            cell = box.rows[0].cells[0]
            colour = TONES.get(block.get('tone', 'info')) or theme['accent']
            _shade(cell, theme['soft'])
            _borders(box, colour, inner=False)
            paragraph = cell.paragraphs[0]
            label = block.get('title') if kind == 'callout' else None
            if label:
                run = paragraph.add_run(label)
                run.bold, run.font.color.rgb = True, RGBColor(*_rgb(colour))
                expected.append(label)
                paragraph = cell.add_paragraph()
            run = paragraph.add_run(block['text'])
            run.italic = kind == 'quote'
            expected.append(block['text'])
            if kind == 'quote' and block.get('source'):
                source = cell.add_paragraph().add_run('— ' + block['source'])
                source.font.size, source.font.color.rgb = Pt(9), RGBColor(*_rgb(theme['muted']))
                expected.append('— ' + block['source'])
            document.add_paragraph()
        elif kind == 'kpis':
            cards = document.add_table(rows=1, cols=len(block['items']))
            cards.alignment = WD_TABLE_ALIGNMENT.CENTER
            for cell, item in zip(cards.rows[0].cells, block['items'], strict=True):
                _shade(cell, theme['soft'])
                value = cell.paragraphs[0].add_run(item['value'])
                value.bold, value.font.size, value.font.color.rgb = True, Pt(20), RGBColor(*_rgb(theme['accent']))
                label = cell.add_paragraph().add_run(item['label'])
                label.font.size = Pt(9)
                expected += [item['value'], item['label']]
                if item.get('note'):
                    note = cell.add_paragraph().add_run(item['note'])
                    note.font.size, note.font.color.rgb = Pt(8), RGBColor(*_rgb(theme['muted']))
                    expected.append(item['note'])
            document.add_paragraph()
        elif kind == 'table':
            rows = block['rows']
            table = document.add_table(rows=0, cols=len(rows[0]))
            _borders(table, 'D0D5DD')
            numeric = _numeric_columns(rows)
            for index, row in enumerate(rows):
                cells = table.add_row().cells
                for column, (cell, value) in enumerate(zip(cells, row, strict=True)):
                    cell.text = _shown(value)
                    run = cell.paragraphs[0].runs[0] if cell.paragraphs[0].runs else None
                    if run is not None:
                        run.font.size = Pt(9.5)
                    if numeric[column]:
                        cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
                    if index == 0:
                        _shade(cell, theme['accent'])
                        if run is not None:
                            run.bold, run.font.color.rgb = True, RGBColor(255, 255, 255)
                    elif index % 2 == 0:
                        _shade(cell, theme['soft'])
            if len(rows) > 1:
                from docx.oxml import OxmlElement
                from docx.oxml.ns import qn
                header = table.rows[0]._tr.get_or_add_trPr()
                repeat = OxmlElement('w:tblHeader')
                repeat.set(qn('w:val'), 'true')
                header.append(repeat)
            expected += [_shown(value) for row in rows for value in row if str(value)]
            if block.get('caption'):
                run = document.add_paragraph().add_run(block['caption'])
                run.font.size, run.font.color.rgb = Pt(9), RGBColor(*_rgb(theme['muted']))
                expected.append(block['caption'])
        elif kind in ('image', 'chart'):
            path = block['path'] if kind == 'image' else _chart_png(block, theme, scratch)
            width = section.page_width - section.left_margin - section.right_margin
            document.add_picture(path, width=int(width * block.get('width', 1.0)))
            caption = block.get('caption') if kind == 'image' else None
            if caption:
                run = document.add_paragraph().add_run(caption)
                run.font.size, run.font.color.rgb = Pt(9), RGBColor(*_rgb(theme['muted']))
                expected.append(caption)
        elif kind == 'pagebreak':
            document.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
    document.core_properties.title = spec['title']
    if spec['author']:
        document.core_properties.author = spec['author']
    document.save(output)
    reopened = Document(output)
    text = '\n'.join([p.text for p in reopened.paragraphs]
                     + [cell.text for t in reopened.tables for row in t.rows for cell in row.cells])
    missing = [item for item in expected if item not in text]
    if missing:
        raise ValueError(f'DOCX content validation failed: {missing[0][:60]!r} is missing')
    return {'paragraphs': len(reopened.paragraphs), 'tables': len(reopened.tables),
            'pictures': len(reopened.inline_shapes)}


def build_pptx(spec, output):
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Inches, Pt
    theme = spec['theme']
    accent, muted, text_colour, soft = (RGBColor(*_rgb(theme[k])) for k in ('accent', 'muted', 'text', 'soft'))
    white = RGBColor(255, 255, 255)
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)
    width, height = deck.slide_width, deck.slide_height
    blank = deck.slide_layouts[6]
    margin = Inches(0.7)
    expected = []

    def box(slide, left, top, w, h, text, size, *, bold=False, colour=text_colour, font=theme['body'], align=None):
        frame = slide.shapes.add_textbox(left, top, w, h).text_frame
        frame.word_wrap = True
        for index, line in enumerate(text.split('\n')):
            paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
            run = paragraph.add_run()
            run.text = line
            run.font.size, run.font.bold, run.font.name, run.font.color.rgb = Pt(size), bold, font, colour
            if align is not None:
                paragraph.alignment = align
        return frame

    def titled(title, number):
        slide = deck.slides.add_slide(blank)
        bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(0.18), height)
        bar.fill.solid()
        bar.fill.fore_color.rgb = accent
        bar.line.fill.background()
        box(slide, margin, Inches(0.45), width - 2 * margin, Inches(1.0), title, 28, bold=True, font=theme['heading'],
            colour=accent)
        box(slide, width - Inches(1.6), height - Inches(0.55), Inches(1.0), Inches(0.35), str(number), 10,
            colour=muted, align=PP_ALIGN.RIGHT)
        expected.append(title)
        return slide

    def kpi_cards(slide, items, top):
        gap = Inches(0.3)
        card = int((width - 2 * margin - gap * (len(items) - 1)) / len(items))
        for n, item in enumerate(items):
            left = margin + n * (card + gap)
            shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, left, top, card, Inches(2.2))
            shape.fill.solid()
            shape.fill.fore_color.rgb = soft
            shape.line.fill.background()
            box(slide, left + Inches(0.25), top + Inches(0.3), card - Inches(0.5), Inches(1.0), item['value'], 36,
                bold=True, colour=accent, font=theme['heading'])
            box(slide, left + Inches(0.25), top + Inches(1.3), card - Inches(0.5), Inches(0.8),
                item['label'] + ('\n' + item['note'] if item.get('note') else ''), 13)
            expected.extend([item['value'], item['label']] + ([item['note']] if item.get('note') else []))

    def table_shape(slide, rows, top):
        shape = slide.shapes.add_table(len(rows), len(rows[0]), margin, top, width - 2 * margin,
                                       Inches(0.4) * len(rows))
        table = shape.table
        numeric = _numeric_columns(rows)
        for i, row in enumerate(rows):
            for j, value in enumerate(row):
                cell = table.cell(i, j)
                cell.text = _shown(value)
                run = cell.text_frame.paragraphs[0].runs[0] if cell.text_frame.paragraphs[0].runs else None
                if run is not None:
                    run.font.size, run.font.name, run.font.bold = Pt(12), theme['body'], i == 0
                    run.font.color.rgb = white if i == 0 else text_colour
                if numeric[j]:
                    cell.text_frame.paragraphs[0].alignment = PP_ALIGN.RIGHT
                cell.fill.solid()
                cell.fill.fore_color.rgb = accent if i == 0 else (soft if i % 2 == 0 else white)
        expected.extend(_shown(value) for row in rows for value in row if str(value))

    def chart_shape(slide, chart, top):
        data = CategoryChartData()
        data.categories = chart['labels']
        for series in chart['series']:
            data.add_series(series['name'], series['values'])
        kind = {'bar': XL_CHART_TYPE.COLUMN_CLUSTERED, 'line': XL_CHART_TYPE.LINE_MARKERS, 'pie': XL_CHART_TYPE.PIE}[chart['kind']]
        graphic = slide.shapes.add_chart(kind, margin, top, width - 2 * margin, height - top - Inches(0.8), data).chart
        graphic.has_legend = len(chart['series']) > 1 or chart['kind'] == 'pie'
        if graphic.has_legend:
            graphic.legend.position, graphic.legend.include_in_layout = XL_LEGEND_POSITION.BOTTOM, False
        if chart.get('title'):
            graphic.has_title = True
            graphic.chart_title.text_frame.text = chart['title']
        if chart['kind'] != 'pie':
            for n, plot in enumerate(graphic.plots[0].series):
                colour = accent if n == 0 else muted
                if chart['kind'] == 'bar':
                    plot.format.fill.solid()
                    plot.format.fill.fore_color.rgb = colour
                else:
                    plot.format.line.color.rgb = colour

    cover = deck.slides.add_slide(blank)
    band = cover.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, width, height)
    band.fill.solid()
    band.fill.fore_color.rgb = accent
    band.line.fill.background()
    box(cover, Inches(1.0), Inches(2.4), width - Inches(2.0), Inches(1.6), spec['title'], 44, bold=True,
        colour=white, font=theme['heading'])
    expected.append(spec['title'])
    under = spec['subtitle'] or '\n'.join(spec['paragraphs'])
    byline = ' · '.join(item for item in (spec['author'], spec['date']) if item)
    if under:
        box(cover, Inches(1.0), Inches(4.1), width - Inches(2.0), Inches(1.4), under, 20, colour=white)
        expected.append(under.split('\n')[0])
    if byline:
        box(cover, Inches(1.0), height - Inches(1.2), width - Inches(2.0), Inches(0.5), byline, 14, colour=white)
        expected.append(byline)
    number = 1
    for item in spec['slides']:
        number += 1
        slide = titled(item['title'], number)
        top = Inches(1.7)
        if item.get('bullets'):
            frame = slide.shapes.add_textbox(margin, top, width - 2 * margin, height - top - Inches(0.8)).text_frame
            frame.word_wrap = True
            for index, text in enumerate(item['bullets']):
                paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
                run = paragraph.add_run()
                run.text = '•  ' + text
                run.font.size = Pt(22 if len(item['bullets']) <= 4 else 18)
                run.font.name, run.font.color.rgb = theme['body'], text_colour
                paragraph.space_after = Pt(14)
                expected.append(text)
        elif item.get('kpis'):
            kpi_cards(slide, item['kpis'], Inches(2.4))
        elif item.get('table'):
            table_shape(slide, item['table'], top)
        elif item.get('chart'):
            chart_shape(slide, item['chart'], top)
        elif item.get('quote'):
            box(slide, Inches(1.4), Inches(2.4), width - Inches(2.8), Inches(3.0), '“' + item['quote'] + '”', 30,
                colour=accent, font=theme['heading'])
            expected.append(item['quote'])
        elif item.get('image'):
            picture = slide.shapes.add_picture(item['image'], margin, top, height=height - top - Inches(0.8))
            if picture.width > width - 2 * margin:
                ratio = (width - 2 * margin) / picture.width
                picture.width, picture.height = int(picture.width * ratio), int(picture.height * ratio)
        if item.get('notes'):
            slide.notes_slide.notes_text_frame.text = item['notes']
    rows = spec['rows']
    if rows:
        header, data = rows[0], rows[1:] or [[''] * len(rows[0])]
        parts = [data[i:i + TABLE_ROWS] for i in range(0, len(data), TABLE_ROWS)]
        for index, part in enumerate(parts, 1):
            number += 1
            heading = spec['title'] if len(parts) == 1 else f"{spec['title']} ({index} of {len(parts)})"
            table_shape(titled(heading, number), [header, *part], Inches(1.7))
    deck.save(output)
    reopened = Presentation(output)
    text = '\n'.join(shape.text_frame.text for slide in reopened.slides for shape in slide.shapes if shape.has_text_frame)
    text += '\n' + '\n'.join(cell.text for slide in reopened.slides for shape in slide.shapes if shape.has_table
                             for row in shape.table.rows for cell in row.cells)
    missing = [item for item in expected if item not in text]
    if missing:
        raise ValueError(f'pptx content validation failed: {missing[0][:60]!r} is missing')
    return {'slides': len(reopened.slides)}


def build_xlsx(spec, output):
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    theme = spec['theme']
    book = Workbook()
    summary = book.active
    summary.title = 'Summary'
    lines = [spec['title'], *spec['paragraphs']]
    for i, text in enumerate(lines, 1):
        cell = summary.cell(i, 1, text)
        cell.data_type = 's'
        cell.alignment = Alignment(wrap_text=True, vertical='top')
        cell.font = Font(name=theme['heading'] if i == 1 else theme['body'], bold=i == 1, size=16 if i == 1 else 11,
                         color=theme['accent'] if i == 1 else theme['text'])
    summary.column_dimensions['A'].width = 100
    rows = spec['rows']
    table = book.create_sheet('Data')
    for i, row in enumerate(rows, 1):
        for j, value in enumerate(row, 1):
            cell = table.cell(i, j, value)
            if type(value) is str:
                cell.data_type = 's'  # Untrusted strings never become formulas.
            cell.font = Font(name=theme['body'], bold=i == 1, color='FFFFFF' if i == 1 else theme['text'])
            if type(value) is int and abs(value) >= 10000:
                cell.number_format = '#,##0'
            if i == 1:
                cell.fill = PatternFill('solid', fgColor=theme['accent'])
            elif i % 2 == 1:
                cell.fill = PatternFill('solid', fgColor=theme['soft'])
    if rows:
        table.freeze_panes = 'A2'
        table.auto_filter.ref = f'A1:{get_column_letter(len(rows[0]))}{len(rows)}'
        for j in range(1, len(rows[0]) + 1):
            longest = max(len(str(row[j - 1])) for row in rows[:500])
            table.column_dimensions[get_column_letter(j)].width = min(60, max(10, longest + 2))
    book.save(output)
    reopened = load_workbook(output)
    if [reopened['Summary'].cell(i, 1).value or '' for i in range(1, len(lines) + 1)] != lines:
        raise ValueError('spreadsheet summary validation failed')
    for i, row in enumerate(rows, 1):
        for j, expected in enumerate(row, 1):
            cell = reopened['Data'].cell(i, j)
            actual = '' if cell.value is None else cell.value
            if actual != expected or cell.data_type == 'f':
                raise ValueError('spreadsheet table validation failed')
    structure = {'sheets': reopened.sheetnames, 'data_rows': len(rows)}
    reopened.close()
    return structure


def _office():
    found = shutil.which('soffice') or shutil.which('libreoffice')
    if found is None:
        raise ValueError('LibreOffice (soffice) is not on this computer, so it cannot make or check a PDF')
    return found


def to_pdf(source, folder):
    """LibreOffice renders a Word, PowerPoint or Excel file to PDF, with a private profile."""
    profile = Path(folder) / 'lo-profile'
    command = [_office(), f'-env:UserInstallation=file://{profile}', '--headless', '--norestore',
               '--convert-to', 'pdf', '--outdir', str(folder), str(source)]
    done = subprocess.run(command, capture_output=True, text=True, timeout=180)
    produced = Path(folder) / (Path(source).stem + '.pdf')
    if done.returncode != 0 or not produced.is_file():
        raise ValueError('LibreOffice could not render the file: ' + (done.stderr or done.stdout)[-300:])
    return produced


def _needs(*modules):
    """The agent once skipped setup, and check stopped on a missing pypdfium2. A missing package is now
    installed when it is needed, with the same constraints as setup."""
    import importlib.util
    if all(importlib.util.find_spec(name) is not None for name in modules):
        return
    setup(charts='matplotlib' in modules)
    missing = [PACKAGES.get(name, name) for name in modules if importlib.util.find_spec(name) is None]
    if missing:
        raise ValueError('These packages could not be installed: ' + ', '.join(missing) + '. Say so, and stop.')


def generate(value, kind, output):
    spec = checked(value)
    _needs(*({'docx': ('docx',), 'pdf': ('docx', 'pypdf'), 'xlsx': ('openpyxl',), 'pptx': ('pptx',)}.get(kind, ()))
           + (('matplotlib',) if kind in ('docx', 'pdf') and any(b['type'] == 'chart' for b in spec['blocks']) else ()))
    destination = Path(output)
    if kind not in ('pdf', 'docx', 'xlsx', 'pptx'):
        raise ValueError('unsupported format')
    if spec['slides'] and kind != 'pptx':
        raise ValueError('slides need the pptx format')
    if kind == 'xlsx' and any(block['type'] not in ('paragraph', 'table') for block in spec['blocks']):
        raise ValueError('blocks need the docx, pdf or pptx format; a spreadsheet takes title, paragraphs and rows')
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)  # The agent's Documents folder, made on first use
    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix='.document-', suffix='.' + kind, delete=False) as pending:
        output = Path(pending.name)
    try:
        with tempfile.TemporaryDirectory(prefix='.document-work-', dir=destination.parent) as scratch:
            if kind == 'docx':
                structure = build_docx(spec, output, scratch)
            elif kind == 'pdf':
                # A PDF is the Word file as LibreOffice prints it, so both look the same.
                source = Path(scratch) / 'document.docx'
                build_docx(spec, source, scratch)
                shutil.copyfile(to_pdf(source, scratch), output)
                from pypdf import PdfReader
                reader = PdfReader(output)
                extracted = re.sub(r'\s+', '', ''.join(page.extract_text() or '' for page in reader.pages))
                if not reader.pages or re.sub(r'\s+', '', spec['title']) not in extracted:
                    raise ValueError('PDF content validation failed')
                structure = {'pages': len(reader.pages)}
            elif kind == 'xlsx':
                structure = build_xlsx(spec, output)
            else:
                structure = build_pptx(spec, output)
        # NamedTemporaryFile creates 0600; a delivered document is an
        # ordinary file the owner may share, so it is published 0644.
        output.chmod(0o644)
        data = output.read_bytes()
        os.link(output, destination)  # Atomic publication refuses a concurrent existing target.
        return {'file': str(destination), 'format': kind, 'bytes': len(data),
                'sha256': hashlib.sha256(data).hexdigest(), 'validated': True, **structure,
                'next': f'Run the check command on {destination.name} and look at its sheets before you deliver it.'}
    finally:
        output.unlink(missing_ok=True)


# vision_analyze takes at most four images a turn, each up to 1,024 pixels a side and 256 KiB base64 (<= 192 KiB raw, ADR 0238).
SHEETS, SHEET_SIDE, SHEET_BYTES, PER_SHEET = 4, 1024, 180 * 1024, 4
NUMBER = re.compile(r'(?<![\w.])[-+]?[$€£]?\d[\d,]*(?:\.\d+)?%?')


def _sheet(images, path):
    """Up to four pages in a two-by-two grid, as one PNG within the image limits. Each page has a grey
    "page N" label below it, outside the page, so the label is never taken for part of the document."""
    from PIL import Image, ImageDraw
    cell, label = SHEET_SIDE // 2 - 12, 22
    sheet = Image.new('RGB', (SHEET_SIDE, SHEET_SIDE), (236, 239, 243))
    draw = ImageDraw.Draw(sheet)
    for index, (number, image) in enumerate(images):
        image = image.convert('RGB')
        image.thumbnail((cell, cell - label))
        x = 8 + (index % 2) * (cell + 16) + (cell - image.width) // 2
        y = 8 + (index // 2) * (cell + 16) + (cell - label - image.height) // 2
        sheet.paste(image, (x, y))
        draw.rectangle([x - 1, y - 1, x + image.width, y + image.height], outline=(150, 156, 166))
        draw.text((x, y + image.height + 6), f'page {number}', fill=(110, 116, 128))
    for colours in (None, 128, 64, 32):
        candidate = sheet if colours is None else sheet.quantize(colours)
        candidate.save(path, optimize=True)
        if path.stat().st_size <= SHEET_BYTES:
            return
    raise ValueError('a page sheet is too large to show')


def check(source, sheets_folder):
    """Render a document as LibreOffice prints it, lay its pages out for vision_analyze, and list problems."""
    _needs('pypdfium2', 'PIL')
    import pypdfium2
    source = Path(source)
    if not source.is_file() or source.suffix.lower() not in ('.pdf', '.docx', '.pptx', '.xlsx'):
        raise ValueError('check a .pdf, .docx, .pptx or .xlsx file')
    sheets_folder = Path(sheets_folder)
    sheets_folder.mkdir(parents=True, exist_ok=True)
    problems, numbers, sheets = [], [], []
    with tempfile.TemporaryDirectory(prefix='.document-check-') as scratch:
        pdf = source if source.suffix.lower() == '.pdf' else to_pdf(source, scratch)
        prose = source.suffix.lower() in ('.pdf', '.docx')
        document = pypdfium2.PdfDocument(str(pdf))
        pages = len(document)
        show = list(range(pages)) if pages <= SHEETS * PER_SHEET else (
            list(range(SHEETS * PER_SHEET - 2)) + [pages - 2, pages - 1])
        rendered = []
        for index in range(pages):
            page = document[index]
            width, height = page.get_size()
            text_page = page.get_textpage()
            text = text_page.get_text_range()
            words = len(text.split())
            pictures = any(obj.type == 3 for obj in page.get_objects())  # 3 is an image object.
            if words < 15 and not pictures and not (index == 0 and pages > 1):
                problems.append({'page': index + 1, 'problem': 'nearly empty page', 'words': words})
            outside = 0
            for n in range(text_page.count_chars()):
                left, bottom, right, top = text_page.get_charbox(n)
                if right > width + 1 or left < -1 or bottom < -1 or top > height + 1:
                    outside += 1
            if outside:
                problems.append({'page': index + 1, 'problem': 'text runs off the page', 'characters': outside})
            lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
            # A footer line (page number) is last; the line before it ends the body.
            body_end = [line for line in lines[-3:] if not re.fullmatch(r'.*·\s*\d+|\d+', line)]
            last = body_end[-1] if body_end else ''
            if prose and 0 < index < pages - 1 and 0 < len(last) < 70 and not last.endswith(('.', ':', ';', '?', '!', ')')) \
                    and last[:1].isupper() and not NUMBER.fullmatch(last):
                problems.append({'page': index + 1, 'problem': 'a short line, maybe a heading, ends the page',
                                 'text': last[:70]})
            for found in NUMBER.finditer(text):
                if len(numbers) < 80 and len(found.group().strip('$€£%+-')) > 1:
                    context = ' '.join(text[max(0, found.start() - 40):found.end() + 20].split())
                    numbers.append({'page': index + 1, 'number': found.group(), 'context': context})
            if index in show:
                rendered.append((index + 1, page.render(scale=min(1.5, 900 / max(width, height))).to_pil()))
            text_page.close()
            page.close()
        document.close()
        stem = re.sub(r'[^A-Za-z0-9_-]+', '-', source.stem)[:40] or 'document'
        for start in range(0, len(rendered), PER_SHEET):
            part = rendered[start:start + PER_SHEET]
            path = sheets_folder / f'{stem}-pages-{part[0][0]}-{part[-1][0]}.png'
            _sheet(part, path)
            sheets.append(str(path))
    return {'file': str(source), 'pages': pages, 'sheets': sheets,
            'pages_not_shown': [n + 1 for n in range(pages) if n not in show], 'problems': problems,
            'numbers': numbers,
            'next': ('Look at each sheet with vision_analyze; the grey "page N" below a page is the sheet\'s label, not part of the document. Fix what looks wrong: crowded or empty pages, text '
                     'that overflows a box, a heading alone at the foot of a page, and colours that are hard to read. '
                     'Check every number against its source. Fix every problem, build a new file, and check it again.')}


PACKAGES = {'docx': 'python-docx', 'pptx': 'python-pptx', 'openpyxl': 'openpyxl', 'pypdf': 'pypdf', 'PIL': 'pillow',
            'pypdfium2': 'pypdfium2', 'matplotlib': 'matplotlib'}


def pinned(frozen):
    """Each package that is already installed, at its version, as pip constraint lines."""
    return [line.strip() for line in frozen.splitlines()
            if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9.+!_-]+', line.strip())]


def setup(charts=False):
    """Install only the missing packages. A plain install of matplotlib on a computer also installed newer
    copies of packages that the computer's own tools use; the constraints keep each one at its version."""
    import importlib.util
    wanted = [name for name in PACKAGES if name != 'matplotlib' or charts]
    missing = [PACKAGES[name] for name in wanted if importlib.util.find_spec(name) is None]
    result = {'office': shutil.which('soffice') is not None, 'installed': missing}
    if missing:
        frozen = subprocess.run([sys.executable, '-m', 'pip', 'freeze', '--all'], capture_output=True, text=True,
                                timeout=120).stdout
        with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False) as handle:
            handle.write('\n'.join(pinned(frozen)) + '\n')
        try:
            done = subprocess.run([sys.executable, '-m', 'pip', 'install', '--quiet', '-c', handle.name, *missing],
                                  capture_output=True, text=True, timeout=900)
        finally:
            os.unlink(handle.name)
        if done.returncode != 0:
            raise ValueError('pip could not install ' + ', '.join(missing) + ': ' + (done.stderr or done.stdout)[-400:])
        importlib.invalidate_caches()
    result['ready'] = [name for name in wanted if importlib.util.find_spec(name) is None] == []
    result['next'] = ('Build the file.' if result['ready'] and result['office'] else
                      'Say which package or LibreOffice is missing, and stop.')
    return result


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ['setup']:
        print(json.dumps(setup('--charts' in argv[1:]), separators=(',', ':')))
        return 0
    if argv[:1] == ['check']:
        parser = argparse.ArgumentParser(description='Render a document and list its problems.')
        parser.add_argument('command')
        parser.add_argument('file', type=Path)
        parser.add_argument('--sheets', type=Path, required=True)
        args = parser.parse_args(argv)
        print(json.dumps(check(args.file, args.sheets), ensure_ascii=False, separators=(',', ':')))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--format', required=True, choices=('pdf', 'docx', 'xlsx', 'pptx'))
    parser.add_argument('--input', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args(argv)
    if args.input.stat().st_size > 1024 * 1024:
        parser.error('input exceeds 1 MiB')
    print(json.dumps(generate(json.loads(args.input.read_text()), args.format, args.output), separators=(',', ':')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
