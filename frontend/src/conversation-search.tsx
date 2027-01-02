/* ADR 0204: the member's search of their own conversations.
 *
 * The chat controller owns the chat edge call and opening a conversation; this
 * module keeps what the results show and checks the limits before a call, so a
 * refusal is a plain message. The chat edge and the content service check the
 * same limits and the owner again; this check is an application guard only.
 * The rail's search box and `/search <text>` both call `searchConversations`. */
import {useRef, useState, useSyncExternalStore, type ReactNode} from 'react';
import {deleteSavedSearch, saveSearch, useLibrary} from './library-store';

export const QUERY_LIMITS = [2, 200] as const;
const UNPRINTABLE = /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}]/u;

export type SearchResult = {conversation: string; message: string | null; turn: number | null; part: 'title' | 'you' | 'bot';
  snippet: string; match: [number, number]; matches?: [number, number][]; title: string; renamed?: boolean; at: number | null; bot: string | null; bot_name: string | null};
export type SearchPage = {results: SearchResult[]; cursor: string | null};
type State = {query: string; status: 'idle' | 'searching' | 'done' | 'failed'; results: SearchResult[]; cursor: string | null;
  more: boolean; problem: string; said: string};

const IDLE: State = {query: '', status: 'idle', results: [], cursor: null, more: false, problem: '', said: ''};
let state: State = IDLE;
let serial = 0;
const listeners = new Set<() => void>();
let searcher: ((query: string, cursor: string | null) => Promise<SearchPage>) | null = null;
let opener: ((result: SearchResult) => Promise<void>) | null = null;

/** A search that did not run, with a plain reason. */
export class SearchRefused extends Error {}

/** The search text with its white space collapsed, or the plain reason it cannot be sent. */
export function checkQuery(value: string): {query: string} | {problem: string} {
  const query = value.split(/\s+/u).filter(Boolean).join(' ');
  if ([...query].length < QUERY_LIMITS[0]) return {problem: `Type at least ${QUERY_LIMITS[0]} characters to search.`};
  if ([...query].length > QUERY_LIMITS[1]) return {problem: `A search can have at most ${QUERY_LIMITS[1]} characters.`};
  if (UNPRINTABLE.test(query)) return {problem: 'A search can have only printable text.'};
  return {query};
}

function set(next: Partial<State>) {
  state = {...state, ...next};
  for (const listener of [...listeners]) listener();
}
export function useConversationSearch() {
  return useSyncExternalStore(listener => { listeners.add(listener); return () => { listeners.delete(listener); }; }, () => state);
}

/** The chat controller registers the chat edge call and the function that opens a result. */
export function setSearcher(next: typeof searcher) { searcher = next; }
export function setResultOpener(next: typeof opener) { opener = next; }

function summary(results: SearchResult[], cursor: string | null, more = false) {
  const count = results.length;
  if (!count) return cursor ? 'No conversations match so far. You can search older messages.' : 'No conversations match.';
  const shown = `${count} ${count === 1 ? 'match' : 'matches'}`;
  return (more ? `${shown} so far.` : `${shown}.`) + (cursor ? ' More can be loaded.' : '');
}

/** The one search path: the rail's box and `/search` both call it. The answer is what a screen reader hears. */
export async function searchConversations(value: string, {announce = true} = {}): Promise<string> {
  const checked = checkQuery(value);
  if ('problem' in checked) throw new SearchRefused(checked.problem);
  if (!searcher) throw new SearchRefused('Search is not available here.');
  const attempt = ++serial;
  // `/search` says the result in the composer's own status, so the list does not say it twice.
  set({...IDLE, query: checked.query, status: 'searching', said: announce ? 'Searching your conversations…' : ''});
  try {
    const page = await searcher(checked.query, null);
    if (attempt !== serial) return '';
    const said = summary(page.results, page.cursor);
    set({status: 'done', results: page.results, cursor: page.cursor, said: announce ? said : ''});
    return said;
  } catch (error) {
    if (attempt !== serial) return '';
    const problem = error instanceof SearchRefused ? error.message : 'The search did not work. Try again in a moment.';
    set({status: 'failed', problem, said: announce ? problem : ''});
    throw new SearchRefused(problem);
  }
}

/** The next page of the same search, from the cursor of the last one. */
export async function searchMore() {
  if (!searcher || !state.cursor || state.more) return;
  const attempt = serial, cursor = state.cursor;
  set({more: true, said: 'Searching older messages…'});
  try {
    const page = await searcher(state.query, cursor);
    if (attempt !== serial) return;
    const results = [...state.results, ...page.results];
    set({results, cursor: page.cursor, more: false, said: summary(results, page.cursor, true)});
  } catch (error) {
    if (attempt !== serial) return;
    const problem = error instanceof SearchRefused ? error.message : 'Older messages could not be searched. Try again in a moment.';
    set({more: false, problem, said: problem});
  }
}

