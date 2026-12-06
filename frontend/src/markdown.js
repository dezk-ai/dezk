import {MAX_DIAGRAMS, MAX_DIAGRAM_SOURCE, otherHost} from './markdown-document';
// A fenced code block opens with three or more backticks or tildes and closes with at least as many of the same
// mark. Read-aloud (read-aloud.tsx) keeps such a block silent with the same rules.
export const FENCE_OPEN = /^(\s*)(`{3,}|~{3,})([^`]*)$/;
export const FENCE_CLOSE = /^\s*(`{3,}|~{3,})\s*$/;
export const fenceCloses = (line, mark) => {
    const close = FENCE_CLOSE.exec(line);
    return !!close && close[1][0] === mark[0] && close[1].length >= mark.length;
};

export function markdown(text, sourceLinks = new Map()) {
        // The answer as the page shows it: headings, bullets and bold from the
        // bot's plain text, built as nodes (never model-provided HTML).
        // HTTP(S) links preserve their destination and open without an opener.
        const lines = String(text).split('\n');
        if (!lines.some(line => /^(#{1,4} |[-*] |\|.*\||`{3,}|~{3,})/.test(line.trim()) || /\*\*[^*\n]+\*\*|https?:\/\/|\uE000source|\[[^\]\n]+\]\([a-z][a-z0-9+.-]*:|`[^`\n]+`/i.test(line))) return null;
        const root = document.createDocumentFragment();
        let list = null, paragraph = null, table = null;
        const cells = line => line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim());
        const isRule = line => /^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?$/.test(line.trim());
        const appendLink = (target, destination, label) => {
            let url;
            try { url = new URL(destination); } catch (_) { return false; }
            if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return false;
            const link = document.createElement('a');
            link.href = url.href;
            link.textContent = label ? label + otherHost(label, url.href) : url.host;
            link.title = url.href;
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
            target.append(link);
            return true;
        };
        const appendSource = (target, part) => {
            const source = sourceLinks.get(part);
            if (!source) return false;
            const link = document.createElement('a');
            link.href = source.target;
            link.textContent = source.label;
            link.addEventListener('click', event => {
                event.preventDefault();
                // The source card opens at the link when the page has one.
                if (!link.dispatchEvent(new CustomEvent('platform-citation', {bubbles: true, cancelable: true,
                    detail: {target: source.target}}))) return;
                const record = document.getElementById(source.target.slice(1));
                if (!record) return;
                for (let detail = record.closest('details'); detail; detail = detail.parentElement?.closest('details')) detail.open = true;
                record.scrollIntoView({block: 'nearest'});
                record.querySelector('summary')?.focus();
            });
            target.append(link);
            return true;
        };
        const inline = (target, value) => {
            // Balanced parentheses in ordinary link paths are supported; raw
            // HTML, executable schemes, and credential-bearing URLs stay text.
            // A link to any other scheme ("tel:", "mailto:")
            // keeps only its label, as plain text; it never shows as raw Markdown.
            // A code span is text: no link, bold or URL inside it is active. An
            // automatic link ends before a backtick, so `https://host` never
            // links to the host "host`".
            const tokens = /(`+)(?!`)(.+?)(?<!`)\1(?!`)|\uE000source[^\uE001\n]*\uE001|\*\*[^*]+\*\*|\[([^\]\n]+)\]\((https?:\/\/(?:[^\s<>()`]|\([^\s<>()`]*\))+)\)|\[([^\]\n]+)\]\([a-z][a-z0-9+.-]*:[^\s<>()]*\)|https?:\/\/[^\s<>"\[\]`]+/gi;
            let offset = 0;
            for (const match of value.matchAll(tokens)) {
                target.append(value.slice(offset, match.index));
                const part = match[0];
                if (match[1] !== undefined) {
                    const code = document.createElement('code');
                    // A host-verified source marker inside the span stays a source link.
                    const body = /^ .*\S.* $/.test(match[2]) ? match[2].slice(1, -1) : match[2];
                    let from = 0;
                    for (const marker of body.matchAll(/\uE000source[^\uE001\n]*\uE001/g)) {
                        code.append(body.slice(from, marker.index));
                        if (!appendSource(code, marker[0])) code.append(marker[0]);
                        from = marker.index + marker[0].length;
                    }
                    code.append(body.slice(from));
                    target.append(code);
                } else if (part.startsWith('\uE000source')) {
                    if (!appendSource(target, part)) target.append(part);
                } else if (part.startsWith('**')) {

                    const bold = document.createElement('strong');
                    inline(bold, part.slice(2, -2)); target.append(bold);
                } else if (match[3] !== undefined) {
                    if (!appendLink(target, match[4], match[3])) target.append(part);
                } else if (match[5] !== undefined) {
                    target.append(match[5]);
                } else {
                    let destination = part.replace(/[.,;:!?]+$/, '');
                    while (destination.endsWith(')') && (destination.match(/\)/g) || []).length > (destination.match(/\(/g) || []).length)
                        destination = destination.slice(0, -1);
                    if (appendLink(target, destination)) target.append(part.slice(destination.length));
                    else target.append(part);
                }
                offset = match.index + part.length;
            }
            target.append(value.slice(offset));
        };
        const flush = () => { paragraph = null; };
        let fence = null;
        for (const raw of lines) {
            // A fenced code block: its lines are text, with their indentation,
            // up to the closing fence or the end of the answer.
            if (fence) {
                if (fenceCloses(raw, fence.mark)) { fence = null; continue; }
                const strip = raw.slice(0, fence.indent).trim() ? 0 : fence.indent;
                fence.code.append((fence.code.firstChild ? '\n' : '') + raw.slice(strip));
                continue;
            }
            const open = FENCE_OPEN.exec(raw);
            if (open) {
                const pre = document.createElement('pre'), code = document.createElement('code');
                const language = open[3].trim().split(/\s+/)[0];
                if (language) code.dataset.language = language;
                pre.append(code);
                // A `mermaid` block is drawn by drawDiagrams once the answer is complete; until
                // then, and when it cannot be drawn, its code shows, as in a Markdown file.
                if (language.toLowerCase() === 'mermaid') {
                    const box = document.createElement('div'); box.className = 'md-diagram'; box.dataset.state = 'source';
                    box.append(pre); root.append(box);
                } else root.append(pre);
                fence = {mark: open[2], indent: open[1].length, code};
                table = null; list = null; flush();
                continue;
            }
            const line = raw.trim();
            // A pipe table: a header row, an optional rule row, body rows; each
            // cell's inline marks apply, and it ends at the first non-row line.
            if (line.startsWith('|') && line.includes('|', 1)) {
                if (isRule(line)) continue;
                if (!table) {
                    const wrap = document.createElement('div'); wrap.className = 'md-wrap';
                    table = document.createElement('table'); table.className = 'md-table'; wrap.append(table); root.append(wrap); list = null; flush();
                }
                const row = document.createElement('tr');
                const header = table.rows.length === 0;
                for (const cell of cells(line)) {
                    const td = document.createElement(header ? 'th' : 'td'); inline(td, cell);
                    // Short cells (references, dates, branches) stay on one line; long
                    // prose cells wrap, so a column never breaks a word like a commit hash.
                    if (!header && cell.length > 40) td.className = 'wide';
                    row.append(td);
                }
                table.append(row);
                continue;
            }
            table = null;
            const bullet = /^[-*] (.*)$/.exec(line), heading = /^#{1,4} (.*)$/.exec(line);
            if (bullet) {
                if (!list) { list = document.createElement('ul'); root.append(list); }
                const item = document.createElement('li'); inline(item, bullet[1]); list.append(item); flush(); continue;
            }
            list = null;
            if (heading) { const h = document.createElement('p'); h.className = 'h'; inline(h, heading[1]); root.append(h); flush(); continue; }
            if (!line) { flush(); continue; }
            if (!paragraph) { paragraph = document.createElement('p'); root.append(paragraph); } else paragraph.append(document.createElement('br'));
            inline(paragraph, line);
        }
        // The same limits as a Markdown file: at most MAX_DIAGRAMS drawings, each of bounded source.
        [...root.querySelectorAll('.md-diagram')].forEach((box, index) => {
            const source = box.querySelector('code').textContent;
            if (index >= MAX_DIAGRAMS || !source.trim() || source.length > MAX_DIAGRAM_SOURCE) box.replaceWith(...box.childNodes);
        });
        return root;
    }
