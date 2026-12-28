/* A Markdown file as a document: the CommonMark blocks that files use, built as DOM nodes.
 * The owner (2026-10-20): the file preview showed headings, rules and numbered lists as
 * plain lines, because it used the chat answer renderer, which knows bullets, bold and
 * pipe tables only. This renderer is for file previews; chat answers keep their own.
 * It never parses HTML: raw HTML stays text. Links open only http(s) and mailto
 * destinations, without an opener. Images are never loaded; their alternative text
 * shows instead. Deep nesting and very long paragraphs stay plain text. */

import {startDownload} from './download-feedback';
import {paneRoom} from './pane-spec';
import {openBeside} from './pane-state';
import {scrollBehavior} from './reduced-motion';

const MAX_DEPTH = 12;
const MAX_INLINE = 20000;
// Mermaid diagrams (owner, 2026-10-20): at most this many per document, each at most this long.
// A block beyond either limit stays a code block.
export const MAX_DIAGRAMS = 20;
export const MAX_DIAGRAM_SOURCE = 50000;
let diagrams = 0;

const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([^`\s]*)[^`]*$/;
const ATX = /^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$/;
const BREAK = /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/;
const QUOTE = /^ {0,3}> ?(.*)$/;
const ITEM = /^( {0,3})([-*+]|(\d{1,9})([.)]))(?:([ \t]+)(.*))?$/;
const SETEXT = /^ {0,3}(=+|-+)[ \t]*$/;
const TABLE_RULE = /^ {0,3}\|?[ \t]*:?-+:?[ \t]*(\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$/;

const element = <K extends keyof HTMLElementTagNameMap>(tag: K, className = '') => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  return node;
};
// Leading columns, a tab counting as four.
const indentOf = (line: string) => line.match(/^[ \t]*/)![0].replace(/\t/g, '    ').length;
const blank = (line: string) => !line.trim();
const stripIndent = (line: string, width: number) => {
  let i = 0, column = 0;
  while (i < line.length && column < width && (line[i] === ' ' || line[i] === '\t')) {column += line[i] === '\t' ? 4 : 1; i++;}
  return line.slice(i);
};

