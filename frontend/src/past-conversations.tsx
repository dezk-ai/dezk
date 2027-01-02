/* Owner, 2026-11-03: an agent's earlier conversations, which New chat replaced, and Reopen.
 * The agent's ⋯ menu opens this list; the chat controller registers the two chat edge calls. */
import {useEffect, useRef, useState, type FormEvent, type KeyboardEvent} from 'react';
import {checkTitle, TitleRefused} from './conversation-title';
import {StarButton} from './library-store';

export type PastConversation = {conversation: string; title: string; renamed: boolean; turns: number; updated: number | null};
type PastPage = {conversations: PastConversation[]; next_before: number | null};
let lister: ((bot: string, before: number | null) => Promise<PastPage>) | null = null;
let reopener: ((bot: string, conversation: string) => Promise<void>) | null = null;
let pastRenamer: ((conversation: string, title: string) => Promise<{title: string; renamed: boolean}>) | null = null;
const MAX_PAST_CACHE = 16;
const EMPTY_PAGES = 10;
const pastCache = new Map<string, PastPage>();
let pastCacheGen = 0;

function clearPastCache() {
  pastCacheGen++;
  pastCache.clear();
}
if (typeof window !== 'undefined') {
  window.addEventListener('platform-signed-out', clearPastCache);
  window.addEventListener('pagehide', clearPastCache);
}

export function setPastLister(next: typeof lister) { lister = next; }
export function setReopener(next: typeof reopener) {
  reopener = next ? async (bot, conversation) => {
    pastCacheGen++;
    pastCache.delete(bot);
    return next(bot, conversation);
  } : null;
}
export function setPastRenamer(next: typeof pastRenamer) { pastRenamer = next; }
export const PAST_EVENT = 'platform:past-conversations';

const when = (seconds: number | null) => seconds ? new Date(seconds * 1000).toLocaleString(undefined,
  {dateStyle: 'medium', timeStyle: 'short'}) : '';

