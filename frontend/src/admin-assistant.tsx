// ADR 0155 special bot presentation: the built-in administrative assistant is
// an entry in the bot rail that opens in the normal chat view, as a room does.
// It is not a workspace bot: the server runs its model rounds and commands in
// the control plane. This view sends the administrator's messages, answers
// the reads that stay in the data plane from the
// chat edge with the member's own published operation, and shows each
// proposal as a card that expands in place, where only the administrator
// confirms (ADR 0155 amendment "Inline confirmation"); the full review page stays a fallback. The chat controller and its composer are untouched.
import {useCallback, useEffect, useLayoutEffect, useRef, useState} from 'react';
import {createPortal, flushSync} from 'react-dom';
import {createRoot} from 'react-dom/client';
import {Answer} from './turn';
import {ConfirmButton} from './confirm';
import {NavIcon} from './nav-icons';
import {pageCsrf as csrf, sleep} from './client';
import {AssistantAbout, AssistantIntro, assistantPanel, chooseAssistantBot, useAssistantBot, useAssistantPageLink, modelSentence, useAssistantPanel, VIEW_OPENED} from './assistant-about';
import {AssistantRoutines, firstHash, linkedAssistant, linkedRoutine, RoutineDraftCard, RoutineResults, routinesAbout, type Listing, type Prefill,
  type SuggestedRoutine} from './assistant-routines';
import {Said, YOU} from './speaker';
import {messageText} from './text';
import {answerSkillRead, AssistantSkillsPanel, isSkillRead, SkillsComputerOff} from './assistant-skills';
import {readAdminRows as readRows, type AdminRead as Pending} from './assistant-data-reads';
import {ProposalCard, type Proposal} from './proposal-review';
import {Slot, slotText, useSlot} from './slots';
import type {Bootstrap} from './app-types';

// `at`: when the message was written, for the speaker line; older messages have none.
type Message = {role: 'user' | 'assistant'; text: string; at?: string};
// The areas the server says the administrator's current capabilities admit, for the starter prompts.
// docs/editions.md (amendment of 2026-11-26): an area of an extension comes from its `assistant.starter` entry, with its starter and its name.
type Area = 'people' | 'groups' | 'company_model' | 'catalog' | 'network' | 'models' | 'access' | 'computer_sizes'
  | 'security' | 'announcements' | (string & {});
// `running`: a turn is still running model rounds for this conversation, in this tab or another.
type View = {conversation: string | null; messages: Message[]; proposals: Proposal[]; pending: Pending[]; running?: boolean;
  areas?: Area[]; model?: string; drafts?: SuggestedRoutine[]};
// The page shell, for the `assistant.starter` entries that render a part of their own (props {shell, place}).
type Targets = {rail: HTMLElement; main: HTMLElement; shell?: Bootstrap['shell']};

const API = '/company/assistant/api/';
const ROUTINES = '/company/assistant/routines/';
// A running turn takes at most eight rounds of up to 90 seconds; the server drops a stale one after 150 seconds idle.
const POLL_MS = 2000, POLL_LIMIT = 450, READ_STEPS = 8;
const NAME = 'Admin assistant';
// The rail subtitle, the intro, and the About section: fixed text, never from the model or the client.
const SUBTITLE = 'Helps you manage your company. Proposes changes for you to confirm.';
const INTRO = 'The Admin assistant helps you manage your company and proposes changes for you to confirm.';
const ABOUT = 'admin-assistant-about';
// tenancy/admin_assistant.py RETENTION: a conversation is deleted 30 days after its last change.
const RETENTION_DAYS = 30;
type Starter = {area: Area; label: string; prompt: string};
/** docs/editions.md (amendment of 2026-11-26): the starters of the areas of an extension, each with the plain name of its area. */
const extensionStarters = () => useSlot('assistant.starter')
  .flatMap(entry => entry.data ? [entry.data as Starter & {name: string}] : []);