/* Inline marks: code spans, links, autolinks, strong, emphasis, strikethrough and escapes. */
function safeUrl(value: string): string | null {
  let url: URL;
  try {url = new URL(value);} catch (_) {return null;}
  if (!['http:', 'https:', 'mailto:'].includes(url.protocol) || url.username || url.password) return null;
  return url.href;
}
// A label that reads as the address of another host gets the real host after it.
export function otherHost(label: string, href: string): string {
  const shown = label.trim().match(/^(?:https?:\/\/)?((?:[a-z0-9-]+\.)+[a-z][a-z0-9-]+)(?=[:\/?#]|$)/i);
  const bare = (host: string) => host.toLowerCase().replace(/^www\./, '');
  const url = new URL(href);
  return shown && url.hostname && bare(shown[1]) !== bare(url.hostname) ? ` (${url.host})` : '';
}
function link(target: Node, destination: string, label: (into: Node) => void, title = '') {
  const href = safeUrl(destination);
  if (!href) {label(target); return;}
  const a = element('a');
  a.href = href; a.title = title || href; a.target = '_blank'; a.rel = 'noopener noreferrer';
  label(a);
  const other = otherHost(a.textContent || '', href);
  if (other) a.appendChild(document.createTextNode(other));
  target.appendChild(a);
}
const PUNCTUATION = '!"#$%&\'()*+,-./:;<=>?@[\\]^_`{|}~';
const LINK = /\[((?:[^\[\]\n]|\[[^\[\]\n]*\])*)\]\(\s*<?((?:[^\s<>()]|\([^\s<>()]*\))*)>?(?:\s+"([^"\n]*)")?\s*\)/y;
const IMAGE = /!\[((?:[^\[\]\n]|\[[^\[\]\n]*\])*)\]\(\s*<?(?:[^\s<>()]|\([^\s<>()]*\))*>?(?:\s+"[^"\n]*")?\s*\)/y;
const AUTOLINK = /<((?:https?:\/\/|mailto:)[^\s<>]+)>/y;
const BARE = /https?:\/\/[^\s<>"\[\]]+/y;

export function inline(target: Node, value: string) {
  if (value.length > MAX_INLINE) {target.appendChild(document.createTextNode(value)); return;}
  let text = '';
  const flush = () => {if (text) {target.appendChild(document.createTextNode(text)); text = '';}};
  const at = (pattern: RegExp, i: number) => {pattern.lastIndex = i; return pattern.exec(value);};
  for (let i = 0; i < value.length;) {
    const c = value[i];
    if (c === '\\' && i + 1 < value.length && PUNCTUATION.includes(value[i + 1])) {text += value[i + 1]; i += 2; continue;}
    if (c === '\n') {
      // A hard break is two trailing spaces or a backslash; otherwise lines join with a space.
      if (text.endsWith('  ')) {text = text.replace(/ +$/, ''); flush(); target.appendChild(element('br'));}
      else if (text.endsWith('\\')) {text = text.slice(0, -1); flush(); target.appendChild(element('br'));}
      else text = text.replace(/ +$/, '') + ' ';
      i++; continue;
    }
    if (c === '`') {
      const run = value.slice(i).match(/^`+/)![0];
      const end = value.indexOf(run, i + run.length);
      if (end > 0 && value[end + run.length] !== '`') {
        flush();
        const code = element('code');
        let content = value.slice(i + run.length, end).replace(/\n/g, ' ');
        if (/^ .*[^ ].* $/.test(content)) content = content.slice(1, -1);
        code.textContent = content;
        target.appendChild(code);
        i = end + run.length; continue;
      }
      text += run; i += run.length; continue;
    }
    if (c === '!' && value[i + 1] === '[') {
      const image = at(IMAGE, i);
      if (image) {
        // Images are not loaded from a file preview; the alternative text shows in their place.
        flush();
        const alt = element('span', 'md-image');
        alt.textContent = image[1] ? `[image: ${image[1]}]` : '[image]';
        target.appendChild(alt);
        i += image[0].length; continue;
      }
    }
    if (c === '[') {
      const match = at(LINK, i);
      if (match) {flush(); link(target, match[2], into => inline(into, match[1]), match[3]); i += match[0].length; continue;}
    }
    if (c === '<') {
      const match = at(AUTOLINK, i);
      if (match) {flush(); link(target, match[1], into => into.appendChild(document.createTextNode(match[1]))); i += match[0].length; continue;}
    }
    if (c === 'h' && (i === 0 || /[\s(]/.test(value[i - 1]))) {
      const match = at(BARE, i);
      if (match) {
        let destination = match[0].replace(/[.,;:!?]+$/, '');
        while (destination.endsWith(')') && (destination.match(/\)/g) || []).length > (destination.match(/\(/g) || []).length)
          destination = destination.slice(0, -1);
        flush(); link(target, destination, into => into.appendChild(document.createTextNode(destination)));
        i += destination.length; continue;
      }
    }
    if (c === '*' || c === '_' || c === '~') {
      const run = value.slice(i).match(c === '~' ? /^~~/ : c === '*' ? /^\*{1,2}/ : /^_{1,2}/)?.[0];
      const before = value[i - 1] ?? ' ', after = value[i + (run?.length ?? 1)] ?? ' ';
      // An opening mark is followed by text; `_` does not open inside a word.
      if (run && !/\s/.test(after) && !(c === '_' && /[\p{L}\p{N}]/u.test(before))) {
        let end = value.indexOf(run, i + run.length + 1);
        while (end > 0 && (/\s/.test(value[end - 1]) || value[end + run.length] === c
          || (c === '_' && /[\p{L}\p{N}]/u.test(value[end + run.length] ?? '')))) end = value.indexOf(run, end + 1);
        if (end > 0) {
          flush();
          const node = element(c === '~' ? 'del' : run.length === 2 ? 'strong' : 'em');
          inline(node, value.slice(i + run.length, end));
          target.appendChild(node);
          i = end + run.length; continue;
        }
      }
      text += run ?? c; i += (run ?? c).length; continue;
    }
    text += c; i++;
  }
  flush();
}

/* Blocks. */
type Item = {marker: string; ordered: boolean; start: number; lines: string[]; blankAfter: boolean};

function startsBlock(line: string, inParagraph: boolean) {
  if (FENCE.test(line) || BREAK.test(line) || QUOTE.test(line)) return true;
  const atx = ATX.exec(line);
  if (atx) return true;
  const item = ITEM.exec(line);
  if (!item) return false;
  // As in CommonMark, an empty item or an ordered item other than 1 does not interrupt a paragraph.
  if (inParagraph && (!item[6]?.trim() || (item[3] !== undefined && item[3] !== '1'))) return false;
  return true;
}
const cells = (line: string) => {
  const trimmed = line.trim().replace(/^\|/, '').replace(/(?<!\\)\|$/, '');
  return trimmed.split(/(?<!\\)\|/).map(cell => cell.trim().replace(/\\\|/g, '|'));
};

function blocks(target: Node, lines: string[], depth: number) {
  if (depth > MAX_DEPTH) {
    const pre = element('pre', 'md-plain'); pre.textContent = lines.join('\n'); target.appendChild(pre); return;
  }
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (blank(line)) {i++; continue;}
    // Fenced code: everything to the closing fence, as text.
    const fence = FENCE.exec(line);
    if (fence && !(fence[1][0] === '`' && line.slice(line.indexOf(fence[1]) + fence[1].length).includes('`'))) {
      const indent = indentOf(line), body: string[] = [];
      i++;
      while (i < lines.length) {
        const close = lines[i].match(/^ {0,3}(`{3,}|~{3,})[ \t]*$/);
        if (close && close[1][0] === fence[1][0] && close[1].length >= fence[1].length) {i++; break;}
        body.push(stripIndent(lines[i], indent)); i++;
      }
      const pre = element('pre'), code = element('code');
      if (fence[2]) code.dataset.language = fence[2];
      code.textContent = body.join('\n');
      pre.appendChild(code);
      // A `mermaid` block is drawn later by drawDiagrams; until then, and when it cannot be
      // drawn, its code shows.
      if (fence[2].toLowerCase() === 'mermaid' && code.textContent.trim() && code.textContent.length <= MAX_DIAGRAM_SOURCE
          && diagrams < MAX_DIAGRAMS) {
        diagrams++;
        const box = element('div', 'md-diagram');
        box.dataset.state = 'source';
        box.appendChild(pre); target.appendChild(box);
      } else target.appendChild(pre);
      continue;
    }
    // Indented code.
    if (indentOf(line) >= 4) {
      const body: string[] = [];
      while (i < lines.length && (blank(lines[i]) || indentOf(lines[i]) >= 4)) {body.push(stripIndent(lines[i], 4)); i++;}
      while (body.length && blank(body.at(-1)!)) body.pop();
      const pre = element('pre'), code = element('code');
      code.textContent = body.join('\n');
      pre.appendChild(code); target.appendChild(pre);
      continue;
    }
    const atx = ATX.exec(line);
    if (atx) {
      const heading = element(`h${atx[1].length}` as 'h1');
      inline(heading, (atx[2] || '').trim());
      target.appendChild(heading); i++; continue;
    }
    if (BREAK.test(line)) {target.appendChild(element('hr')); i++; continue;}
    if (QUOTE.test(line)) {
      const body: string[] = [];
      while (i < lines.length && !blank(lines[i])) {
        const quoted = QUOTE.exec(lines[i]);
        if (quoted) body.push(quoted[1]);
        else if (startsBlock(lines[i], true)) break;
        else body.push(lines[i]); // A lazy continuation line of the quoted paragraph.
        i++;
      }
      const alert = CALLOUT.exec(body[0] ?? '');
      if (alert) {target.appendChild(callout(alert[1].toLowerCase() as CalloutKind, alert[2].trim(), body.slice(1), depth)); continue;}
      const quote = element('blockquote');
      blocks(quote, body, depth + 1);
      target.appendChild(quote);
      continue;
    }
    if (ITEM.test(line)) {i = list(target, lines, i, depth); continue;}
    // A pipe table: a header row, then a rule row with the same cells.
    if (line.includes('|') && i + 1 < lines.length && TABLE_RULE.test(lines[i + 1]) && lines[i + 1].includes('-')
        && cells(lines[i + 1]).length === cells(line).length) {
      const align = cells(lines[i + 1]).map(cell => cell.startsWith(':') && cell.endsWith(':') ? 'center' : cell.endsWith(':') ? 'right' : cell.startsWith(':') ? 'left' : '');
      const wrap = element('div', 'md-wrap'), table = element('table', 'md-table');
      const head = element('thead'), body = element('tbody');
      const row = (source: string, header: boolean) => {
        const tr = element('tr');
        const values = cells(source);
        align.forEach((side, column) => {
          const cell = element(header ? 'th' : 'td');
          if (side) cell.style.textAlign = side;
          inline(cell, values[column] ?? '');
          tr.appendChild(cell);
        });
        return tr;
      };
      head.appendChild(row(line, true));
      i += 2;
      while (i < lines.length && !blank(lines[i]) && lines[i].includes('|') && !startsBlock(lines[i], false)) {body.appendChild(row(lines[i], false)); i++;}
      table.append(head, body); readable(table, align); wrap.appendChild(table); target.appendChild(wrap);
      continue;
    }
    // A paragraph, or a setext heading when an `=` or `-` line follows it.
    const text: string[] = [line.trim()];
    i++;
    let level = 0;
    while (i < lines.length && !blank(lines[i])) {
      const setext = SETEXT.exec(lines[i]);
      if (setext) {level = setext[1][0] === '=' ? 1 : 2; i++; break;}
      if (startsBlock(lines[i], true)) break;
      text.push(lines[i].replace(/^[ \t]+/, '')); i++;
    }
    const node = level ? element(level === 1 ? 'h1' : 'h2') : element('p');
    inline(node, text.join('\n').replace(/\s+$/, ''));
    target.appendChild(node);
  }
}

/* One list: consecutive items of one kind. Their content is parsed again as blocks. */
function list(target: Node, lines: string[], start: number, depth: number) {
  const first = ITEM.exec(lines[start])!;
  const ordered = first[3] !== undefined, kind = ordered ? first[4] : first[2];
  const items: Item[] = [];
  let i = start;
  while (i < lines.length) {
    const match = ITEM.exec(lines[i]);
    if (!match || (match[3] !== undefined) !== ordered || (ordered ? match[4] : match[2]) !== kind || BREAK.test(lines[i])) break;
    const content = match[6] ?? '';
    const spaces = (match[5] ?? ' ').replace(/\t/g, '    ').length;
    // The content column: after the marker and its spaces, or one space when the item starts with code.
    const width = match[1].length + match[2].length + (spaces > 4 || !content ? 1 : spaces);
    const item: Item = {marker: match[2], ordered, start: ordered ? Number(match[3]) : 1,
      lines: [spaces > 4 ? ' '.repeat(spaces - 1) + content : content], blankAfter: false};
    i++;
    let sawBlank = false;
    while (i < lines.length) {
      const next = lines[i];
      if (blank(next)) {sawBlank = true; item.lines.push(''); i++; continue;}
      if (indentOf(next) >= width) {item.lines.push(stripIndent(next, width)); sawBlank = false; i++; continue;}
      // A lazy continuation line of the item's paragraph; a new item at this level ends the item.
      if (!sawBlank && !ITEM.test(next) && !startsBlock(next, true)) {item.lines.push(next.trim()); i++; continue;}
      break;
    }
    while (item.lines.length > 1 && blank(item.lines.at(-1)!)) {item.lines.pop(); item.blankAfter = true;}
    items.push(item);
    if (sawBlank && (i >= lines.length || !ITEM.test(lines[i]))) break;
  }
  // A list is loose when a blank line separates its items or the blocks of one item.
  const loose = items.slice(0, -1).some(item => item.blankAfter)
    || items.some(item => item.lines.some((line, n) => blank(line) && n > 0 && n < item.lines.length - 1));
  const node = element(ordered ? 'ol' : 'ul');
  if (ordered && items[0].start !== 1) (node as HTMLOListElement).start = items[0].start;
  let tasks = 0, done = 0;
  for (const item of items) {
    const li = element('li');
    // A task item, `[ ]` or `[x]`, shows a checkbox that only shows its state.
    const task = TASK.exec(item.lines[0]);
    if (task) item.lines[0] = item.lines[0].slice(task[0].length);
    blocks(li, item.lines, depth + 1);
    if (task) {
      // Agent-todo also writes [~] in progress, [-] canceled and [?] suggested; a canceled item is not counted.
      const mark = task[1].toLowerCase(), box = element('input', 'md-check');
      box.type = 'checkbox'; box.disabled = true; box.checked = mark === 'x'; box.indeterminate = mark === '~';
      li.classList.add('md-task', ...({x: ['md-done'], '~': ['md-doing'], '-': ['md-canceled'], '?': ['md-suggested']}[mark] || []));
      if (mark !== '-') {tasks++; if (mark === 'x') done++;}
      li.prepend(box);
    }
    if (!loose) for (const paragraph of [...li.children].filter(child => child.tagName === 'P')) paragraph.replaceWith(...paragraph.childNodes);
    node.appendChild(li);
  }
  if (node.querySelector(':scope > .md-task')) {
    node.classList.add('md-tasks');
    if (tasks > 1) {const count = element('p', 'md-task-count'); count.textContent = `${done} of ${tasks} done`; target.appendChild(count);}
  }
  target.appendChild(node);
  return i;
}

/** A Markdown document as nodes, for a file preview. */
export function markdownDocument(text: string): DocumentFragment {
  const root = document.createDocumentFragment();
  diagrams = 0;
  const lines = String(text).replace(/\r\n?/g, '\n').split('\n');
  const card = properties(lines);
  if (!card) blocks(root, lines, 0);
  else {
    blocks(root, lines.slice(0, card.start), 0);
    root.appendChild(card.node);
    blocks(root, lines.slice(card.end), 0);
  }
  contents(root);
  return root;
}

/* Owner, 2026-11-16: a document with at least CONTENTS_MIN section headings (levels 2 and 3) starts
 * with a contents list and a reading time. Each entry is a button that scrolls to its heading: the page
 * routes on the address hash, so the list uses no links and adds no element ids. */
export const CONTENTS_MIN = 4;
const WORDS_PER_MINUTE = 200;
function contents(root: DocumentFragment) {
  const headings = [...root.children].filter(node => node.tagName === 'H2' || node.tagName === 'H3') as HTMLElement[];
  if (headings.length < CONTENTS_MIN) return;
  const nav = element('nav', 'md-toc');
  nav.setAttribute('aria-label', 'Contents');
  const words = (root.textContent || '').split(/\s+/).filter(Boolean).length;
  const head = element('p', 'md-toc-head');
  head.textContent = `Contents · ${Math.max(1, Math.round(words / WORDS_PER_MINUTE))} min read`;
  const list = element('ol');
  for (const heading of headings) {
    const item = element('li', heading.tagName === 'H3' ? 'md-toc-sub' : '');
    const button = element('button', 'md-toc-link');
    button.type = 'button';
    button.textContent = heading.textContent;
    button.addEventListener('click', () => {
      heading.tabIndex = -1;
      heading.scrollIntoView({block: 'start', behavior: scrollBehavior()});
      heading.focus({preventScroll: true});
    });
    item.appendChild(button);
    list.appendChild(item);
  }
  nav.append(head, list);
  // After the title and its property card, when the document starts with them.
  let after: Element | null = null;
  const first = root.firstElementChild;
  if (first?.tagName === 'H1') after = first.nextElementSibling?.classList.contains('md-props') ? first.nextElementSibling : first;
  else if (first?.classList.contains('md-props')) after = first;
  if (after) after.after(nav); else root.prepend(nav);
}

/* Owner, 2026-11-16: GitHub alerts. A quote whose first line is `[!NOTE]`, `[!TIP]`, `[!IMPORTANT]`,
 * `[!WARNING]` or `[!CAUTION]` is a callout; text after the marker is its title. Task items are `[ ]` or `[x]`. */
const CALLOUT = /^\s*\[!(note|tip|important|warning|caution)\][ \t]*(.*)$/i;
const TASK = /^\[([ xX~?-])\][ \t]+/;
type CalloutKind = 'note' | 'tip' | 'important' | 'warning' | 'caution';
const CALLOUTS: Record<CalloutKind, {label: string; icon: string}> = {
  note: {label: 'Note', icon: 'M10 2.5a7.5 7.5 0 1 0 0 15a7.5 7.5 0 1 0 0-15z M10 9v5 M10 6.5h.01'},
  tip: {label: 'Tip', icon: 'M7.5 14.5h5 M8 17h4 M10 2.5a5 5 0 0 0-3 9c.6.5 1 1.2 1 2v1h4v-1c0-.8.4-1.5 1-2a5 5 0 0 0-3-9z'},
  important: {label: 'Important', icon: 'M3 3.5h14v10H8l-4 3v-3H3z M10 6v4 M10 12h.01'},
  warning: {label: 'Warning', icon: 'M10 3l8 14H2z M10 8v4 M10 14.5h.01'},
  caution: {label: 'Caution', icon: 'M7 2.5h6l4.5 4.5v6L13 17.5H7L2.5 13V7z M10 6.5v4.5 M10 13.5h.01'},
};
function callout(kind: CalloutKind, title: string, body: string[], depth: number) {
  const box = element('div', 'md-callout');
  box.dataset.kind = kind;
  box.setAttribute('role', 'note');
  const head = element('p', 'md-callout-title');
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  for (const [name, value] of Object.entries({viewBox: '0 0 20 20', width: '16', height: '16', fill: 'none', stroke: 'currentColor',
    'stroke-width': '1.75', 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true'})) svg.setAttribute(name, value);
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  path.setAttribute('d', CALLOUTS[kind].icon);
  svg.appendChild(path);
  const label = element('span');
  inline(label, title || CALLOUTS[kind].label);
  head.append(svg, label);
  box.appendChild(head);
  blocks(box, body, depth + 1);
  return box;
}

/* Owner, 2026-11-16: a document's record fields as a property card. Either YAML front matter
 * (`---` lines around `key: value` lines, the first line of the file), or two or more `Key: value` lines,
 * plain or as bullets, at the top of the file or right under its first heading. Other front matter shows as it is. */
const PROPERTY = /^(?:[-*+][ \t]+)?([A-Za-z][\w .\/&()'-]{0,39}?):[ \t]+(\S.*)$/;
const FRONT_PROPERTY = /^([A-Za-z_][\w .-]{0,39}?):[ \t]*(.*)$/;
export const MAX_PROPERTIES = 40;
function properties(lines: string[]): {start: number; end: number; node: HTMLElement} | null {
  const card = (pairs: [string, string][]) => {
    const list = element('dl', 'md-props');
    for (const [key, value] of pairs) {
      const term = element('dt'), detail = element('dd');
      term.textContent = key;
      const text = value.trim().replace(/^(["'])(.*)\1$/, '$2');
      if (/^(|-|–|—|n\/a|none)$/i.test(text)) detail.classList.add('md-empty');
      inline(detail, text || '-');
      list.append(term, detail);
    }
    return list;
  };
  if (/^---[ \t]*$/.test(lines[0] ?? '')) {
    const close = lines.slice(1, MAX_PROPERTIES * 4).findIndex(line => /^(---|\.\.\.)[ \t]*$/.test(line));
    if (close < 0) return null;
    const pairs: [string, string][] = [];
    for (const line of lines.slice(1, close + 1)) {
      if (blank(line) || /^\s*#/.test(line)) continue;
      const item = /^\s+-[ \t]+(.*)$/.exec(line), pair = FRONT_PROPERTY.exec(line);
      if (item && pairs.length) pairs.at(-1)![1] += (pairs.at(-1)![1] ? ', ' : '') + item[1].trim();
      else if (pair) pairs.push([pair[1], pair[2]]);
      else return null;
    }
    return pairs.length && pairs.length <= MAX_PROPERTIES ? {start: 0, end: close + 2, node: card(pairs)} : null;
  }
  let at = lines.findIndex(line => !blank(line));
  if (at < 0) return null;
  if (/^ {0,3}# /.test(lines[at])) {at++; while (at < lines.length && blank(lines[at])) at++;}
  const pairs: [string, string][] = [];
  let end = at;
  while (end < lines.length && pairs.length < MAX_PROPERTIES) {
    const pair = PROPERTY.exec(lines[end]);
    if (!pair) break;
    pairs.push([pair[1], pair[2]]); end++;
  }
  // The run must end the block, and its lines must agree on bullets or none.
  if (pairs.length < 2 || (end < lines.length && !blank(lines[end]))) return null;
  const bullets = lines.slice(at, end).map(line => /^[-*+][ \t]/.test(line));
  if (bullets.some(value => value !== bullets[0])) return null;
  return {start: at, end, node: card(pairs)};
}

/* Owner, 2026-11-16: tables that agents write read better. Presentation only; the cells keep their text.
 * - A column whose filled cells are all numbers aligns right with even digits, unless the rule row aligns it.
 * - A column of short values without spaces, such as dates and amounts, does not wrap; an email cuts off with
 *   its whole text in the cell's tooltip.
 * - A Stage, Status or State column shows its values as chips, in a tone for the closed set of words below.
 * - A table of 2 to 200 rows sorts by a column when its header is chosen; numbers sort as numbers. */
const NUMBER = /^[-+(]?[$€£¥]?\d[\d,]*(\.\d+)?%?\)?$/;
const EMPTY = /^(|-|–|—|n\/a)$/i;
const STATUS_HEAD = /^(stage|status|state)$/i;
const TONES: Record<string, string> = {won: 'green', done: 'green', complete: 'green', completed: 'green', signed: 'green', paid: 'green', active: 'green',
  lost: 'rose', cancelled: 'rose', canceled: 'rose', blocked: 'rose', failed: 'rose', overdue: 'rose', declined: 'rose',
  proposal: 'indigo', negotiation: 'indigo', 'in progress': 'indigo', sent: 'indigo', pending: 'indigo',
  qualified: 'violet', review: 'violet', 'in review': 'violet', draft: 'violet',
  lead: 'olive', new: 'olive', open: 'olive', todo: 'olive', 'to do': 'olive', waiting: 'olive'};
export const MAX_SORT_ROWS = 200;
const numberOf = (text: string) => {
  const value = Number(text.replace(/[$€£¥,%+\s]/g, '').replace(/^\((.*)\)$/, '-$1'));
  return Number.isFinite(value) ? value : null;
};

function readable(table: HTMLTableElement, align: string[]) {
  const rows = [...table.tBodies[0].rows], heads = [...table.tHead!.rows[0].cells];
  const numeric: boolean[] = [];
  heads.forEach((head, column) => {
    const cells = rows.map(row => row.cells[column]).filter(Boolean);
    const filled = cells.filter(cell => !EMPTY.test(cell.textContent!.trim()));
    numeric[column] = filled.length > 0 && filled.every(cell => NUMBER.test(cell.textContent!.trim()));
    const short = filled.length > 0 && filled.every(cell => !/\s/.test(cell.textContent!.trim()) && cell.textContent!.trim().length <= 16);
    const status = STATUS_HEAD.test(head.textContent!.trim());
    for (const cell of [head, ...cells]) {
      if (numeric[column]) { cell.classList.add('md-num'); if (!align[column]) cell.style.textAlign = 'right'; }
      else if (short) cell.classList.add('md-nowrap');
    }
    for (const cell of cells) {
      const text = cell.textContent!.trim();
      if (EMPTY.test(text)) { if (text) cell.classList.add('md-empty'); continue; }
      if (/^\S+@\S+\.\S+$/.test(text)) { cell.classList.add('md-clip'); cell.title = text; }
      if (status && cell.childNodes.length === 1 && cell.firstChild!.nodeType === Node.TEXT_NODE) {
        const chip = element('span', 'md-chip');
        chip.textContent = text;
        const tone = TONES[text.toLowerCase()];
        if (tone) chip.dataset.tone = tone;
        cell.replaceChildren(chip);
      }
    }
  });
  if (rows.length < 2 || rows.length > MAX_SORT_ROWS) return;
  heads.forEach((head, column) => {
    const button = element('button', 'md-sort');
    button.type = 'button';
    button.append(...head.childNodes);
    button.title = 'Sort by this column';
    head.replaceChildren(button);
    button.addEventListener('click', () => {
      const ascending = head.getAttribute('aria-sort') !== 'ascending';
      for (const other of heads) other.removeAttribute('aria-sort');
      head.setAttribute('aria-sort', ascending ? 'ascending' : 'descending');
      const key = (row: HTMLTableRowElement) => row.cells[column]?.textContent!.trim() ?? '';
      const sorted = [...table.tBodies[0].rows].sort((a, b) => {
        const left = key(a), right = key(b);
        // Empty cells go last in both directions.
        if (EMPTY.test(left) || EMPTY.test(right)) return Number(EMPTY.test(left)) - Number(EMPTY.test(right));
        const order = numeric[column] ? (numberOf(left) ?? 0) - (numberOf(right) ?? 0)
          : left.localeCompare(right, undefined, {numeric: true, sensitivity: 'base'});
        return ascending ? order : -order;
      });
      table.tBodies[0].append(...sorted);
    });
  });
}

/* Mermaid diagrams. The renderer is a separate chunk (vite.workers.config.ts --mode mermaid) that loads only
 * when a document has a diagram. It runs Mermaid in strict mode and returns a checked SVG as an
 * image URL; the SVG never joins this page's DOM (see mermaid-entry.ts). A drawing is kept by
 * its source and colours, so a live refresh with the same source draws nothing again, and a
 * changed diagram keeps its earlier image until the new one is ready. */
type Renderer = typeof import('./mermaid-entry');
type Palette = import('./mermaid-entry').Palette;
type Drawn = import('./mermaid-entry').Drawing | {failed: true};
declare const __MERMAID_ENTRY__: string;
const FAILED = 'This diagram could not be drawn.';
// The chunk sits beside the chat bundle; a bundle placed inline (tests) uses the static path.
const bundleScript = typeof document !== 'undefined' ? document.currentScript as HTMLScriptElement | null : null;
const assets = bundleScript?.src ? new URL('.', bundleScript.src).href : '';
/** The address of a chunk built beside the chat bundle (the Mermaid renderer, the office worker). */
export const chatAsset = (path: string) => new URL(path, assets || new URL('/static/tenancy/chat-assets/', location.href)).href;
let renderer: Promise<Renderer> | null = null;
function loadRenderer(): Promise<Renderer> {
  const url = chatAsset(__MERMAID_ENTRY__);
  renderer ??= (import(/* @vite-ignore */ url) as Promise<Renderer>).catch(error => {renderer = null; throw error;});
  return renderer;
}
const drawings = new Map<string, Drawn>();
function remember(key: string, value: Drawn) {
  drawings.delete(key); drawings.set(key, value);
  while (drawings.size > 64) drawings.delete(drawings.keys().next().value!);
}

// The active scheme's tokens as hex colours, which Mermaid's colour functions read.
function palette(root: HTMLElement): Palette {
  const probe = element('span');
  probe.style.display = 'none';
  root.appendChild(probe);
  const computedRoot = getComputedStyle(root);
  const read = (token: string, fallback: string) => {
    const raw = computedRoot.getPropertyValue(token).trim();
    probe.style.color = raw ? `var(${token})` : fallback;
    const color = getComputedStyle(probe).color;
    const nums = color.match(/[\d.]+/g)?.slice(0, 3).map(Number) ?? [0, 0, 0];
    const scaled = color.startsWith('color(srgb') ? nums.map(v => v * 255) : nums;
    return '#' + scaled.map(value => Math.max(0, Math.min(255, Math.round(value))).toString(16).padStart(2, '0')).join('');
  };
  const surface = read('--surface', '#f2f2f2');
  const surfaceActive = read('--surface-active', '#e6e6e6');
  const value = {background: read('--panel', '#ffffff'), surface,
    surfaceActive, text: read('--text', '#111111'), muted: read('--muted', '#666666'),
    line: read('--line', '#cccccc'), lineSoft: read('--line-soft', '#e5e5e5'), accent: read('--accent', '#0b6bcb'),
    accentBg: read('--appearance-accent-tint', surfaceActive),
    onAccent: read('--on-accent', '#ffffff'),
    series: [
      read('--accent', '#0b6bcb'),
      read('--stale', '#d97706'),
      read('--bot-violet-fg', '#7c3aed'),
      read('--bot-green-fg', '#15803d'),
      read('--bot-rose-fg', '#be185d'),
      read('--bot-olive-fg', '#65a30d'),
    ],
    seriesBg: [
      read('--appearance-accent-tint', surfaceActive),
      read('--appearance-warning-tint', surfaceActive),
      read('--bot-violet-bg', '#efe9fa'),
      read('--bot-green-bg', '#e4f4e8'),
      read('--bot-rose-bg', '#fae6ef'),
      read('--bot-olive-bg', '#edf2dc'),
    ],
    dark: documentElementDark()};
  probe.remove();
  return value;
}
const documentElementDark = () => getComputedStyle(document.documentElement).colorScheme.includes('dark');

export type StoredDiagram = {id: string; url: string; alt: string; source: string; width: number; height: number};
const MAX_STORED_DIAGRAMS = 32;
const storedDiagrams = new Map<string, StoredDiagram>();
const diagramListeners = new Set<() => void>();
const boxDiagrams = new WeakMap<HTMLElement, Omit<StoredDiagram, 'id'>>();
let nextDiagramSerial = 0;

export function getDiagram(id: string): StoredDiagram | null {
  return storedDiagrams.get(id) ?? null;
}
export function subscribeDiagram(listener: () => void): () => void {
  diagramListeners.add(listener);
  return () => { diagramListeners.delete(listener); };
}
function saveDiagram(box: HTMLElement, entry: Omit<StoredDiagram, 'id'>): string {
  const id = box.dataset.diagramId || `d${++nextDiagramSerial}`;
  box.dataset.diagramId = id;
  storedDiagrams.delete(id);
  storedDiagrams.set(id, {id, ...entry});
  while (storedDiagrams.size > MAX_STORED_DIAGRAMS) storedDiagrams.delete(storedDiagrams.keys().next().value!);
  diagramListeners.forEach(listener => listener());
  return id;
}

/** Decode an SVG data URL into a Blob for download or sharing. */
export function diagramSvgBlob(dataUrl: string): Blob | null {
  const comma = dataUrl.indexOf(',');
  if (comma < 0 || !dataUrl.startsWith('data:image/svg+xml')) return null;
  try {
    const header = dataUrl.slice(0, comma), payload = dataUrl.slice(comma + 1);
    let markup: string;
    if (header.includes(';base64')) {
      const bin = atob(payload);
      const bytes = Uint8Array.from(bin, c => c.charCodeAt(0));
      markup = new TextDecoder().decode(bytes);
    } else {
      markup = decodeURIComponent(payload);
    }
    return new Blob([markup], {type: 'image/svg+xml'});
  } catch (_) { return null; }
}

export function downloadDiagramSvg(dataUrl: string, filename = 'diagram.svg'): boolean {
  const blob = diagramSvgBlob(dataUrl);
  if (!blob) return false;
  try {
    const blobUrl = URL.createObjectURL(blob);
    try {
      startDownload(blobUrl, filename, status => { if (!status.busy) URL.revokeObjectURL(blobUrl); });
    } catch (_) {
      URL.revokeObjectURL(blobUrl);
      return false;
    }
    return true;
  } catch (_) { return false; }
}

function openDiagramDialog(entry: Omit<StoredDiagram, 'id'>) {
  const dialog = document.createElement('dialog');
  dialog.className = 'file-preview-pdf-dialog md-diagram-dialog';
  dialog.setAttribute('aria-label', entry.alt || 'Diagram');
  const head = document.createElement('header');
  const heading = document.createElement('strong');
  heading.textContent = entry.alt || 'Diagram';
  const close = document.createElement('button');
  close.type = 'button'; close.className = 'secondary'; close.textContent = 'Close';
  close.addEventListener('click', () => dialog.close());
  head.append(heading, close);
  const body = document.createElement('div');
  body.className = 'md-diagram-dialog-body';
  const img = document.createElement('img');
  img.src = entry.url; img.alt = entry.alt; img.width = entry.width; img.height = entry.height;
  img.className = 'md-diagram-image'; img.draggable = false;
  body.append(img);
  dialog.append(head, body);
  dialog.addEventListener('close', () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
}

function syncToolbar(box: HTMLElement) {
  if (box.querySelector('.md-diagram-tools')) return;
  const bar = element('div', 'md-diagram-tools');
  bar.setAttribute('role', 'group');
  bar.setAttribute('aria-label', 'Diagram tools');
  const zoomBtn = element('button', 'md-diagram-tool');
  zoomBtn.type = 'button';
  zoomBtn.textContent = 'Zoom';
  zoomBtn.setAttribute('aria-pressed', 'false');
  zoomBtn.addEventListener('click', () => {
    const img = box.querySelector<HTMLImageElement>('.md-diagram-image');
    const zoomed = box.dataset.zoom === 'in';
    const next = !zoomed;
    if (next) box.dataset.zoom = 'in'; else delete box.dataset.zoom;
    zoomBtn.setAttribute('aria-pressed', String(next));
    zoomBtn.textContent = next ? 'Fit' : 'Zoom';
    if (img) {
      const w = Number(img.dataset.naturalWidth || img.width || 0);
      if (next && w > 0) {
        img.style.minWidth = `${Math.round(w * 1.35)}px`;
        img.style.maxWidth = 'none';
      } else {
        img.style.minWidth = w > 0 ? `${Math.round(w * 0.75)}px` : '';
        img.style.maxWidth = '';
      }
    }
  });

  const copyBtn = element('button', 'md-diagram-tool');
  copyBtn.type = 'button';
  copyBtn.textContent = 'Copy';
  copyBtn.setAttribute('aria-label', 'Copy Mermaid source');
  copyBtn.title = 'Copy Mermaid source';
  let timer = 0;
  copyBtn.addEventListener('click', async () => {
    const source = box.querySelector('pre > code')?.textContent || '';
    window.clearTimeout(timer);
    try {
      await navigator.clipboard.writeText(source);
      copyBtn.textContent = 'Copied';
    } catch (_) {
      copyBtn.textContent = 'Copy failed';
    }
    timer = window.setTimeout(() => { copyBtn.textContent = 'Copy'; }, 2000);
  });

  const svgBtn = element('button', 'md-diagram-tool');
  svgBtn.type = 'button';
  svgBtn.textContent = 'SVG';
  svgBtn.setAttribute('aria-label', 'Download SVG');
  svgBtn.title = 'Download SVG';
  svgBtn.addEventListener('click', () => {
    const entry = boxDiagrams.get(box);
    const src = entry?.url || box.querySelector<HTMLImageElement>('.md-diagram-image')?.src || '';
    if (src) downloadDiagramSvg(src);
  });

  const besideBtn = element('button', 'md-diagram-tool');
  besideBtn.type = 'button';
  besideBtn.textContent = 'Open beside';
  besideBtn.setAttribute('aria-label', 'Open diagram beside');
  besideBtn.title = 'Open diagram beside';
  besideBtn.addEventListener('click', () => {
    const img = box.querySelector<HTMLImageElement>('.md-diagram-image');
    const source = box.querySelector('pre > code')?.textContent || '';
    const entry = boxDiagrams.get(box) ?? (img ? {
      url: img.src, alt: img.alt || 'Diagram', source,
      width: Number(img.dataset.naturalWidth || img.width || 600),
      height: Number(img.dataset.naturalHeight || img.height || 400),
    } : null);
    if (!entry) return;
    if (paneRoom(window.innerWidth) > 0) {
      const id = saveDiagram(box, entry);
      openBeside({kind: 'diagram', id});
    } else {
      openDiagramDialog(entry);
    }
  });

  bar.append(zoomBtn, copyBtn, svgBtn, besideBtn);
  const view = box.querySelector('.md-diagram-view');
  if (view) view.after(bar); else box.prepend(bar);
}

function picture(drawn: import('./mermaid-entry').Drawing, key: string) {
  const image = element('img', 'md-diagram-image');
  image.src = drawn.url; image.alt = drawn.alt; image.width = drawn.width; image.height = drawn.height;
  image.draggable = false; image.dataset.key = key;
  image.dataset.naturalWidth = String(drawn.width);
  image.dataset.naturalHeight = String(drawn.height);
  // The image fits the pane, but never below three quarters of its own size, so labels stay
  // readable on a phone; a wider diagram scrolls inside its box.
  image.style.minWidth = `${Math.round(drawn.width * 0.75)}px`;
  return image;
}

function show(box: HTMLElement, image: HTMLImageElement | null, entry?: Omit<StoredDiagram, 'id'>) {
  box.querySelector('.md-diagram-note')?.remove();
  if (!image) {
    box.querySelector('.md-diagram-view')?.remove();
    box.querySelector('.md-diagram-tools')?.remove();
    delete box.dataset.zoom;
    box.dataset.state = 'failed';
    const note = element('p', 'md-diagram-note');
    note.textContent = FAILED;
    box.appendChild(note);
    return;
  }
  if (entry) {
    boxDiagrams.set(box, entry);
    if (box.dataset.diagramId) saveDiagram(box, entry);
  }
  if (box.dataset.zoom === 'in') {
    const w = Number(image.dataset.naturalWidth || image.width || 0);
    if (w > 0) {
      image.style.minWidth = `${Math.round(w * 1.35)}px`;
      image.style.maxWidth = 'none';
    }
  }
  let view = box.querySelector<HTMLElement>('.md-diagram-view');
  if (!view) {view = element('div', 'md-diagram-view'); box.prepend(view);}
  if (image.parentNode !== view) view.replaceChildren(image);
  box.dataset.state = 'drawn';
  syncToolbar(box);
}

async function paint(root: HTMLElement, boxes: HTMLElement[], previous: HTMLElement[], live: () => boolean) {
  const colours = palette(root), scheme = JSON.stringify(colours);
  const earlier = previous.map(box => box.querySelector<HTMLImageElement>('.md-diagram-image'));
  const free = (image: HTMLImageElement | null | undefined): image is HTMLImageElement => !!image && !image.isConnected;
  const pending: {box: HTMLElement; source: string; key: string}[] = [];
  boxes.forEach((box, index) => {
    const source = box.querySelector('pre > code')!.textContent || '';
    const key = scheme + '\n' + source;
    if (box.dataset.key === key) return;
    box.dataset.key = key;
    const known = drawings.get(key);
    if (known) {
      // The same drawing already on screen moves over, so the image does not flash.
      const same = earlier.find(image => free(image) && image.dataset.key === key);
      if ('failed' in known) show(box, null);
      else show(box, same ?? picture(known, key), {...known, source});
      return;
    }
    // Until the new drawing is ready, a diagram keeps the image it showed before.
    const stale = box.querySelector<HTMLImageElement>('.md-diagram-image') ?? (free(earlier[index]) ? earlier[index] : null);
    if (stale) show(box, stale);
    box.setAttribute('aria-busy', 'true');
    pending.push({box, source, key});
  });
  if (!pending.length) return;
  let draw: Renderer['draw'] | null = null;
  try {draw = (await loadRenderer()).draw;} catch (_) {draw = null;}
  for (const {box, source, key} of pending) {
    let drawn: Drawn;
    try {
      if (!draw) throw new Error('No renderer.');
      drawn = await draw(source, colours);
    } catch (_) {drawn = {failed: true};}
    // A diagram that does not parse stays failed; a renderer that did not load may load later.
    if (draw) remember(key, drawn);
    if (!live() || box.dataset.key !== key) continue;
    box.removeAttribute('aria-busy');
    if ('failed' in drawn) {show(box, null); continue;}
    const image = picture(drawn, key);
    try {await image.decode();} catch (_) { /* It shows when it loads. */ }
    if (live() && box.dataset.key === key) show(box, image, {...drawn, source});
  }
}

/** Draws the Mermaid blocks of a rendered document. `previous` are the diagram boxes that the
 * document showed before this render; their images stay until the new ones are ready. Draws
 * again when the colour scheme changes. Returns a function that stops it. */
export function drawDiagrams(root: HTMLElement, previous: HTMLElement[] = []): () => void {
  const boxes = [...root.querySelectorAll<HTMLElement>('.md-diagram')];
  if (!boxes.length) return () => {};
  let live = true;
  const alive = () => live && root.isConnected;
  void paint(root, boxes, previous, alive);
  const observer = new MutationObserver(() => {if (alive()) void paint(root, boxes, [], alive);});
  observer.observe(document.documentElement, {attributes: true, attributeFilter: ['data-theme']});
  return () => {live = false; observer.disconnect();};
}
