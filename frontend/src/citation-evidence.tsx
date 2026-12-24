import type {ReactNode} from 'react';
import {useSlot} from './slots';
import type {ReadService} from './turn-steps';

/** docs/editions.md (amendment of 2026-11-26): the names of the reads and sources of a turn that an extension gives as the data
 * of its `turn.source` entry. Each field is optional; without an entry each map is empty and the open text shows.
 * - `readServices`: the service of a read of a tool of the extension, by the tool name, or undefined for another tool
 *   (turn.tsx `readService`).
 * - `outcomeNotices`: the notice of a read outcome of the extension.
 * - `checkLabels`: the label of a check of an unverified turn, by provider, service or kind.
 * - `checkNotices`: the notice of an unverified turn, by the code of its check, given the labels of the checks.
 * - `readNames`: what a running turn read, by service, singular and plural.
 * - `sourceLabels`: the label of a cited source, by the service of its "service:" form. */
export type SourceNames = {readServices: ((name: string) => ReadService | undefined)[]; outcomeNotices: Record<string, string>;
  checkLabels: Record<string, string>; checkNotices: Record<string, (checks: string) => string>;
  readNames: Record<string, [string, string]>; sourceLabels: Record<string, string>};

/** The names of the offered `turn.source` entries, merged in slot order. */
export function sourceNames(): SourceNames {
  const names: SourceNames = {readServices: [], outcomeNotices: {}, checkLabels: {}, checkNotices: {}, readNames: {},
    sourceLabels: {}};
  for (const entry of useSlot('turn.source')) {
    const data = (entry.data ?? {}) as Partial<SourceNames>;
    for (const key of ['outcomeNotices', 'checkLabels', 'checkNotices', 'readNames', 'sourceLabels'] as const)
      Object.assign(names[key], data[key]);
    names.readServices.push(...data.readServices ?? []);
  }
  return names;
}

export type CitationReference = {start: number; end: number; citation: string; source: string | null;
  reason: 'unread' | 'version-mismatch' | null};
export type CitationDetails = {references: CitationReference[]; omitted: number};
export const sourceId = (message: string, index: number) => `citation-source-${message}-${index}`;
// ADR 0080: a web search result is an https URL source; it shows its host name.
export function webHost(source: string) {
  if (!source.startsWith('https://')) return null;
  try { return new URL(source).hostname || null; } catch { return null; }
}
export const sourceLabel = (source: string, index: number) => {
  const host = webHost(source);
  if (host) return `Web source ${index + 1} (${host})`;
  // docs/editions.md: an extension names the sources of its services (`turn.source`); any other source is a connector's.
  const service = /^([a-z][a-z0-9-]*):/.exec(source)?.[1] || '';
  const labels = sourceNames().sourceLabels;
  return `${Object.hasOwn(labels, service) ? labels[service] : 'Connector'} source ${index + 1}`;
};

/** Decode a percent-encoded connector route citation for readable display while rejecting non-route characters. */
export function readableCitation(citation: string): string {
  const match = /^([a-z][a-z0-9-]*):(%2F.+)$/.exec(citation);
  if (!match) return citation;
  try {
    const decoded = decodeURIComponent(match[2]);
    return /^\/[A-Za-z0-9._~/:?=&@+-]+$/.test(decoded) ? `${match[1]}:${decoded}` : citation;
  } catch { return citation; }
}

// The host supplies UTF-16 spans and canonical current-turn sources. The client
// formats them; it never decides whether an identifier or version was read.
export function citationMarkup(text: string, details: CitationDetails | undefined, sources: string[], message: string, offset = 0) {
  const links = new Map<string, {target: string; label: string}>();
  let prefix = '\uE000source:';
  while (text.includes(prefix)) prefix += 'x';
  let rendered = '', previous = 0;
  if (!details || !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(message)) return {text, links};
  for (const item of details.references) {
    let start = item.start - offset, end = item.end - offset;
    const index = item.source === null ? -1 : sources.indexOf(item.source);
    if (!Number.isInteger(start) || !Number.isInteger(end)
        || start < previous || end <= start || end > text.length || text.slice(start, end) !== item.citation) continue;
    const wrapper = 'cite';
    const hasWrapper = start >= wrapper.length && text.slice(start - wrapper.length, start) === wrapper && text[end] === '';
    if (item.reason !== null || index < 0) {
      // Strip raw model wrapper bytes and decode percent-encoded connector URIs for unverified references without linking them.
      if (hasWrapper) {
        start -= wrapper.length;
        end++;
      }
      if (start < previous || (text[end] === ')' && /\[[^\[\]\n]+\]\($/.test(text.slice(previous, start)))) continue;
      const display = readableCitation(item.citation);
      if (!hasWrapper && display === item.citation) continue;
      rendered += text.slice(previous, start) + display;
      previous = end;
      continue;
    }
    let words = '';
    // Remove a complete model wrapper only around this host-verified span.
    if (hasWrapper) {
      start -= wrapper.length; end++;
    }
    // Remove a surrounding inline-code marker or link. The words of a link are part of the answer, so they stay.
    else if (text[start - 1] === '`' && text[end] === '`') { start--; end++; }
    else if (text[end] === ')') {
      const link = /\[([^\[\]\n]+)\]\($/.exec(text.slice(previous, start));
      if (link) {
        start = previous + link.index; end++;
        // Words that only name the source would repeat its label.
        const name = link[1].trim();
        if (!['', item.citation.toLowerCase(), webHost(item.source!), 'source', 'link'].includes(name.toLowerCase())) words = name + ' ';
      }
    }
    if (start < previous) continue;
    const marker = prefix + links.size + '\uE001';
    links.set(marker, {target: '#' + sourceId(message, index), label: sourceLabel(item.source!, index)});
    rendered += text.slice(previous, start) + words + marker;
    previous = end;
  }
  return {text: rendered + text.slice(previous), links};
}

export function SourceRecord({source, index, message, cited}: {source: string; index: number; message: string; cited: boolean}) {
  return <details id={sourceId(message, index)} className="muted chat-source">
    <summary>{sourceLabel(source, index)} · {cited ? 'cited' : 'read, not cited'}</summary>
    {webHost(source)
      ? <><p><a href={source} target="_blank" rel="noopener noreferrer nofollow">{source}</a></p>
        <p className="small">A web search result found during this reply. The page may have changed since.</p></>
      : <><p><code>{source}</code></p>
        <p className="small">Recorded source and version read during this reply.</p></>}
  </details>;
}

export function CitationWarnings({details}: {details?: CitationDetails}): ReactNode {
  if (!details) return null;
  const items = [...new Map(details.references.filter(item => item.reason).map(item => [item.citation, item])).values()];
  if (!items.length && !details.omitted) return null;
  return <details className="chat-citation-warnings warning" open={items.length > 0}>
    <summary>{items.length ? `${items.length} citation${items.length === 1 ? '' : 's'} could not be verified` : 'More citation details'}</summary>
    <ul>{items.map(item => {
      const label = readableCitation(item.citation);
      return <li key={item.citation}><code title={label !== item.citation ? item.citation : undefined}>{label}</code> · {item.reason === 'version-mismatch'
        ? 'This version does not match the version read during this reply.'
        : 'No matching source was read during this reply. A listing or an earlier reply does not verify this item.'}</li>;
    })}</ul>
    {details.omitted > 0 && <p>{details.omitted} more citation references are not shown. Every reference was checked.</p>}
  </details>;
}