// One starter prompt for each area in scope. A chip fills the composer and never sends.
const starters = (): Starter[] => [
  {area: 'people', label: 'Pending invitations', prompt: 'Who has a pending invitation?'},
  {area: 'people', label: 'Invite people', prompt: 'Invite these people as members: '},
  {area: 'groups', label: 'Groups and their models', prompt: 'List our groups and the models each group can use.'},
  {area: 'company_model', label: 'Company model', prompt: 'Which model does the company use, and what are the choices?'},
  // docs/editions.md (amendment of 2026-11-26): the starter prompts of the areas of an extension.
  ...extensionStarters(),
  {area: 'catalog', label: 'Connectors, plugins, and skills', prompt: 'Which connectors, plugins, and skills are enabled, and who can use them?'},
  {area: 'network', label: 'Network access', prompt: 'Summarize our network access policy.'},
  {area: 'models', label: 'Models and keys', prompt: 'Which models are registered, which key does each use, and which groups can use them?'},
  {area: 'access', label: 'Who has access', prompt: 'Who can use the connector '},
  {area: 'computer_sizes', label: 'Computer sizes', prompt: 'What is the default computer size, and who has a different size?'},
  // docs/editions.md: an extension that adds more company settings names them in this starter.
  {area: 'security', label: 'Security settings', prompt: slotText('assistant.settings-prompt', 'How are sign-in, retention, and the company security settings set?')},
  {area: 'announcements', label: 'Announcements', prompt: 'Which announcements are active or upcoming?'},
  {area: 'announcements', label: 'Post a banner', prompt: 'Draft an announcement banner for everyone: '},
];
const areaNames = (): Partial<Record<Area, string>> => ({...Object.fromEntries(extensionStarters().map(starter => [starter.area, starter.name])),
  people: 'people and invitations', groups: 'groups', company_model: 'the company model',
  catalog: 'connectors, plugins, and skills', network: 'network access',
  models: 'registered models and keys', access: 'who has access', computer_sizes: 'computer sizes',
  security: 'security settings', announcements: 'announcements'});

/** The empty-state hint: the areas this administrator can ask about, in plain words. */
function hint(areas: Area[]) {
  const names = areas.map(area => areaNames()[area]!);
  if (!names.length) return 'Ask what you can do here.';
  const list = names.length > 1 ? `${names.slice(0, -1).join(', ')}, and ${names[names.length - 1]}` : names[0];
  return `Ask about ${list}. You can also ask what you can do here.`;
}

// A click on any bot or room closes the assistant; the chat controller or the room shell then draws its own view.
// A view of an extension that a click opens closes it too (VIEW_OPENED).
const CLOSERS = '#bot-list button, #new-bot, #room-rail button, #review-queue-list button, #review-queue[data-opens-room]';

