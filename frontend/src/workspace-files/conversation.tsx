/* ADR 0189: the home files an agent read or wrote in the conversation the chat shows, newest
 * first. The server builds the list from the conversation's own records under the owner's
 * history authority. A path is the model's label: a click names it for the normal Files list
 * and read, which check the current generation again. These are application guards. */
import {useEffect, useId, useRef, useSyncExternalStore} from 'react';
import {pageReader} from '../page-reader';
import {timeOfDay, useUtc} from '../time';
import {useTurns} from '../turns-store';
import {list} from './listing';
import {sessionStatus} from './model';
import {dispatch, getEpoch, getState, settled, streams} from './store';
import {join, LIMIT, nameOf, shown} from './types';

export type ConversationFile = {path: string; op: 'read' | 'write'; at: number | null};
/* `opening` is the entry whose folders are being listed; `note` says what happened to the last
 * entry chosen, under that entry (owner, 2026-10-20: a click must never look like nothing). */
type ConversationNote = {path: string; text: string; error: boolean};
type ConversationFiles = {key: string; conversation: string; files: ConversationFile[]; open: boolean; note: ConversationNote | null; opening: string};

let conversationFiles: ConversationFiles = {key: '', conversation: '', files: [], open: true, note: null, opening: ''};
const conversationListeners = new Set<() => void>();
const MAX_CONV_FILES_CACHE = 16;
const convFilesCache = new Map<string, ConversationFile[]>();
let convFilesCacheGen = 0;

function clearConvFilesCache() {
  convFilesCacheGen++;
  convFilesCache.clear();
}
if (typeof window !== 'undefined') {
  window.addEventListener('platform-signed-out', clearConvFilesCache);
  window.addEventListener('pagehide', clearConvFilesCache);
}

const setConversation = (next: Partial<ConversationFiles>) => {
  conversationFiles = {...conversationFiles, ...next};
  conversationListeners.forEach(listener => listener());
};
const listenConversation = (listener: () => void) => {conversationListeners.add(listener); return () => {conversationListeners.delete(listener);};};
export function useConversationFiles() {return useSyncExternalStore(listenConversation, () => conversationFiles, () => conversationFiles);}

const visiblePath = (path: unknown) => typeof path === 'string' && path.length <= 512
  && path.split('/').every(part => part && !part.startsWith('.') && part !== '..');

function checkedFiles(value: unknown): ConversationFile[] {
  const files = (value as {files?: unknown} | null)?.files;
  if (!Array.isArray(files) || files.length > 64) return [];
  return files.every(file => file && typeof file === 'object' && visiblePath(file.path) && ['read', 'write'].includes(file.op)
    && (file.at === null || typeof file.at === 'number' && Number.isFinite(file.at))) ? files : [];
}

/* Read the list again when the conversation changes and when one of its turns finishes. */
export function useConversationSource() {
  const {conversation, turns} = useTurns();
  const finished = turns.filter(turn => {const outcome = (turn as {outcome?: string}).outcome; return outcome && outcome !== 'incomplete';}).length;
  useEffect(() => {
    const key = conversation ? `${conversation}:${finished}` : '';
    if (key === conversationFiles.key) return;
    const cached = conversation ? convFilesCache.get(conversation) : undefined;
    if (cached && conversation) {
      convFilesCache.delete(conversation);
      convFilesCache.set(conversation, cached);
    }
    setConversation(conversation === conversationFiles.conversation
      ? (cached ? {key, files: cached} : {key})
      : {key, conversation, files: cached ?? [], note: null, opening: ''});
    const read = pageReader();
    if (!conversation || !read) return;
    const gen = convFilesCacheGen;
    read('conversation_files', {conversation}).then(value => {
      if (gen !== convFilesCacheGen || conversationFiles.key !== key) return;
      const files = checkedFiles(value);
      if (convFilesCache.has(conversation)) convFilesCache.delete(conversation);
      convFilesCache.set(conversation, files);
      while (convFilesCache.size > MAX_CONV_FILES_CACHE) {
        const oldest = convFilesCache.keys().next().value;
        if (oldest === undefined) break;
        convFilesCache.delete(oldest);
      }
      setConversation({files});
    }, () => {if (gen === convFilesCacheGen && !cached && conversationFiles.key === key) setConversation({files: []});});
  }, [conversation, finished]);
}

const MARK = {
  write: {letter: 'W', label: 'written by the agent in this conversation'},
  read: {letter: 'R', label: 'read by the agent in this conversation'},
};

