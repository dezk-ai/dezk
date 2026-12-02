/* ADR 0202: "Your skills" in the bot's Skills panel. A personal skill is a folder on the
 * member's computer; the page lists, reads, saves, and deletes it through the Files edge
 * skills routes, and selects it for the member's own bots through the chat actions.
 * The page grants nothing: the edge, the guest, and the content service check every call.
 * It never starts the computer by itself and never repeats a write automatically. */
import {useEffect, useId, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import {ConfirmButton} from './confirm';
import {openBeside} from './panes';
import {skillBeside, skillBridge, useSkillBridge} from './skill-pane';
import {filesToken, readComputer, type ComputerStatus} from './computer-state';

export type PersonalSkill = {name: string; description: string; size: number; digest: string;
  state: 'ok' | 'too-large' | 'invalid'};
export type PersonalSelection = {name: string; description: string; selected?: number};
export type PersonalActions = {
  list: (bot: string) => Promise<PersonalSelection[]>;
  select: (bot: string, name: string, description: string) => Promise<{refused?: string}>;
  remove: (bot: string, name: string) => Promise<void>;
  forget: (name: string) => Promise<void>;
  /** The bot's name for the save message. */
  botName?: (bot: string) => string;
};
type Status = ComputerStatus;
type Listing = {skills: PersonalSkill[]; count: number; limit: number};
/* `use`: a new skill is also selected for the drawer's bot (ADR 0202 note 2026-10-21). */
type Draft = {name: string; text: string; digest: string; source: 'panel' | 'learn'; fixed: boolean; use?: boolean};

export const SKILL_NAME = /^[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,63}$/;
export const template = (name: string, description = '', body = '') =>
  `---\nname: ${name}\ndescription: ${description}\n---\n\n${body}`;
const REFUSALS: Record<string, string> = {
  exists: 'A skill with this name is already on your computer. Choose another name.',
  limit: 'You have 32 skills. Delete one before you add another.',
  changed: 'This skill changed on your computer after you opened it. Refresh, then edit it again.',
  'too-large': 'This skill is larger than 256 KiB. Make it shorter.',
  'not-found': 'This skill is no longer on your computer. Refresh.',
  'invalid-request': 'The skill could not be saved. Check the name and the text.',
};
const UNCONFIRMED = 'The change was not confirmed. Refresh before trying again.';
/* Each failure class has its own plain message; UNCONFIRMED stays only for an outcome
 * that the page cannot know (a write whose reply was lost). */
export const SKILL_MESSAGES = {
  restart: 'Personal skills need a computer restart. Open Manage computer under the computer screen, choose Restart computer, then save again.',
  off: 'Your computer is not on. Start it to change your skills.',
  filter: 'Your session or a security filter refused the save. Reload the page and try again.',
  size: 'This skill is too large to send. SKILL.md can be at most 64 KiB.',
  busy: 'Files is busy with another change. Try again in a moment.',
  unreachable: 'Files could not reach your computer. Try again.',
  unconfirmed: UNCONFIRMED,
} as const;
export type SkillFailure = keyof typeof SKILL_MESSAGES | 'refused';
const FILTER_REQUEST = 'Your session or a security filter refused the request. Reload the page and try again.';
const TEXT_LIMIT = 64 * 1024;
const frontDescription = (text: string) => (text.match(/^---\r?\n(?:[^\n]*\n)*?description:[ \t]*([^\r\n]*)/) || ['', ''])[1].trim();
const size = (bytes: number) => bytes < 1024 ? `${bytes} B` : `${Math.round(bytes / 102.4) / 10} KiB`;

/* /learn (ADR 0202) opens a drafted skill in this form before a save. */
const draftListeners = new Set<(draft: Draft) => void>();
let pendingDraft: Draft | null = null;
export function editPersonalSkillDraft(name: string, text: string) {
  const draft: Draft = {name, text, digest: '', source: 'learn', fixed: false, use: true};
  if (draftListeners.size) for (const listener of draftListeners) listener(draft);
  else pendingDraft = draft;
}

class SkillsError extends Error {
  constructor(message: string, readonly status: number, readonly code = '', readonly reason: SkillFailure = 'unconfirmed') {super(message);}
}
/* The console line names the route, the failure class, the HTTP status, and the edge's
 * error code. It never holds the skill name or text. */
function failed(url: string, reason: SkillFailure, status: number, code = '', message: string = SKILL_MESSAGES[reason as keyof typeof SKILL_MESSAGES]) {
  console.warn(`[personal-skills] ${url.split('/').slice(-2).join('/')} failed: ${reason}, HTTP ${status || 'none'}${code ? `, error ${code}` : ''}`);
  return new SkillsError(message, status, code, reason);
}

/* One authorized Files-edge client: its token is the Files token of the computer controller,
 * from the desktop authorization, as Files does. Status reads and starts go through that controller. */
async function call<T>(url: string, body: unknown = {}, retried = false): Promise<T> {
  const write = /\/workspace\/skills\/(save|delete)$/.test(url);
  let csrf: string;
  try {csrf = await filesToken(retried);} catch {throw failed(url, 'filter', 0, 'authorize', FILTER_REQUEST);}
  let response: Response;
  try {
    response = await fetch(url, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf}, body: JSON.stringify(body)});
  } catch {
    // No reply: a write may or may not have reached the computer, and a repeated save
    // is refused as `exists` or `changed`, so asking the member to try again is safe.
    throw failed(url, 'unreachable', 0);
  }
  // The edge answers 403 before any effect; one retry takes a fresh Files token.
  if (response.status === 403 && !retried) return call<T>(url, body, true);
  const json = (response.headers.get('Content-Type') || '').includes('application/json');
  const value = json ? await response.json().catch(() => null) : null;
  if (response.ok && value !== null) return value as T;
  const code = value && typeof value.error === 'string' ? value.error.slice(0, 32) : '';
  if (response.status === 422 && code) {
    throw failed(url, 'refused', 422, code, code === 'invalid-skill' && typeof value.message === 'string' ? value.message
      : REFUSALS[code] || UNCONFIRMED);
  }
  if (response.status === 409) throw failed(url, 'off', 409);
  if (response.status === 403) {
    // A firewall or other filter page is HTML; the edge's own refusal is plain text.
    throw failed(url, 'filter', 403, (response.headers.get('Content-Type') || '').includes('text/html') ? 'html' : 'edge', url.endsWith('/save') ? SKILL_MESSAGES.filter
      : FILTER_REQUEST);
  }
  if (response.status === 413 || response.status === 400 && url.endsWith('/save')) throw failed(url, 'size', response.status);
  if (response.status === 429) throw failed(url, 'busy', 429);
  if (response.status === 404) {
    // The edge answers 404 for every other failure, also when the computer's image has
    // no workspace-skills-v1. That check comes before any guest call.
    const status = await readComputer();
    if (status.state === 'awake' && status.skills === false) throw failed(url, 'restart', 404, 'no-skills-feature');
    if (status.state === 'asleep') throw failed(url, 'off', 404);
    throw failed(url, write ? 'unconfirmed' : 'unreachable', 404);
  }
  if (response.status >= 500) throw failed(url, 'unreachable', response.status);
  throw failed(url, 'unconfirmed', response.status);
}

