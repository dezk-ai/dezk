/* ADR 0209 phase 2: the page side of the assistant bots.
 *
 * The assistants run as bots on the member's own computer. Their administrative tools are
 * answered from outside the run: the broker holds each call, the chat edge lists the run owner's
 * pending calls, and this page relays each one to the control plane with the signed-in session and CSRF,
 * then posts the signed answer back to the chat edge unchanged.
 *
 * The data plane never calls the control plane, and the control plane never calls the data plane:
 * the member's open page carries each call between them. With no open page, the call times out and
 * the turn ends plainly.
 *
 * The page grants nothing. The control plane builds the principal for each call from this session and
 * signs the answer; the content service accepts one signed answer for each call, from the run owner
 * only. The shape checks here are application guards in the client, not a boundary: they only make the
 * page fail closed (post `assistant_unavailable`) on a reply it does not expect.
 *
 * Beside an assistant bot conversation, the page shows the proposal cards that the control plane holds for it.
 * docs/editions.md: an extension may add an assistant bot as the `bot` of an `assistant.read` entry. */
import {useEffect, useRef, useState, type ReactElement} from 'react';
import {createPortal} from 'react-dom';
import {createRoot} from 'react-dom/client';
import {pageCsrf} from './client';
import {readAdminRows as adminRows, type AdminRead} from './assistant-data-reads';
import {Slot, useSlot} from './slots';
import {ProposalCard, type Proposal} from './proposal-review';
import {poll, type Poll} from './polling';
import {readWithTimeout} from './read-timeout';
import {AssistantRoutines, RoutineDraftCard, RoutineResults, type Listing, type Prefill, type SuggestedRoutine} from './assistant-routines';
import {routineCreatePrompt, routineEditDraft} from './routine-ui';
import {AssistantSkillsPanel} from './assistant-skills';
import {PANEL_EVENT, type PanelDetail} from './assistant-about';
import {ADMIN_INTRO, ADMIN_NAME, adminAreaNames, adminHint, type AdminArea} from './admin-assistant';
import type {Bootstrap} from './app-types';

/** The relay step of an extension's assistant bot for a control-plane reply of another shape. It gives the reply that
 * ends the call. */
export type RelayStep = (event: CallEvent, value: Record<string, unknown>,
  post: (url: string, body: object) => Promise<Reply>) => Promise<Reply>;
/** What the relay and the side panel read of an extension's assistant bot. */
type ExtensionBot = {kind: string; page: string; call: string; state: string; routines: string;
  readRows: (item: {call: string} & Record<string, unknown>) => Promise<unknown[]>;
  answerKeys: readonly string[]; relayStep: RelayStep; cardsLabel: string;
  checkedCards: (state: Record<string, unknown>) => readonly unknown[]; Cards: (props: {cards: readonly unknown[]}) => ReactElement;
  PageButton: () => ReactElement};
/** The extension's assistant bot, when the server offers it. */
const extensionBot = (): ExtensionBot | null =>
  useSlot('assistant.read').map(entry => (entry.data as {bot?: ExtensionBot | null} | undefined)?.bot).find(Boolean) ?? null;

export type Kind = 'admin_assistant' | (string & {});
export type CallEvent = {schema: 1; call: string; kind: Kind; bot: string; conversation: string; name: string;
  arguments: Record<string, unknown>; outside: string[]; issued_at_ms: number; deadline_at_ms: number; signature: string};
type Answer = {schema: 1; call: string; name: string; status: 'ok' | 'refused'; content: string; signature: string};
type Read = {kind: string; filters: Record<string, string>; target?: string | null};
type Bots = {bots: {id: string; name: string; kind?: Kind}[]; current: string | null; running?: string[]};
/** The control plane's reply to one relayed POST, as the relay state table names it. Only an extension's relay step
 * reads `other`. */
export type Reply = {type: 'answer'; answer: Answer} | {type: 'read'; read: Read} | {type: 'other'; value: Record<string, unknown>}
  | {type: 'refused'} | {type: 'unexpected'};
export type Outcome = 'answered' | 'unavailable' | 'busy';

const CALL = (kind: string) => kind === 'admin_assistant' ? '/company/assistant/call/'
  : extensionBot()?.kind === kind ? extensionBot()!.call : undefined;