function Conversation({active, shell, linked}: {active: boolean; shell?: Bootstrap['shell']; linked?: string | null}) {
  const [view, setView] = useState<View | null>(null);
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  // ADR 0209 phase 1: a personal skill read found the member's computer off.
  const [skillsOff, setSkillsOff] = useState(false);
  const [areas, setAreas] = useState<Area[]>([]);
  // The company model's display name, from the server's page read.
  const [model, setModel] = useState('');
  // An internal issue and the owner (2026-10-23): the routines are in the bot panel's Routines view; a routine's
  // results replace the conversation in the main column until Back to conversation.
  const [results, setResults] = useState<string | null>(null);
  useEffect(() => { if (linked) { setResults(linked); assistantPanel({view: 'routines'}); } }, [linked]);
  // A suggested routine opens the routine editor filled in; the person saves it there.
  const [prefill, setPrefill] = useState<Prefill | null>(null);
  const [routineCost, setRoutineCost] = useState<Listing['cost'] | undefined>(undefined);
  const end = useRef<HTMLDivElement>(null);
  // Replies come whole, not streamed: one that arrives after a send here types out (Answer reveal).
  const sentFrom = useRef(Infinity);
  const keepInView = useCallback(() => end.current?.scrollIntoView({block: 'end'}), []);
  const input = useRef<HTMLTextAreaElement>(null);
  const [expanded, setExpanded] = useState(false);
  const controlsRef = useRef<HTMLDivElement>(null);
  const measureRef = useRef<HTMLSpanElement>(null);

  useLayoutEffect(() => {
    const field = input.current;
    if (!field || !active || results) return;
    const controls = controlsRef.current, measure = measureRef.current;
    if (controls && measure && controls.clientWidth > 0) {
      const inlineInputWidth = controls.clientWidth - 50;
      const needsFullWidth = draft.includes('\n') || (inlineInputWidth > 0 && measure.offsetWidth + 12 > inlineInputWidth);
      if (needsFullWidth !== expanded) setExpanded(needsFullWidth);
    }
    field.style.height = '0px';
    const contentHeight = field.scrollHeight;
    field.style.height = Math.min(Math.max(contentHeight, 28), 140) + 'px';
    field.style.overflowY = contentHeight > 140 ? 'auto' : 'hidden';
  }, [draft, expanded, active, results]);

  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);

  const post = async (body: object): Promise<View | null> => {
    const response = await fetch(API, {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf()}, body: JSON.stringify(body)});
    const answer = await response.json().catch(() => ({}));
    if (!response.ok) { setError(answer.error || 'The assistant could not answer. Try again.'); return null; }
    return answer as View;
  };
  const load = async (): Promise<View> => {
    const response = await fetch(API, {credentials: 'same-origin'});
    if (!response.ok) throw new Error();
    const loaded = await response.json() as View;
    if (Array.isArray(loaded.areas)) setAreas(loaded.areas.filter(area => area in areaNames()));
    if (typeof loaded.model === 'string') setModel(loaded.model);
    return loaded;
  };

  /** Carry a paused or running turn to its end: answer each pause's reads from the chat edge, and
   * wait while a turn runs elsewhere, in another tab or a request this page lost. A failed read is reported as unavailable. */
  const resume = async (next: View | null): Promise<View | null> => {
    for (let steps = 0, polls = 0; next && alive.current && (next.pending.length || next.running);) {
      setView(next);
      if (next.pending.length) {
        if (++steps > READ_STEPS) break;
        const results = await Promise.all(next.pending.map(async item => {
          // ADR 0209 phase 1: a personal skill read is answered from the member's own computer.
          if (isSkillRead(item)) return answerSkillRead(item, () => setSkillsOff(true));
          try { return {call: item.call, rows: await readRows(item)}; } catch { return {call: item.call}; }
        }));
        const answered = await post({conversation: next.conversation, results});
        if (answered) { next = answered; continue; }
        // Another tab may have answered or replaced this pause; show what the server now holds.
        next = await load();
        break;
      }
      if (++polls > POLL_LIMIT) break;
      await sleep(POLL_MS);
      next = await load();
    }
    return next;
  };

  useEffect(() => {
    if (!active || view) return;
    load().then(async loaded => {
      setView(loaded);
      if (!loaded.pending.length && !loaded.running) return;
      setBusy(true);
      try { const done = await resume(loaded); if (done && alive.current) setView(done); }
      catch { setError('The assistant could not answer. Try again.'); }
      finally { if (alive.current) setBusy(false); }
    }).catch(() => setError('The assistant could not be loaded. Try refreshing.'));
  }, [active, view]);
  useEffect(() => { end.current?.scrollIntoView({block: 'end'}); }, [view, busy, active]);

  const send = async () => {
    const text = draft.trim();
    if (!text || busy) return;
    setBusy(true); setError(''); setDraft('');
    const before = view;
    sentFrom.current = before?.messages.length ?? 0;
    setView(current => ({conversation: current?.conversation || null, proposals: current?.proposals || [], pending: [],
      drafts: current?.drafts || [], messages: [...(current?.messages || []), {role: 'user', text, at: new Date().toISOString()}]}));
    let sent = false;
    try {
      const first = await post({conversation: before?.conversation || undefined, message: text});
      if (!first) { setView(before); setDraft(text); return; }
      sent = true;
      const next = await resume(first);
      if (next) setView(next);
    } catch {
      setError('The assistant could not answer. Try again.');
      if (!sent) {
        // The message never reached the assistant; take it out of the transcript and keep it in the composer.
        setView(before); setDraft(text);
      } else {
        try { setView(await load()); } catch { /* The transcript stays as last shown. */ }
      }
    } finally { setBusy(false); }
  };

  /** Close this conversation on the server, which keeps it, and show the empty new one. */
  const startNew = async () => {
    if (busy || !view?.conversation) return;
    setBusy(true); setError('');
    try {
      const fresh = await post({conversation: view.conversation, new: true});
      if (!fresh) return;
      if (Array.isArray(fresh.areas)) setAreas(fresh.areas.filter(area => area in areaNames()));
      setView(fresh); setDraft('');
    } catch { setError('A new conversation could not be started. Try again.'); }
    finally { setBusy(false); }
  };

  const messages = view?.messages || [];
  const head = document.querySelector<HTMLElement>('#overview .chat-meta');
  const started = Boolean(view?.conversation && (messages.length || view.proposals.length));
  // Each card follows the message it was proposed after; a card recorded without a position comes first.
  const cardsAfter = (count: number) => [...(view?.proposals || [])
    .filter(proposal => Math.min(proposal.after ?? 0, messages.length) === count)
    .map(proposal => <ProposalCard key={proposal.url} proposal={proposal} csrf={csrf} onChanged={reread}/>),
    ...(view?.drafts || []).filter(draft => Math.min(draft.after ?? 0, messages.length) === count)
      .map(draft => <RoutineDraftCard key={draft.id} draft={draft} busy={busy}
        onOpen={focus => { setPrefill({draft, focus, key: Date.now()}); assistantPanel({view: 'routines', show: true}); }}/>)];
  /** A saved routine: read the conversation again, so a saved suggestion says so. */
  const reread = () => { load().then(loaded => { if (alive.current) setView(loaded); }).catch(() => {}); };
  const canSend = !busy && !!draft.trim();
  return <>
    <AssistantAbout open={active} id={ABOUT} name={NAME} glyph={<NavIcon name="settings"/>} lookUp={areas.map(area => areaNames()[area]!.replace(/^./, first => first.toUpperCase()))}
      none="It can look up only what your current roles allow." lines={[
        'The Admin assistant helps you manage your company in plain words.',
        // docs/editions.md: only an extension's slot text names the roles of the extension.
        `${slotText('assistant.who-can-use', 'Administrators and owners can use it, each within what their roles allow.')} Each person sees only their own conversations.`,
        'It never changes anything by itself. It prepares a proposal, and nothing changes until you confirm it on its card.',
        modelSentence(model),
        `Conversations are kept for ${RETENTION_DAYS} days after the last change. New conversation starts a fresh one.`]}
      routines={routinesAbout(routineCost)}/>
    <AssistantSkillsPanel api="/company/assistant/skills/" open={active}/>
    <AssistantRoutines api={ROUTINES} assistant="admin" open={active} about={ABOUT} prefill={prefill} onSaved={reread}
      onListing={listing => setRoutineCost(listing.cost)}
      onResults={id => { setResults(id); assistantPanel({hide: true}); }}/>
    {active && head && createPortal(<span className="assistant-head-actions">
      {started && !results && <ConfirmButton id="assistant-new"
        label={<svg className="composer-icon" width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"><path d="M11 4H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h9a2 2 0 0 0 2-2v-6"/><path d="M15.5 2.5a1.8 1.8 0 0 1 2.5 2.5L10.5 12.5 7 13.5l1-3.5 7.5-7.5z"/></svg>}
        title="New conversation" ariaLabel="New conversation"
        heading="Start a new conversation?"
        question="The current one is kept for your records." confirm="Start new" cancel="Cancel"
        className="icon new-chat-button" disabled={busy} onConfirm={() => { setError(''); return startNew(); }} wait modal/>}</span>, head)}
    {active && results && <RoutineResults api={ROUTINES} assistant="admin" id={results} name={NAME} onBack={() => setResults(null)}/>}
    <section hidden={Boolean(results)} id="assistant-history" className="thread assistant-thread" aria-label={NAME}>
      {!messages.length && <div className="assistant-empty">
        <AssistantIntro text={INTRO} about={ABOUT}/>
        <p>{hint(areas)}</p>
        <p className="muted small">The assistant can prepare a change. Nothing changes until you review the proposal and confirm it.</p>
        <div className="assistant-starters" role="group" aria-label="Starter prompts">
          {[{area: null, label: 'What can I do?', prompt: 'What can I do here with my current roles?'},
            ...starters().filter(starter => areas.includes(starter.area))].map(starter =>
            <button key={starter.label} type="button" className="chip assistant-starter" disabled={busy}
              onClick={() => { setDraft(starter.prompt); input.current?.focus(); }}>{starter.label}</button>)}
        </div>
        {shell && <Slot name="assistant.starter" props={{shell, place: 'intro'}}/>}</div>}
      {cardsAfter(0)}
      {messages.map((message, index) => <div key={index} className={'said-item ' + message.role}>
        <Said who={message.role === 'user' ? YOU : NAME} at={message.at} person={message.role === 'user'} className="chat-turn">
          {message.role === 'user' ? <p className="chat-user">{messageText(message.text)}</p> : <Answer text={message.text} unverified={false} reveal={index > sentFrom.current} onPaint={keepInView}/>}
        </Said>
        {cardsAfter(index + 1)}
      </div>)}
      {busy && <div className="said-item assistant assistant-working">
        <Said who={NAME} person={false} className="chat-turn log-row bot running">
          <div className="assistant-working-row">
            <span className="run-track">
              <span className="run-bar" role="progressbar" aria-label="Working">
                <span className="run-bar-sweep assistant-run-sweep"/>
              </span>
            </span>
            <span className="visually-hidden" role="status">Working…</span>
          </div>
        </Said>
      </div>}
      <div ref={end}/>
    </section>
    {skillsOff && !results && <SkillsComputerOff onDismiss={() => setSkillsOff(false)}/>}
    {error && !results && <p className="error assistant-notice" role="alert">{error}</p>}
    <div hidden={Boolean(results)} className="promptbar-anchor assistant-promptbar-host">
      <form hidden={Boolean(results)} id="assistant-composer" className={'composer promptbar assistant-promptbar' + (expanded ? ' expanded' : '')}
        onSubmit={event => { event.preventDefault(); void send(); }}>
        <span ref={measureRef} aria-hidden="true" className="promptbar-measure">{draft}</span>
        <div ref={controlsRef} className="promptbar-controls">
          <div className="composer-field promptbar-field">
            <label htmlFor="assistant-text" className="visually-hidden">Message to {NAME}</label>
            <textarea id="assistant-text" ref={input} rows={1} maxLength={4000} value={draft} disabled={busy}
              placeholder="For example: who has a pending invitation?" onChange={event => setDraft(event.target.value)}
              onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void send(); } }}/>
          </div>
          <span className="promptbar-actions">
            <button type="submit" className={'promptbar-action-btn' + (canSend ? ' ready' : '')}
              title={busy ? 'Working…' : 'Send'} aria-label="Send" disabled={!canSend}>
              <svg className="action-send-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
                <path d="M21.5 2.5L10.5 13.5M21.5 2.5l-7 19-4-8-8-4 19-7z"/>
              </svg>
            </button>
          </span>
        </div>
        {/* Inside the composer as its own line, so the main column's layout never places it beside the rail. */}
        {shell && <Slot name="assistant.starter" props={{shell, place: 'composer'}}/>}
      </form>
    </div>
  </>;
}