/* ADR 0202 note 2026-10-21: the last skills list that this page read from the member's
 * computer, kept in memory for the page session. The skill commands use it to offer every
 * personal skill. It is null until a list answers, and it is not cleared when the computer
 * goes to sleep: the names stay true until the member changes the folder. A later list
 * replaces it. It is never stored in the browser, and it grants nothing. */
let lastListing: PersonalSkill[] | null = null;
const listingListeners = new Set<() => void>();
function remember(listed: Listing | null | undefined) {
  if (!listed || !Array.isArray(listed.skills)) return;
  lastListing = listed.skills.filter(item => item && typeof item.name === 'string');
  for (const listener of listingListeners) listener();
}
/** The personal skills from the last list this page read, or null when none was read. */
export function knownPersonalSkills(): PersonalSkill[] | null { return lastListing; }
export function subscribePersonalSkills(listener: () => void) {
  listingListeners.add(listener); return () => { listingListeners.delete(listener); };
}

/** ADR 0202 /learn: the draft card's reads and its Save, through the same Files edge routes. */
/** The digest of an existing skill of that name from the list, or null when the list has none. */
export async function listedSkillDigest(name: string): Promise<string | null> {
  const listed = await call<Listing>('/workspace/skills/list');
  remember(listed);
  const found = Array.isArray(listed.skills) ? listed.skills.find(item => item.name === name) : undefined;
  return found && found.digest ? found.digest : null;
}
export async function personalSkillDigest(name: string): Promise<string> {
  const value = await call<{name: string; digest: string}>('/workspace/skills/read', {name});
  if (typeof value.digest !== 'string' || !/^[0-9a-f]{64}$/.test(value.digest)) throw failed('/workspace/skills/read', 'unreachable', 200, 'digest');
  return value.digest;
}
/** One personal skill's SKILL.md and digest, for the skill pane. */
export async function readPersonalSkill(name: string) {
  const value = await call<{name: string; text: string; digest: string}>('/workspace/skills/read', {name});
  if (typeof value.text !== 'string') throw failed('/workspace/skills/read', 'unreachable', 200, 'text');
  return value;
}
export function skillTextTooLarge(text: string) {
  return new TextEncoder().encode(text).length > TEXT_LIMIT;
}
export async function savePersonalSkill(name: string, text: string, digest: string, source: 'panel' | 'learn') {
  if (skillTextTooLarge(text)) throw failed('/workspace/skills/save', 'size', 0, 'local', 'SKILL.md is larger than 64 KiB. Make it shorter.');
  await call('/workspace/skills/save', {name, text, digest, source});
}
export const skillErrorText = (error: unknown) => error instanceof SkillsError ? error.message : UNCONFIRMED;
export const skillFailure = (error: unknown): {reason: SkillFailure; code: string} =>
  error instanceof SkillsError ? {reason: error.reason, code: error.code} : {reason: 'unconfirmed', code: ''};