const STATE = (kind: string) => kind === 'admin_assistant' ? '/company/assistant/bot-state/'
  : extensionBot()?.kind === kind ? extensionBot()!.state : undefined;
/** The assistant bot kinds that this edition offers. */
const isAssistant = (kind: unknown) => kind === 'admin_assistant' || (!!extensionBot() && kind === extensionBot()!.kind);
const EVENT_KEYS = 'arguments,bot,call,conversation,deadline_at_ms,issued_at_ms,kind,name,outside,schema,signature';
const ANSWER_KEYS = 'call,content,name,schema,signature,status';
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const HEX64 = /^[0-9a-f]{64}$/;
// A pending call waits at most 150 seconds. The page looks every 2 seconds while an assistant bot turn of
// this page runs or a call came in the last 30 seconds; otherwise every 15 seconds, or 30 while hidden.
const FAST_MS = 2000, IDLE_MS = 15000, HIDDEN_IDLE_MS = 30000, RECENT_MS = 30000, CARDS_MS = 15000;
// One control-plane or Files request; covers bounded tuning probes (45 s cap) plus preflight and HTTP overhead.
const REQUEST_MS = 70_000;

const plain = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);
const keys = (value: Record<string, unknown>) => Object.keys(value).sort().join(',');

/** The closed shape of a listed call event, or null. The control plane checks its signature and owner. */
export function checkedEvent(value: unknown): CallEvent | null {
  if (!plain(value) || keys(value) !== EVENT_KEYS || value.schema !== 1) return null;
  if (!isAssistant(value.kind)) return null;
  if (![value.call, value.bot, value.conversation].every(item => typeof item === 'string' && UUID.test(item))) return null;
  if (typeof value.name !== 'string' || !value.name || value.name.length > 64 || !plain(value.arguments)) return null;
  if (!Array.isArray(value.outside) || !value.outside.every(item => typeof item === 'string')) return null;
  if (!Number.isSafeInteger(value.issued_at_ms) || !Number.isSafeInteger(value.deadline_at_ms)) return null;
  if (typeof value.signature !== 'string' || !HEX64.test(value.signature)) return null;
  return value as unknown as CallEvent;
}

function checkedAnswer(value: unknown, event: CallEvent): Answer | null {
  if (!plain(value) || keys(value) !== ANSWER_KEYS || value.schema !== 1) return null;
  if (value.call !== event.call || value.name !== event.name || (value.status !== 'ok' && value.status !== 'refused')) return null;
  if (typeof value.content !== 'string' || !value.content || typeof value.signature !== 'string' || !HEX64.test(value.signature)) return null;
  return value as unknown as Answer;
}

/** Classify one control-plane reply. Anything not listed here is unexpected, and the call ends plainly. */
function classify(event: CallEvent, status: number, value: unknown): Reply {
  if (status === 200 && plain(value)) {
    const extra = Object.keys(value).filter(key => key !== 'answer');
    // An Admin proposal also returns its card, and an extension's bot the keys that it names; the page reads them
    // from bot-state.
    const beside = event.kind === 'admin_assistant' ? ['card'] : extensionBot()?.answerKeys ?? [];
    if ('answer' in value && extra.every(key => beside.includes(key))) {
      const answer = checkedAnswer(value.answer, event);
      return answer ? {type: 'answer', answer} : {type: 'unexpected'};
    }
    if (keys(value) === 'read' && plain(value.read) && typeof value.read.kind === 'string' && plain(value.read.filters))
      return {type: 'read', read: value.read as Read};
    return {type: 'other', value};
  }
  // An unsigned refusal: the event does not verify, or it is past its deadline, or an extension's step refuses it.
  if (status === 400 && plain(value) && (value.code === 'invalid' || value.code === 'expired')) return {type: 'refused'};
  return {type: 'unexpected'};
}

const relay = (action: 'assistant_calls' | 'assistant_result' | 'assistant_unavailable', values: object) => {
  const call = window.platformAssistantRelay;
  if (!call) return Promise.reject(new Error('Assistant relay is unavailable.'));
  return call(action, values);
};

async function controlPost(event: CallEvent, url: string, body: object): Promise<Reply> {
  const response = await fetch(url, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
    signal: AbortSignal.timeout(REQUEST_MS),
    headers: {'Content-Type': 'application/json', 'X-CSRFToken': pageCsrf()}, body: JSON.stringify(body)});
  if (response.redirected) return {type: 'unexpected'};
  const value = await response.json().catch(() => null);
  return classify(event, response.status, value);
}