function AssistantShell({targets}: {targets: Targets}) {
  const [open, setOpen] = useState(false);
  // An alert link opens this assistant at one routine's results.
  const [linked, setLinked] = useState<string | null>(null);
  useEffect(() => {
    // The page's router may rewrite the hash first, so read the link's own URL.
    const follow = (hash: string) => {
      const routine = linkedRoutine('admin', hash);
      if (routine) { setLinked(routine); setOpen(true); } else if (linkedAssistant('admin', hash)) setOpen(true);
    };
    follow(firstHash('admin'));
    const changed = (event: HashChangeEvent) => follow(new URL(event.newURL).hash);
    window.addEventListener('hashchange', changed);
    return () => window.removeEventListener('hashchange', changed);
  }, []);
  useAssistantPanel('admin', open);
  const bot = useAssistantBot('admin');
  useAssistantPageLink('admin', useCallback(() => setOpen(true), []));
  useEffect(() => {
    if (!open) return;
    targets.main.hidden = false;
    const line = document.getElementById('chat-bot-line'), status = document.getElementById('chat-status');
    const link = document.getElementById('conversation-link'), avatar = document.getElementById('chat-bot-avatar');
    const saved = {line: line?.textContent ?? '', lineHidden: line?.hidden, linkHidden: link?.hidden};
    // The header avatar is the bot list's portal: cover it, as a room does, and never replace its content.
    avatar?.classList.add('assistant-head-avatar');
    if (line) { line.textContent = NAME; line.hidden = false; }
    if (link) link.hidden = true;
    if (status) status.textContent = '';
    document.body.classList.add('assistant-open');
    return () => {
      if (line) { line.textContent = saved.line; if (saved.lineHidden !== undefined) line.hidden = saved.lineHidden; }
      if (link && saved.linkHidden !== undefined) link.hidden = saved.linkHidden;
      avatar?.classList.remove('assistant-head-avatar');
      targets.main.hidden = true;
      document.body.classList.remove('assistant-open');
      // The chat controller redraws its own header, as when a room closes.
      window.dispatchEvent(new CustomEvent('platform-room-closed'));
    };
  }, [open, targets]);
  useEffect(() => {
    const close = (event: Event) => { if ((event.target as Element).closest(CLOSERS)) setOpen(false); };
    // A custom event has no click priority, so the close commits now, before the other view opens.
    const opened = () => flushSync(() => setOpen(false));
    document.addEventListener('click', close, true);
    window.addEventListener(VIEW_OPENED, opened);
    return () => { document.removeEventListener('click', close, true); window.removeEventListener(VIEW_OPENED, opened); };
  }, []);
  return <>
    {createPortal(<ul className="bot-list assistant-rail-list" aria-label={NAME}><li className="bot-rail-row" data-current={(open || bot.current) ? 'true' : undefined}>
      <button id="admin-assistant-entry" className={'bot-item' + (open || bot.current ? ' active' : '')} type="button" aria-pressed={open || bot.current}
        data-rail-tooltip={NAME} onClick={() => { setOpen(!bot.id); if (bot.id) chooseAssistantBot(bot.id); }}>
        <span className="bot-avatar-shell"><span className="avatar small assistant-avatar" aria-hidden="true"><NavIcon name="settings"/></span></span>
        <span className="bot-text"><span className="bot-name"><span className="bot-title">{NAME}</span><span className="bot-tag">Admin</span></span>
          <span className="bot-preview">{SUBTITLE}</span></span>
      </button></li></ul>, targets.rail)}
    {createPortal(<Conversation active={open} shell={targets.shell} linked={linked}/>, targets.main)}
  </>;
}

/** Mount the assistant's rail entry and main column; both shells call this. */
export function mountAssistantShell(targets: Targets) {
  const host = document.createElement('div');
  host.hidden = true;
  document.body.appendChild(host);
  const root = createRoot(host);
  root.render(<AssistantShell targets={targets}/>);
  return {clear() { root.unmount(); host.remove(); }};
}