/* ADR 0209 phase 1: the answer this page gives an assistant's personal skill read. The page
 * reads the member's own computer through the Files edge skills routes with its own Files token,
 * so the control plane never calls into the data plane; the server checks the closed shape. It
 * never starts the computer and never throws. */
export type AssistantSkillAnswer = {rows: unknown[]} | {computer: 'off' | 'restart' | 'unavailable'} | {missing: true};
export async function assistantSkillAnswer(kind: 'skills_list' | 'skill_read', name?: string | null): Promise<AssistantSkillAnswer> {
  const status = await readComputer();
  if (status.state === 'asleep') return {computer: 'off'};
  if (status.state !== 'awake') return {computer: 'unavailable'};
  if (!status.skills) return {computer: 'restart'};
  try {
    if (kind === 'skills_list') {
      const listed = await call<Listing>('/workspace/skills/list');
      remember(listed);
      if (!Array.isArray(listed.skills)) return {computer: 'unavailable'};
      return {rows: listed.skills.slice(0, 48).map(item => ({name: String(item.name),
        description: typeof item.description === 'string' ? item.description.slice(0, 800) : ''}))};
    }
    if (typeof name !== 'string' || !name) return {missing: true};
    const value = await call<{name: string; text: string}>('/workspace/skills/read', {name});
    if (typeof value.text !== 'string') return {computer: 'unavailable'};
    return {rows: [{name: value.name, text: value.text.slice(0, 16000)}]};
  } catch (error) {
    const {reason, code} = skillFailure(error);
    if (code === 'not-found') return {missing: true};
    if (reason === 'off') return {computer: 'off'};
    if (reason === 'restart') return {computer: 'restart'};
    return {computer: 'unavailable'};
  }
}