/** End the owner's own call early. With no reply, the call times out at its deadline. */
async function unavailable(event: CallEvent): Promise<Outcome> {
  try { await relay('assistant_unavailable', {call: event.call}); } catch { /* The call then times out. */ }
  return 'unavailable';
}

/** Relay one pending call (the relay state table in ADR 0209, "Phase 2 page note"). */
export async function relayCall(event: CallEvent): Promise<Outcome> {
  const url = CALL(event.kind)!;
  const bot = extensionBot();
  try {
    let reply = await controlPost(event, url, {event});
    if (reply.type === 'read') {
      let rows: unknown[] | null = null;
      try {
        const item = {call: event.call, ...reply.read};
        rows = await (event.kind === 'admin_assistant' ? adminRows(item as AdminRead) : bot ? bot.readRows(item) : null);
      } catch { rows = null; }
      // A page read that failed ends the call plainly; it is not sent as rows.
      if (!Array.isArray(rows)) return await unavailable(event);
      reply = await controlPost(event, url, {event, rows});
      if (reply.type === 'read' || reply.type === 'other') reply = {type: 'unexpected'};
    }
    if (reply.type === 'other') {
      // Only the extension's own bot takes a step of its own, and only once.
      if (!bot || event.kind !== bot.kind) return await unavailable(event);
      reply = await bot.relayStep(event, reply.value, (next, body) => controlPost(event, next, body));
      if (reply.type === 'read' || reply.type === 'other') reply = {type: 'unexpected'};
    }
    if (reply.type !== 'answer') return await unavailable(event);
    const posted = await relay('assistant_result', {answer: reply.answer});
    window.dispatchEvent(new CustomEvent('platform-assistant-answered', {detail: {conversation: event.conversation}}));
    // `answered` from the chat edge: this answer was recorded, or another page answered first.
    // `expired`: the call stopped waiting. Either way nothing is left to end.
    if (posted?.state === 'answered' || posted?.refused === 'answered' || posted?.refused === 'expired') return 'answered';
  } catch { /* The control plane, the Files edge, or the chat edge did not answer. */ }
  return unavailable(event);
}

/** One open page relays each call; another open page of the member skips it while the first holds the
 * call's lock, and takes it only if that page closes before the call ends. */
function relayOnce(event: CallEvent): Promise<Outcome> {
  const locks = (navigator as Navigator & {locks?: LockManager}).locks;
  if (!locks) return relayCall(event);
  return locks.request(`assistant-call:${event.call}`, {ifAvailable: true},
    async lock => lock ? relayCall(event) : 'busy' as const);
}

/** The page's relay loop: while the member has an assistant bot, it relays each pending call of the
 * member's own turns once. It looks often only while an assistant bot turn of the open conversation runs,
 * while it relays a call, or for 30 seconds after a listed call, and a turn that starts wakes it at once. */
function useRelay(active: boolean, fast: boolean) {
  // The poll of the running relay: each relay sets and clears only its own.
  const speed = useRef<{fast: boolean; poller: Poll | null}>({fast: false, poller: null});
  useEffect(() => { speed.current.fast = fast; if (fast) speed.current.poller?.wake(); }, [fast]);
  useEffect(() => {
    if (!active) return;
    let lastCall = 0;
    const done = new Set<string>(), running = new Set<string>();
    const quick = () => speed.current.fast || running.size > 0 || Date.now() - lastCall < RECENT_MS;
    const poller = poll(async signal => {
      try {
        const listed = await relay('assistant_calls', {});
        const calls = Array.isArray(listed?.calls) ? listed.calls : [];
        if (calls.length) lastCall = Date.now();
        for (const raw of calls) {
          const event = checkedEvent(raw);
          const call = plain(raw) && typeof raw.call === 'string' && UUID.test(raw.call) ? raw.call : null;
          if (signal.aborted || !call || done.has(call) || running.has(call)) continue;
          if (!event) {
            // A listed call of another shape is not sent to the control plane; it ends plainly.
            done.add(call);
            void relay('assistant_unavailable', {call}).catch(() => {});
            continue;
          }
          running.add(call);
          void relayOnce(event).catch((): Outcome => 'unavailable').then(outcome => {
            running.delete(call);
            if (outcome !== 'busy') done.add(call);
          });
        }
      } catch { /* The next look tries again. */ }
      if (done.size > 512) done.clear();
    }, {
      // A hidden page still relays calls; only its idle look slows down.
      intervalMs: () => quick() ? FAST_MS : IDLE_MS,
      hiddenMs: () => quick() ? FAST_MS : HIDDEN_IDLE_MS,
      wakeOnShow: false, wakeOnFocus: false,
    });
    speed.current.poller = poller;
    return () => { poller.stop(); if (speed.current.poller === poller) speed.current.poller = null; };
  }, [active]);
}

