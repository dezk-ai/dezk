"""Third-party notices for the About box (ADR 0178 amendment 2026-10-20).

The page lists the open-source parts that the web pages send to the browser,
each with its licence. It is static text for any signed-in member, and it shows
nothing about the company, the member, or the deployment.
"""
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.templatetags.static import static
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .views import selected

MIT = 'MIT License'
OFL = 'SIL Open Font License 1.1'


def notices():
    """(group, [(name, version, use, copyright, licence, licence link or None)])."""
    return [
        ('Fonts', [
            ('IBM Plex Sans Condensed', '', 'Page text', 'Copyright © 2017 IBM Corp. with Reserved Font Name "Plex"',
             OFL, static('tenancy/operator-fonts/plex-OFL.txt')),
            ('JetBrains Mono', '', 'Numbers, times, and code', 'Copyright 2020 The JetBrains Mono Project Authors',
             OFL, static('tenancy/operator-fonts/jetbrains-OFL.txt')),
            ('Noto Sans', '2.004', 'The Standard font style', 'Copyright 2015 Google LLC',
             OFL, static('tenancy/operator-fonts/noto-OFL.txt')),
        ]),
        ('Images', [
            ('LobeHub Icons (@lobehub/icons-static-svg)', '1.95.1', 'Model family logos', 'Copyright (c) 2023 LobeHub',
             MIT, None),
        ]),
        ('Software', [
            ('Hermes Agent', '0.22.5', 'The agent runtime in each computer', 'Copyright (c) 2025 Nous Research', MIT,
             'https://github.com/NousResearch/hermes-agent/blob/main/LICENSE'),
            ('React and React DOM', '19.3.0', 'The web pages', 'Copyright (c) Meta Platforms, Inc. and affiliates.', MIT, None),
            ('Scheduler', '0.28.0', 'The web pages', 'Copyright (c) Meta Platforms, Inc. and affiliates.', MIT, None),
            ('TanStack Virtual', '3.14.13', 'Long lists', 'Copyright (c) 2021-present Tanner Linsley', MIT, None),
            # Mermaid and the parts it bundles load only for a diagram in a Markdown preview (ADR 0145, 2026-10-20).
            ('Mermaid', '12.3.0', 'Diagrams in Markdown file previews', 'Copyright (c) 2014 - 2022 Knut Sveidqvist', MIT, None),
            ('DOMPurify', '3.4.17', 'Diagram text checks', '(c) Cure53 and other contributors',
             'Apache License 2.0 or Mozilla Public License 2.0', 'https://github.com/cure53/DOMPurify/blob/3.4.17/LICENSE'),
            ('D3 and its modules', '7.9.0', 'Diagram drawing', 'Copyright 2010-2023 Mike Bostock', 'ISC License',
             'https://github.com/d3/d3/blob/v7.9.0/LICENSE'),
            ('d3-ease', '3.0.1', 'Diagram drawing', 'Copyright 2010-2021 Mike Bostock; Copyright 2001 Robert Penner',
             'BSD 3-Clause License', 'https://github.com/d3/d3-ease/blob/v3.0.1/LICENSE'),
            ('d3-sankey', '0.12.3', 'Sankey diagrams', 'Copyright 2015, Mike Bostock', 'BSD 3-Clause License',
             'https://github.com/d3/d3-sankey/blob/v0.12.3/LICENSE'),
            ('Chevrotain', '13.2.0', 'Diagram parsing', 'Copyright the Chevrotain authors', 'Apache License 2.0',
             'https://www.apache.org/licenses/LICENSE-2.0'),
            ('elkjs', '0.12.1', 'ELK diagram layout', 'Copyright the Eclipse Layout Kernel authors', 'Eclipse Public License 2.0',
             'https://www.eclipse.org/legal/epl-2.0/'),
            ('KaTeX', '0.18.10', 'Formulas in diagrams', 'Copyright (c) 2013-2020 Khan Academy and other contributors', MIT, None),
            ('Cytoscape.js', '3.34.4', 'Diagram layout', 'Copyright (c) 2016-2026, The Cytoscape Consortium.', MIT, None),
            ('Other Mermaid parts', '', 'Diagrams', 'The authors of @braintree/sanitize-url, @iconify/utils, @mermaid-js/parser, '
             '@upsetjs/venn.js, cose-base, cytoscape-cose-bilkent, cytoscape-fcose, dagre-d3-es, dayjs, es-toolkit, khroma, '
             'layout-base, lodash-es, marked, roughjs, stylis, ts-dedent and uuid', MIT, None),
            # The Word and Excel parsers and the parts they bundle load only for such a file preview.
            ('Mammoth', '1.13.0', 'Word file previews', 'Copyright (c) 2013, Michael Williamson', 'BSD 2-Clause License',
             'https://github.com/mwilliamson/mammoth.js/blob/1.13.0/LICENSE'),
            ('SheetJS Community Edition (xlsx)', '0.20.3', 'Excel file previews', 'Copyright (C) 2012-present SheetJS LLC',
             'Apache License 2.0', 'https://www.apache.org/licenses/LICENSE-2.0'),
            ('JSZip', '3.10.2', 'Word file previews', 'Copyright (c) 2009-2016 Stuart Knightley, David Duponchel, '
             'Franz Buchinger, António Afonso', MIT, None),
            ('pako', '1.0.11', 'Word file previews', 'Copyright (C) 2014-2017 by Vitaly Puzrin and Andrei Tuputcyn',
             'MIT License and zlib License', 'https://github.com/nodeca/pako/blob/1.0.11/LICENSE'),
            ('@xmldom/xmldom', '0.8.15', 'Word file previews', 'Copyright 2019 - present Christopher J. Brody and other '
             'contributors', MIT, None),
            ('Underscore.js', '1.13.8', 'Word file previews', 'Copyright (c) 2009-2022 Jeremy Ashkenas, '
             'Julian Gonggrijp, and DocumentCloud and Investigative Reporters & Editors', MIT, None),
            ('Other Mammoth parts', '', 'Word file previews', 'The authors of base64-js, core-util-is, immediate, '
             'isarray, lie, process-nextick-args, readable-stream, safe-buffer, setimmediate, string_decoder, '
             'util-deprecate and xmlbuilder (MIT License); inherits (ISC License); dingbat-to-unicode, duck, lop and '
             'option (BSD 2-Clause License)', 'MIT, ISC and BSD 2-Clause Licenses', None),
            # The source-code highlighter loads only for a code preview.
            ('Prism', '1.30.0', 'Source-code previews', 'Copyright (c) 2012 Lea Verou', MIT, None),
            ('es-module-lexer', '3.0.6', 'Interactive pages', 'Copyright (C) 2018-2022 Guy Bedford', MIT, None),
            ('noVNC', '1.7.0', 'The computer screen in the browser', 'Copyright (C) 2022 The noVNC authors',
             'Mozilla Public License 2.0', 'https://www.mozilla.org/en-US/MPL/2.0/'),
            ('Django', '5.2.20', 'The web server', 'Copyright (c) Django Software Foundation and individual contributors.',
             'BSD 3-Clause License', 'https://github.com/django/django/blob/main/LICENSE'),
        ]),
    ]


@never_cache
@login_required
@require_GET
def third_party_notices(request):
    return render(request, 'tenancy/about_notices.html', {'selected': selected(request), 'notices': notices()})