export function PersonalSkills({bot, botOwned, actions}: {bot: string; botOwned: boolean; actions: PersonalActions}) {
  const [status, setStatus] = useState<Status | null>(null);
  const [listing, setListing] = useState<Listing | null>(null);
  const [selected, setSelected] = useState<PersonalSelection[] | null>(null);
  const [draft, setDraftState] = useState<Draft | null>(null);
  const {slot} = useSkillBridge();
  /* A draft opens in the skill pane beside the chat when the screen has room; the pane shows this
   * form through a portal. Without a pane, or after the member closes it, the form stays in this section. */
  const openDraft = (value: Draft | null) => {
    setDraftState(value);
    const key = value ? value.fixed ? value.name : '' : null;
    skillBridge.editing(key);
    if (key !== null && skillBeside()) openBeside({kind: 'skill', scope: 'personal', name: key});
  };
  const [busy, setBusy] = useState('');
  const [note, setNote] = useState<{text: string; error: boolean} | null>(null);
  const epoch = useRef(0), currentBot = useRef(bot);
  currentBot.current = bot;
  const heading = useId();

  async function refresh() {
    const mine = ++epoch.current;
    try {
      const value = await readComputer();
      if (mine !== epoch.current) return;
      setStatus(value);
      if (value.state !== 'awake' || !value.skills) {setListing(null); return;}
      const listed = await call<Listing>('/workspace/skills/list');
      remember(listed);
      if (mine === epoch.current) setListing(listed);
    } catch {
      if (mine === epoch.current) {setStatus({state: 'unavailable'}); setListing(null);}
    }
  }
  async function refreshSelection() {
    if (!bot || !botOwned) {setSelected([]); return;}
    const wanted = bot;
    try {
      const items = await actions.list(wanted);
      if (wanted === currentBot.current) setSelected(Array.isArray(items) ? items : []);
    } catch {
      if (wanted === currentBot.current) setSelected(null);
    }
  }
  // The panel is mounted while it is closed; read only while the section is on screen,
  // so a closed panel adds no status read and no Files authorization.
  const sectionRef = useRef<HTMLElement | null>(null);
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    const element = sectionRef.current;
    if (!element || typeof IntersectionObserver === 'undefined') {setVisible(true); return;}
    const observer = new IntersectionObserver(entries => setVisible(entries.some(entry => entry.isIntersecting)));
    // The whole panel, not this section: a long skill list above must not hold this list back (ADR 0269).
    observer.observe(element.parentElement || element);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {if (visible) void refresh();}, [visible]);
  useEffect(() => {if (visible) {setSelected(null); void refreshSelection();}}, [bot, botOwned, visible]);
  useEffect(() => {
    const open = (value: Draft) => {openDraft(value); setNote(null);};
    draftListeners.add(open);
    if (pendingDraft) {open(pendingDraft); pendingDraft = null;}
    skillBridge.editor(name => void editLatest.current(name));
    return () => {draftListeners.delete(open); skillBridge.editor(null); skillBridge.editing(null);};
  }, []);
  async function run(key: string, action: () => Promise<string>) {
    if (busy) return;
    setBusy(key); setNote(null);
    try {setNote({text: await action(), error: false});}
    catch (error) {setNote({text: error instanceof SkillsError ? error.message : UNCONFIRMED, error: true});}
    finally {setBusy('');}
  }
  async function edit(name: string) {
    await run('edit:' + name, async () => {
      const value = await readPersonalSkill(name);
      openDraft({name: value.name, text: value.text, digest: value.digest, source: 'panel', fixed: true});
      return '';
    });
  }
  const editLatest = useRef(edit);
  editLatest.current = edit;
  async function save(current: Draft) {
    await run('save', async () => {
      if (!SKILL_NAME.test(current.name)) throw new SkillsError('Use 1 to 64 lowercase letters, digits, and single hyphens for the name.', 0);
      await savePersonalSkill(current.name, current.text, current.digest, current.source);
      // A new skill's pane becomes the saved skill's pane.
      if (!current.fixed && skillBeside()) openBeside({kind: 'skill', scope: 'personal', name: current.name},
        open => open.kind === 'skill' && open.scope === 'personal' && !open.name);
      openDraft(null);
      skillBridge.saved();
      await refresh();
      if (!(current.use && !current.digest && botOwned && bot)) return `Saved ${current.name}.`;
      // A failed or refused selection keeps the save and says that the bot does not use it.
      const target = bot, label = actions.botName?.(target) || 'this agent';
      let refused = '';
      try {
        const result = await actions.select(target, current.name, frontDescription(current.text));
        refused = result?.refused || '';
      } catch {
        refused = 'Choose Use with this agent to try again.';
      }
      await refreshSelection();
      return refused ? `Saved ${current.name}. It was not added to ${label}. ${refused}` : `Saved and added to ${label}.`;
    });
  }
  async function remove(skill: PersonalSkill) {
    await run('delete:' + skill.name, async () => {
      await call('/workspace/skills/delete', {name: skill.name, digest: skill.digest});
      // Delete also removes the skill from every bot selection of the member.
      let forgotten = true;
      try {await actions.forget(skill.name);} catch {forgotten = false;}
      await Promise.all([refresh(), refreshSelection()]);
      return forgotten ? `Deleted ${skill.name}.` : `Deleted ${skill.name}. Remove it from your agents, then refresh.`;
    });
  }
  async function toggle(name: string, description: string, on: boolean) {
    await run('select:' + name, async () => {
      if (on) {
        const result = await actions.select(bot, name, description);
        if (result?.refused) throw new SkillsError(result.refused, 0);
      } else {
        await actions.remove(bot, name);
      }
      await refreshSelection();
      return on ? `This agent now uses ${name}.` : `This agent no longer uses ${name}.`;
    });
  }

  if (status && status.state === 'awake' && !status.skills) return null;
  const chosen = new Set((selected || []).map(item => item.name));
  const present = new Set((listing?.skills || []).map(item => item.name));
  const missing = (selected || []).filter(item => listing && !present.has(item.name));
  const inPane = !!draft && !!slot;
  const form = draft && <SkillForm draft={draft} busy={busy === 'save'} offerUse={botOwned && !!bot} onChange={setDraftState} onSave={save}
    onCancel={() => {openDraft(null); setNote(null);}}/>;
  const noteLine = note?.text && <p className={'skill-note' + (note.error ? ' error' : '')} role={note.error ? 'alert' : 'status'}>{note.text}</p>;
  return <section ref={sectionRef} className="personal-skills" aria-labelledby={heading} tabIndex={-1}>
    <div className="section-row">
      <p className="eyebrow" id={heading}>YOUR SKILLS</p>
      {listing && <span className="muted small num">{listing.count} of {listing.limit}</span>}
    </div>
    <p className="muted small">Your own skills are files on your computer. Any of your agents on it can read them. Choose which agents use each one. Skill text does not change your company's rules.</p>
    {!status ? <p className="muted small">Checking your computer…</p>
      : status.state === 'asleep' ? <div className="personal-skills-off">
          {/* ADR 0269: the page never offers to start the computer. Selections are on the host. */}
          <p className="muted small">Your own skills not used here show when your computer is on.</p>
          {botOwned && bot && (selected || []).length > 0 && <ul className="skill-list personal-skill-list">
            {(selected || []).map(item => <li key={item.name} className="chat-skill personal-skill"><div className="skill-main">
              <span className="skill-name">{item.name}</span>
              <span className="skill-description">{item.description || 'No description.'}</span>
              <label className="personal-skill-use"><input type="checkbox" checked disabled={!!busy}
                onChange={() => void toggle(item.name, item.description, false)}/> Use with this agent</label>
            </div></li>)}
          </ul>}</div>
      : status.state !== 'awake' ? <div className="personal-skills-off">
          <p className="muted small">Your skills are not available right now.</p>
          <button type="button" className="secondary" disabled={!!busy} onClick={() => void refresh()}>Refresh</button></div>
      : <>
        {inPane ? <p className="muted small">{draft.fixed ? `Editing ${draft.name}` : 'Writing a new skill'} beside the chat.</p>
          : draft ? form
          : <div className="personal-skills-tools">
              <button type="button" className="secondary" disabled={!!busy || !listing || listing.count >= listing.limit}
                onClick={() => openDraft({name: '', text: template(''), digest: '', source: 'panel', fixed: false, use: true})}>New skill</button>
              <button type="button" className="secondary" disabled={!!busy} onClick={() => void Promise.all([refresh(), refreshSelection()])}>Refresh</button>
              {listing && listing.count >= listing.limit && <span className="muted small">{REFUSALS.limit}</span>}
            </div>}
        <ul className="skill-list personal-skill-list">
          {!listing ? <li className="muted">Loading…</li>
            : !listing.skills.length ? <li className="muted">No skills of your own yet.</li>
            : listing.skills.map(skill => <li key={skill.name} className="chat-skill personal-skill">
                <div className="skill-main">
                  <span className="skill-name">{skill.name}<span className="skill-tag">
                    {skill.state === 'too-large' ? 'too large to use' : skill.state === 'invalid' ? 'not a valid skill' : size(skill.size)}</span></span>
                  <span className="skill-description">{skill.description || 'No description.'}</span>
                  {botOwned && bot && <label className="personal-skill-use">
                    <input type="checkbox" checked={busy === 'select:' + skill.name ? !chosen.has(skill.name) : chosen.has(skill.name)} disabled={!!busy || selected === null
                      || (skill.state !== 'ok' && !chosen.has(skill.name))}
                      onChange={event => void toggle(skill.name, skill.description, event.target.checked)}/>
                    Use with this agent</label>}
                </div>
                <div className="skill-actions">
                  <button type="button" className="secondary" disabled={!!busy || skill.state === 'too-large'}
                    aria-label={`Edit ${skill.name}`} onClick={() => void edit(skill.name)}>Edit</button>
                  <ConfirmButton label="Delete" ariaLabel={`Delete ${skill.name}`} danger disabled={!!busy}
                    confirm="Delete skill" cancel="Keep skill"
                    question={`Delete ${skill.name} and all its files from your computer? Your agents stop using it.`}
                    onConfirm={() => void remove(skill)}/>
                </div>
              </li>)}
          {missing.map(item => <li key={'missing:' + item.name} className="chat-skill personal-skill missing">
            <div className="skill-main"><span className="skill-name">{item.name}<span className="skill-tag">not on your computer</span></span></div>
            <div className="skill-actions"><button type="button" className="secondary" disabled={!!busy}
              aria-label={`Stop using ${item.name} with this agent`} onClick={() => void toggle(item.name, '', false)}>Remove from agent</button></div>
          </li>)}
        </ul>
        {listing && listing.count > listing.skills.length && <p className="muted small">The panel shows the first {listing.skills.length} skills by name.</p>}
        {!botOwned && bot && <p className="muted small">Only the agent's creator chooses which skills it uses.</p>}
      </>}
    {!inPane && noteLine}
    {inPane && createPortal(<>{form}{noteLine}</>, slot)}
  </section>;
}