function checkedProposals(value: unknown): Proposal[] {
  return Array.isArray(value) ? value.filter((item): item is Proposal => plain(item) && typeof item.url === 'string'
    && typeof item.title === 'string' && typeof item.expires_at === 'string') : [];
}

function checkedDrafts(value: unknown): SuggestedRoutine[] {
  return Array.isArray(value) ? value.filter((item): item is SuggestedRoutine => plain(item)
    && typeof item.id === 'string' && typeof item.name === 'string' && typeof item.prompt === 'string'
    && typeof item.schedule_text === 'string' && plain(item.schedule)) : [];
}

/** The proposal cards, suggested routine drafts, or an extension's cards of one assistant bot conversation, from the control plane's own records. */
function CardList({kind, conversation, refreshKey = 0, onOpenDraft}: {kind: Kind; conversation: string; refreshKey?: number;
  onOpenDraft?: (draft: SuggestedRoutine, focus: 'save' | 'edit') => void}) {
  const [cards, setCards] = useState<Proposal[]>([]);
  const [drafts, setDrafts] = useState<SuggestedRoutine[]>([]);
  const [others, setOthers] = useState<readonly unknown[]>([]);
  const [serial, setSerial] = useState(0);
  // The owner (2026-11-21): decided cards stacked above the composer and hid the conversation. A pending card shows
  // in full; the decided and expired ones fold into one line that opens them.
  const [showDone, setShowDone] = useState(false);
  useEffect(() => {
    const poller = poll(async signal => {
      try {
        // The stop signal and the time limit both cancel the request.
        const value = await readWithTimeout(async read => {
          const response = await fetch(`${STATE(kind)}?conversation=${encodeURIComponent(conversation)}`,
            {credentials: 'same-origin', cache: 'no-store', signal: read});
          return response.ok ? response.json() : null;
        }, signal, REQUEST_MS);
        if (signal.aborted || !plain(value)) return;
        setCards(kind === 'admin_assistant' ? checkedProposals(value.proposals) : []);
        setDrafts(kind === 'admin_assistant' ? checkedDrafts(value.drafts) : []);
        const bot = extensionBot();
        setOthers(bot && kind === bot.kind ? bot.checkedCards(value) : []);
      } catch { /* The cards stay as last shown. */ }
    }, {intervalMs: CARDS_MS});
    const again = (event: Event) => { if ((event as CustomEvent).detail?.conversation === conversation) poller.wake(); };
    window.addEventListener('platform-assistant-answered', again);
    return () => { poller.stop(); window.removeEventListener('platform-assistant-answered', again); };
  }, [kind, conversation, serial, refreshKey]);
  if (!cards.length && !drafts.length && !others.length) return null;
  const bot = extensionBot();
  const open = cards.filter(card => (card.state || 'pending') === 'pending');
  const done = cards.filter(card => (card.state || 'pending') !== 'pending');
  const shown = showDone ? [...done, ...open] : open;
  return <section className="assistant-bot-cards" aria-label={kind === 'admin_assistant' ? 'Proposed changes' : bot?.cardsLabel}>
    {done.length > 0 && <button type="button" className="quiet small-button assistant-bot-cards-done" aria-expanded={showDone}
      onClick={() => setShowDone(!showDone)}>{showDone ? 'Hide' : 'Show'} earlier proposals ({done.length})</button>}
    {shown.map(card => <ProposalCard key={card.url} proposal={card} csrf={pageCsrf} onChanged={() => setSerial(value => value + 1)}/>)}
    {drafts.map(draft => <RoutineDraftCard key={draft.id || draft.name} draft={draft} busy={false}
      onOpen={focus => onOpenDraft?.(draft, focus)}/>)}
    {bot && others.length > 0 && <bot.Cards cards={others}/>}
  </section>;
}