export const Mark = ({op}: {op: 'read' | 'write'}) => (
  <span className={'files-mark ' + op} role="img" aria-label={MARK[op].label} title={MARK[op].label}>{MARK[op].letter}</span>
);

async function findEntry(folder: string, name: string) {
  // The edge scans at most 4,096 entries of a folder, in pages of 128.
  const mine = getEpoch();
  for (let page = 0; page < 32; page++) {
    await settled(folder, mine);
    if (mine !== getEpoch()) return undefined;
    const node = getState().folders[folder];
    if (!node?.folder || node.error) return undefined;
    const entry = node.folder.entries.find(item => item.name === name);
    if (entry || !node.folder.next) return entry;
    await list(folder, true);
  }
  return undefined;
}

/* ADR 0189: open an "In this conversation" entry. Its folders open in order through the Files
 * list route and the file opens as a tab through the read route, each at the current
 * generation. One open runs per entry, and the result is said under the entry. */
async function reveal(path: string, onOpen: (path: string) => void) {
  if (conversationFiles.opening === path) return;
  const say = (text: string, error = false) => setConversation({note: {path, text, error}});
  setConversation({note: null, opening: path});
  try {
    const state = getState();
    if (sessionStatus(state)?.state !== 'awake' || !state.folders['']?.folder) {
      say('Choose the file again when your computer’s files are listed.'); return;
    }
    const mine = getEpoch(), parts = path.split('/');
    let folder = '';
    for (const [index, name] of parts.entries()) {
      const entry = await findEntry(folder, name), last = index === parts.length - 1;
      if (mine !== getEpoch()) {say('Your computer changed. Choose the file again.'); return;}
      if (!entry || !shown(entry) || entry.kind !== (last ? 'file' : 'directory')) {
        say('This file is no longer on your computer.', true); return;
      }
      if (last) {
        if (entry.size > LIMIT && !streams(path, entry.size)) {dispatch({type: 'SET_SELECTED', selected: path}); say('Files can be read up to 20 MiB.', true); return;}
        onOpen(path); return;
      }
      folder = join(folder, name);
      const expanded = getState().expanded;
      if (!expanded.includes(folder)) dispatch({type: 'SET_EXPANDED', expanded: [...expanded, folder]});
      await settled(folder, mine);
      if (mine === getEpoch() && !getState().folders[folder]?.folder) await list(folder);
      if (mine !== getEpoch()) {say('Your computer changed. Choose the file again.'); return;}
    }
  } finally {
    if (conversationFiles.opening === path) setConversation({opening: ''});
  }
}

/* ADR 0189 (design E): the files of the conversation the chat shows, at the bottom of the Files view. */
export function ConversationSection({onOpen}: {onOpen: (path: string) => void}) {
  const c = useConversationFiles();
  const [utc] = useUtc();
  const listRef = useRef<HTMLUListElement>(null), noteId = useId();
  // The result shows under its entry; the section scrolls to it, so it is never out of sight.
  useEffect(() => {listRef.current?.querySelector('.files-conversation-note')?.scrollIntoView({block: 'nearest'});}, [c.note]);
  if (!c.conversation || !c.files.length) return null;
  return <section className="files-conversation" aria-label="In this conversation">
    <button type="button" className="files-section" aria-expanded={c.open} aria-controls="files-conversation-list"
      onClick={() => setConversation({open: !c.open})}>
      <span className="files-chevron" aria-hidden="true">{c.open ? '▾' : '▸'}</span>
      <span className="cap files-cap">In this conversation</span>
      <span className="files-count num muted" aria-label={`${c.files.length} ${c.files.length === 1 ? 'file' : 'files'}`}>{c.files.length}</span></button>
    {c.open && <ul ref={listRef} id="files-conversation-list" className="files-conversation-list">{c.files.map(file => {
      const opening = c.opening === file.path, note = c.note?.path === file.path ? c.note : null;
      return <li key={file.path}><button type="button" className="files-row file" title={'Open ~/' + file.path} aria-busy={opening || undefined}
        aria-describedby={note ? noteId : undefined} onClick={() => void reveal(file.path, onOpen)}>
        <Mark op={file.op}/><span className="files-name">{nameOf(file.path)}</span>
        {opening ? <span className="files-size muted">Opening…</span>
          : file.at !== null && <span className="files-size num muted">{timeOfDay(file.at * 1000, {utc})}</span>}</button>
        {note && <p id={noteId} className={'files-conversation-note ' + (note.error ? 'error' : 'muted')} role="status">{note.text}</p>}</li>;
    })}</ul>}
  </section>;
}