function SkillForm({draft, busy, offerUse, onChange, onSave, onCancel}: {draft: Draft; busy: boolean; offerUse: boolean;
    onChange: (draft: Draft) => void; onSave: (draft: Draft) => void; onCancel: () => void}) {
  const nameId = useId(), textId = useId(), hintId = useId();
  const first = useRef<HTMLInputElement | HTMLTextAreaElement | null>(null);
  useEffect(() => {first.current?.focus();}, []);
  const rename = (name: string) => {
    // Keep the front matter name equal to the folder name while it still matches.
    const text = draft.text.replace(/^(---\r?\nname:)[^\n]*$/m, (whole, head) =>
      whole.trim() === `${head}${draft.name ? ' ' + draft.name : ''}`.trim() ? `${head} ${name}` : whole);
    onChange({...draft, name, text});
  };
  return <form className="personal-skill-form" aria-label={draft.digest ? `Edit ${draft.name}` : 'New skill'}
    onSubmit={event => {event.preventDefault(); onSave(draft);}}
    onKeyDown={event => {if (event.key === 'Escape' && !busy) onCancel();}}>
    <label htmlFor={nameId}>Name</label>
    <input id={nameId} ref={draft.fixed ? undefined : first as any} value={draft.name} readOnly={draft.fixed}
      autoComplete="off" spellCheck={false} maxLength={64} aria-describedby={hintId}
      onChange={event => rename(event.target.value)}/>
    <label htmlFor={textId}>SKILL.md</label>
    <textarea id={textId} ref={draft.fixed ? first as any : undefined} value={draft.text} rows={12} spellCheck={false}
      onChange={event => onChange({...draft, text: event.target.value})}/>
    <p id={hintId} className="muted small">Lowercase letters, digits, and single hyphens. Start SKILL.md with name and description. At most 64 KiB.</p>
    {offerUse && !draft.digest && <label className="personal-skill-use">
      <input type="checkbox" checked={!!draft.use} disabled={busy}
        onChange={event => onChange({...draft, use: event.target.checked})}/>
      Use with this agent</label>}
    <div className="personal-skill-form-actions">
      <button type="submit" disabled={busy}>{busy ? 'Saving…' : 'Save'}</button>
      <button type="button" className="secondary" disabled={busy} onClick={onCancel}>Cancel</button>
    </div>
  </form>;
}