/** Info banner at the top of the Admin assistant bot chat: intro, Learn more, allowed areas, and safety note. */
function AdminBotBanner({shell, onMeta}: {shell?: Bootstrap['shell']; onMeta?: (meta: {areas: AdminArea[]; model: string}) => void}) {
  const [areas, setAreas] = useState<AdminArea[]>([]);
  useEffect(() => {
    let alive = true;
    fetch('/company/assistant/api/', {credentials: 'same-origin'})
      .then(response => response.ok ? response.json() : null)
      .then(loaded => {
        if (!alive || !plain(loaded)) return;
        const valid = Array.isArray(loaded.areas)
          ? (loaded.areas as AdminArea[]).filter(area => area in adminAreaNames())
          : [];
        const model = typeof loaded.model === 'string' ? loaded.model : '';
        setAreas(valid);
        onMeta?.({areas: valid, model});
      })
      .catch(() => {});
    return () => { alive = false; };
  }, []);
  return <section id="admin-assistant-info" className="assistant-bot-banner" aria-label={`About ${ADMIN_NAME}`}>
    <p className="assistant-intro">{ADMIN_INTRO}{' '}
      <button type="button" className="assistant-learn-more" onClick={() => { location.hash = '#drawer=agent-settings&section=edit'; }}>Learn more</button>
    </p>
    <p className="muted small">{adminHint(areas)} The assistant can prepare a change. Nothing changes until you review the proposal and confirm it.</p>
    {shell && <Slot name="assistant.starter" props={{shell, place: 'intro'}}/>}
  </section>;
}