export function clearSearch() {
  if (state === IDLE) return;
  serial++;
  state = IDLE;
  for (const listener of [...listeners]) listener();
}

function dateText(at: number | null) {
  if (!at) return '';
  const when = new Date(at * 1000), now = new Date();
  return when.toLocaleDateString(undefined, when.getFullYear() === now.getFullYear()
    ? {day: 'numeric', month: 'short'} : {day: 'numeric', month: 'short', year: 'numeric'});
}

/** The snippet with each matching word marked. The server counts characters, so an emoji before a word counts once.
 * A place that is out of order or outside the snippet marks nothing. */
function Snippet({result}: {result: SearchResult}) {
  const text = [...String(result.snippet || '')], shown: ReactNode[] = [];
  let end = 0;
  for (const place of Array.isArray(result.matches) ? result.matches : [result.match]) {
    const [start, length] = Array.isArray(place) ? place : [0, 0];
    if (!(Number.isInteger(start) && Number.isInteger(length) && start >= end && length > 0 && start + length <= text.length)) continue;
    shown.push(text.slice(end, start).join(''), <mark key={start}>{text.slice(start, start + length).join('')}</mark>);
    end = start + length;
  }
  return <>{shown}{text.slice(end).join('')}</>;
}

const PART: Record<SearchResult['part'], string> = {title: 'Title', you: 'You', bot: 'Agent'};

/** The results under the rail's search box; `onClear` empties the box too. */
export function ConversationSearchResults({onClear}: {onClear: () => void}) {
  const current = useConversationSearch();
  const lib = useLibrary();
  const [saving, setSaving] = useState(false);
  const opening = useRef(false);
  if (current.status === 'idle') return null;
  const savedSearch = lib.searches.find(row => row.query === current.query.trim());
  const toggleSavedSearch = async () => {
    if (!current.query.trim() || saving) return;
    setSaving(true);
    try {
      if (savedSearch) await deleteSavedSearch(savedSearch.id);
      else await saveSearch(current.query);
    } catch { /* keep current search visible */ }
    finally { setSaving(false); }
  };
  const open = async (result: SearchResult) => {
    if (!opener || opening.current) return;
    opening.current = true;
    try { await opener(result); }
    catch (error) { set({problem: error instanceof SearchRefused ? error.message : 'The conversation could not be opened. Try again in a moment.'}); }
    finally { opening.current = false; }
  };
  return <section className="conversation-search" aria-labelledby="conversation-search-heading" aria-busy={current.status === 'searching' || current.more}>
    <div className="conversation-search-head">
      <h3 id="conversation-search-heading">Conversations with “{current.query}”</h3>
      <button type="button" className={'quiet small-button save-search-button' + (savedSearch ? ' is-saved' : '')}
        aria-pressed={Boolean(savedSearch)} disabled={saving || !current.query.trim()}
        onClick={() => void toggleSavedSearch()}>
        {savedSearch ? 'Saved' : 'Save search'}
      </button>
      <button type="button" className="icon conversation-search-clear" aria-label="Clear conversation search" title="Clear conversation search"
        onClick={() => { clearSearch(); onClear(); }}>×</button>
    </div>
    {current.status === 'searching' && <p className="muted small">Searching…</p>}
    {current.status === 'failed' && <p className="small conversation-search-problem" role="alert">{current.problem}</p>}
    {current.status === 'done' && current.results.length === 0 && <p className="muted small conversation-search-empty">
      {current.cursor ? 'No conversations match so far.' : 'No conversations match.'}</p>}
    {current.results.length > 0 && <ul className="conversation-search-results" aria-label="Conversation search results">
      {current.results.map(result => <li key={result.conversation + ':' + (result.message || 'title')}>
        <button type="button" className="conversation-search-result" onClick={() => void open(result)}
          aria-label={`${result.title || 'New conversation'}${result.bot_name ? ', ' + result.bot_name : ''}${result.at ? ', ' + dateText(result.at) : ''}. ${PART[result.part] || ''}: ${result.snippet}`}>
          <span className="conversation-search-title">{result.title || 'New conversation'}</span>
          <span className="conversation-search-meta">{[result.bot_name, dateText(result.at), PART[result.part]].filter(Boolean).join(' · ')}</span>
          <span className="conversation-search-snippet"><Snippet result={result}/></span>
        </button></li>)}
    </ul>}
    {current.status === 'done' && current.problem && <p className="small conversation-search-problem" role="alert">{current.problem}</p>}
    {current.status === 'done' && current.cursor && <button type="button" className="secondary conversation-search-more" disabled={current.more}
      onClick={() => void searchMore()}>{current.more ? 'Searching…' : current.results.length ? 'Show more results' : 'Search older messages'}</button>}
    <p className="visually-hidden" role="status" aria-live="polite">{current.said}</p>
  </section>;
}