export function PastConversations() {
  const dialog = useRef<HTMLDialogElement>(null);
  const [agent, setAgent] = useState<{bot: string; name: string} | null>(null);
  const [items, setItems] = useState<PastConversation[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [state, setState] = useState<'idle' | 'loading' | 'failed'>('idle');
  const [busy, setBusy] = useState('');
  const [editing, setEditing] = useState('');
  const [draft, setDraft] = useState('');
  const [renameError, setRenameError] = useState('');
  const renameInput = useRef<HTMLInputElement>(null);
  const renameButtons = useRef<Map<string, HTMLButtonElement>>(new Map());
  const restoreFocusTo = useRef('');
  const loadEpoch = useRef(0);
  const paginated = useRef(false);
  async function load(bot: string, before: number | null) {
    if (!lister) return;
    const mine = loadEpoch.current;
    const gen = pastCacheGen;
    if (before !== null) paginated.current = true;
    const cached = before === null ? pastCache.get(bot) : undefined;
    if (cached) {
      pastCache.delete(bot);
      pastCache.set(bot, cached);
      setItems(cached.conversations);
      setNext(cached.next_before);
      setState('idle');
    } else {
      setState('loading');
    }
    try {
      // The host reads a fixed number of records for a page, and the hidden ones, such as a job's, can fill it.
      let page = await lister(bot, before);
      for (let more = 0; more < EMPTY_PAGES && !page.conversations.length && page.next_before !== null; more++) {
        if (mine !== loadEpoch.current || gen !== pastCacheGen) return;
        page = await lister(bot, page.next_before);
      }
      if (mine !== loadEpoch.current || gen !== pastCacheGen) return;
      if (before === null) {
        if (pastCache.has(bot)) pastCache.delete(bot);
        pastCache.set(bot, page);
        while (pastCache.size > MAX_PAST_CACHE) {
          const oldest = pastCache.keys().next().value;
          if (oldest === undefined) break;
          pastCache.delete(oldest);
        }
      }
      if (before === null && paginated.current) return;
      setItems(old => before === null ? page.conversations : [...old, ...page.conversations]);
      setNext(page.next_before); setState('idle');
    } catch { if (mine === loadEpoch.current && gen === pastCacheGen && !cached) setState('failed'); }
  }
  useEffect(() => {
    const show = (event: Event) => {
      const detail = (event as CustomEvent<{bot: string; name: string}>).detail;
      loadEpoch.current++;
      paginated.current = false;
      setAgent(detail); setItems([]); setNext(null); setBusy(''); setEditing(''); setRenameError('');
      if (!dialog.current?.open) dialog.current?.showModal();
      void load(detail.bot, null);
    };
    window.addEventListener(PAST_EVENT, show);
    return () => window.removeEventListener(PAST_EVENT, show);
  }, []);
  useEffect(() => {
    if (editing) { renameInput.current?.focus(); renameInput.current?.select(); return; }
    if (restoreFocusTo.current) {
      const target = restoreFocusTo.current;
      restoreFocusTo.current = '';
      renameButtons.current.get(target)?.focus();
    }
  }, [editing]);
  function startRename(item: PastConversation) {
    setEditing(item.conversation);
    setDraft(item.renamed ? item.title : '');
    setRenameError('');
  }
  function closeRename(id: string) {
    restoreFocusTo.current = id;
    setEditing('');
    setRenameError('');
  }
  async function saveRename(event: FormEvent, item: PastConversation) {
    event.preventDefault();
    if (busy || !pastRenamer) return;
    const checked = checkTitle(draft);
    if ('problem' in checked) { setRenameError(checked.problem); return; }
    setBusy(item.conversation); setRenameError('');
    try {
      const saved = await pastRenamer(item.conversation, checked.title);
      loadEpoch.current++;
      pastCacheGen++;
      if (agent) pastCache.delete(agent.bot);
      setState('idle');
      setItems(old => old.map(row => row.conversation === item.conversation
        ? {...row, title: saved.title, renamed: saved.renamed} : row));
      closeRename(item.conversation);
    } catch (error) {
      setRenameError(error instanceof TitleRefused ? error.message : 'The title could not be saved.');
    } finally { setBusy(''); }
  }
  function onRenameKey(event: KeyboardEvent<HTMLInputElement>, id: string) {
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); closeRename(id); }
  }
  async function reopen(item: PastConversation) {
    if (!agent || !reopener) return;
    setBusy(item.conversation);
    try {
      await reopener(agent.bot, item.conversation);
      dialog.current?.close();
      window.dispatchEvent(new CustomEvent('platform:close-drawer'));
    }
    catch { setState('failed'); setBusy(''); }
  }
  return <dialog ref={dialog} id="past-conversations" className="past-conversations" aria-labelledby="past-conversations-title">
    <h2 id="past-conversations-title">Past conversations{agent ? ` with ${agent.name}` : ''}</h2>
    <p className="muted small">New chat keeps your earlier conversations. Reopen one to continue it; the current one moves here.</p>
    {items.length > 0 && <ul className="past-conversations-list">{items.map(item => {
      const meta = [when(item.updated), `${item.turns} ${item.turns === 1 ? 'message' : 'messages'}`].filter(Boolean).join(' · ');
      return <li key={item.conversation}>
        {editing === item.conversation
          ? <form className="past-conversation-rename" onSubmit={e => void saveRename(e, item)} aria-label="Rename conversation">
              <span className="past-conversation-text">
                <input ref={renameInput} className="past-conversation-input" value={draft} disabled={!!busy}
                  autoComplete="off" enterKeyHint="done" placeholder={item.title || 'Title'} aria-label="Conversation title"
                  aria-invalid={renameError ? 'true' : undefined}
                  onChange={e => { setRenameError(''); setDraft(e.target.value); }} onKeyDown={e => onRenameKey(e, item.conversation)}/>
                {renameError
                  ? <span className="chat-rename-problem" role="alert">{renameError}</span>
                  : <span className="muted small num">{meta}</span>}
              </span>
              <button type="submit" className="secondary" disabled={!!busy}>{busy === item.conversation ? 'Saving…' : 'Save'}</button>
              <button type="button" className="secondary" disabled={!!busy} onClick={() => closeRename(item.conversation)}>Cancel</button>
            </form>
          : <>
              <span className="past-conversation-text"><strong>{item.title || 'Untitled conversation'}</strong>
                <span className="muted small num">{meta}</span></span>
              <StarButton kind="chat" title={item.title || 'Untitled conversation'} disabled={!!busy}
                metadata={{conversation: item.conversation, ...(agent ? {bot: agent.bot, bot_name: agent.name} : {})}}/>
              <button type="button" className="secondary" disabled={!!busy}
                ref={el => { if (el) renameButtons.current.set(item.conversation, el); else renameButtons.current.delete(item.conversation); }}
                onClick={() => startRename(item)}>Rename</button>
              <button type="button" className="secondary" disabled={!!busy} onClick={() => void reopen(item)}>{busy === item.conversation ? 'Reopening…' : 'Reopen'}</button>
            </>}
      </li>;
    })}</ul>}
    {state === 'loading' && <div className="skel-region">
      <span className="visually-hidden" role="status">Loading…</span>
      {[0, 1, 2].map(i => <div key={i} className="skel-row" aria-hidden="true">
        <span className="skel-bar" style={{width: `${68 - i * 10}%`}}/>
        <span className="skel-bar sm" style={{width: '40%'}}/>
      </div>)}
    </div>}
    {state === 'idle' && !items.length && <p className="muted" role="status">{next === null
      ? 'No past conversations with this agent yet.' : 'No past conversations in these records.'}</p>}
    {state === 'failed' && <p className="error" role="alert">Your past conversations could not be loaded. Try again.</p>}
    <div className="past-conversations-actions">
      {next !== null && state !== 'loading' && agent && <button type="button" className="secondary" onClick={() => void load(agent.bot, next)}>Show older</button>}
      <button type="button" className="secondary" onClick={() => dialog.current?.close()}>Close</button>
    </div>
  </dialog>;
}