function AssistantBots({target, topTarget, shell}: {target: HTMLElement | null; topTarget: HTMLElement | null; shell?: Bootstrap['shell']}) {
  const [bots, setBots] = useState<Bots>(() => window.__platformBots || {bots: [], current: null});
  const [conversation, setConversation] = useState<string | null>(null);
  const [adminResults, setAdminResults] = useState<string | null>(null);
  const [prefill, setPrefill] = useState<Prefill | null>(null);
  const [draftSerial, setDraftSerial] = useState(0);
  const [adminMeta, setAdminMeta] = useState<{areas: AdminArea[]; model: string; routineCost?: Listing['cost']}>({areas: [], model: ''});
  useEffect(() => {
    window.dispatchEvent(new CustomEvent('platform:admin-assistant-meta', {detail: adminMeta}));
  }, [adminMeta]);
  useEffect(() => {
    const changed = (event: Event) => setBots((event as CustomEvent<Bots>).detail);
    window.addEventListener('platform-bots', changed);
    const history = document.getElementById('chat-history');
    const look = () => setConversation(history?.dataset.conversation || null);
    look();
    const observer = new MutationObserver(look);
    if (history) observer.observe(history, {attributes: true, attributeFilter: ['data-conversation']});
    const onRoutineResults = (event: Event) => {
      const detail = (event as CustomEvent<{assistant?: string; id?: string}>).detail;
      if (detail?.assistant === 'admin' && detail.id) setAdminResults(detail.id);
    };
    window.addEventListener('platform:assistant-routine-results', onRoutineResults);
    return () => {
      window.removeEventListener('platform-bots', changed);
      window.removeEventListener('platform:assistant-routine-results', onRoutineResults);
      observer.disconnect();
    };
  }, []);
  const assistants = bots.bots.filter(bot => isAssistant(bot.kind));
  const fast = assistants.some(bot => bots.running?.includes(bot.id));
  useRelay(assistants.length > 0, fast);
  // While the assistant's own page is open, its panel holds the routines; the bot's view stays empty.
  const [pages, setPages] = useState<string[]>([]);
  useEffect(() => {
    const listen = (event: Event) => {
      const {assistant, open} = (event as CustomEvent<PanelDetail>).detail || {};
      if (assistant && open !== undefined) setPages(list => open ? [...list.filter(item => item !== assistant), assistant] : list.filter(item => item !== assistant));
    };
    window.addEventListener(PANEL_EVENT, listen);
    return () => window.removeEventListener(PANEL_EVENT, listen);
  }, []);
  const current = assistants.find(bot => bot.id === bots.current);
  if (!target || !current?.kind) return null;
  const bot = extensionBot();
  const admin = current.kind === 'admin_assistant', which = admin ? 'admin' : bot?.page ?? '';
  const routinesTarget = document.getElementById('assistant-bot-routines');
  const skillsTarget = document.getElementById('assistant-bot-skills');
  const openDraft = (draft: SuggestedRoutine, focus: 'save' | 'edit') => {
    setAdminResults(null);
    setPrefill({draft, focus, key: Date.now()});
    location.hash = '#drawer=agent-settings&section=routines';
  };
  const askAssistantRoutine = (botId: string, sentence: string): Promise<boolean> => new Promise(resolve => {
    const detail: {bot: string; text: string; send: boolean; preserveDraft: boolean; handled: boolean; onResult: (sent: boolean) => void} = {
      bot: botId,
      text: routineCreatePrompt(sentence),
      send: true,
      preserveDraft: true,
      handled: false,
      onResult: sent => {
        if (sent) window.dispatchEvent(new CustomEvent('platform:close-drawer'));
        resolve(sent);
      },
    };
    window.dispatchEvent(new CustomEvent('platform:app-ask', {detail}));
    if (!detail.handled) resolve(false);
  });
  const askAssistantEdit = (botId: string, routine: {name: string; schedule_text: string}) => {
    window.dispatchEvent(new CustomEvent('platform:app-ask', {
      detail: {bot: botId, text: routineEditDraft(routine.name, routine.schedule_text), send: false, preserveDraft: true},
    }));
    window.dispatchEvent(new CustomEvent('platform:close-drawer'));
  };
  return <>
    {admin && topTarget && createPortal(<AdminBotBanner shell={shell}
      onMeta={meta => setAdminMeta(prev => ({...prev, areas: meta.areas, model: meta.model}))}/>, topTarget)}
    {admin && adminResults && routinesTarget && createPortal(
      <RoutineResults api="/company/assistant/routines/" assistant="admin" id={adminResults} name={ADMIN_NAME} onBack={() => setAdminResults(null)}/>,
      routinesTarget,
    )}
    {admin && <AssistantSkillsPanel api="/company/assistant/skills/" open={!pages.includes('admin')} target={skillsTarget}/>}
    {createPortal(<div className="assistant-bot-side">
      {/* The owner (2026-11-25): the routines are in the agent panel's Routines view, as an agent's are.
        * Admin routine results render inline inside the Routines tab; extension records open on their page until migrated. */}
      <AssistantRoutines key={which} api={admin ? '/company/assistant/routines/' : bot?.routines || ''} assistant={which}
        open={!pages.includes(which) && !(admin && adminResults)}
        target={routinesTarget}
        prefill={admin ? prefill : undefined}
        onQuickAdd={admin ? sentence => askAssistantRoutine(current.id, sentence) : undefined}
        onAskEdit={routine => askAssistantEdit(current.id, routine)}
        onSaved={admin ? () => setDraftSerial(value => value + 1) : undefined}
        onListing={admin ? listing => setAdminMeta(prev => ({...prev, routineCost: listing.cost})) : undefined}
        onResults={id => {
          if (admin) setAdminResults(id);
          else location.hash = `assistant=${which}&routine=${id}`;
        }}/>
      {!admin && bot && <bot.PageButton/>}
      {conversation && <CardList key={conversation} kind={current.kind} conversation={conversation}
        refreshKey={admin ? draftSerial : 0} onOpenDraft={admin ? openDraft : undefined}/>}
      {admin && shell && <Slot name="assistant.starter" props={{shell, place: 'composer'}}/>}
    </div>, target)}
  </>;
}

/** Mount the relay and the assistant bot side panel; the app calls this when the shell offers the assistant bots. */
export function mountAssistantBots(target: HTMLElement | null, topTarget: HTMLElement | null = null, shell?: Bootstrap['shell']) {
  const host = document.createElement('div');
  host.hidden = true;
  document.body.appendChild(host);
  const root = createRoot(host);
  root.render(<AssistantBots target={target} topTarget={topTarget} shell={shell}/>);
  return {clear() { root.unmount(); host.remove(); }};
}
