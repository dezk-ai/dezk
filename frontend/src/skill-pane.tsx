/* Owner, 2026-11-18: a skill's SKILL.md in a pane beside the chat, wide enough to read,
 * with Copy and Download. A pane spec names a scope and a skill and grants nothing: a Platform or
 * Company skill is read through /skills/text.json, and the member's own skill through the Files edge
 * skills routes, which check each read as before.
 * The editor of a personal skill stays the Your skills form; on a screen with room for panes, that form
 * shows in this pane through a portal, so its save, digest, and selection rules do not change. */
import {useEffect, useState, useSyncExternalStore} from 'react';
import {CodeView} from './code-preview';
import {languageOf} from './code-languages';
import {paneRoom} from './pane-spec';
import {readPersonalSkill, skillErrorText} from './personal-skills-api';

export type SkillScope = 'platform' | 'company' | 'personal';
const SCOPE_LABELS: Record<SkillScope, string> = {platform: 'Platform skill', company: 'Company skill', personal: 'Your skill'};

const MAX_SKILL_TEXT_CACHE = 32;
const SKILL_TEXT_TTL_MS = 60_000;
const skillTextCache = new Map<string, {text: string; at: number}>();
let skillTextCacheGen = 0;

function clearSkillTextCache() {
  skillTextCacheGen++;
  skillTextCache.clear();
}
if (typeof window !== 'undefined') {
  window.addEventListener('platform-signed-out', clearSkillTextCache);
  window.addEventListener('pagehide', clearSkillTextCache);
}

/** The text of a Platform or Company skill of this install, optionally at a specific revision. */
export async function readCatalogSkillText(scope: string, name: string, revision?: number) {
  const key = revision === undefined ? `${scope}:${name}` : `${scope}:${name}@${revision}`;
  const cached = skillTextCache.get(key);
  const now = Date.now();
  if (cached && now - cached.at >= 0 && now - cached.at < SKILL_TEXT_TTL_MS) {
    skillTextCache.delete(key);
    skillTextCache.set(key, cached);
    return cached.text;
  }
  const gen = skillTextCacheGen;
  const query = new URLSearchParams({scope, name, ...(revision === undefined ? {} : {revision: String(revision)})});
  const response = await fetch('/skills/text.json?' + query, {credentials: 'same-origin'});
  const value = response.ok ? await response.json().catch(() => null) : null;
  if (typeof value?.text !== 'string') throw new Error('Skill text is unavailable.');
  const text = value.text as string;
  if (gen === skillTextCacheGen) {
    if (skillTextCache.has(key)) skillTextCache.delete(key);
    skillTextCache.set(key, {text, at: Date.now()});
    while (skillTextCache.size > MAX_SKILL_TEXT_CACHE) {
      const oldest = skillTextCache.keys().next().value;
      if (oldest === undefined) break;
      skillTextCache.delete(oldest);
    }
  }
  return text;
}

/** Whether a skill opens beside the chat. It needs room for the chat, the pane, and the Skills panel together
 * (two pane columns); a phone or a tablet keeps the text and the form in the panel. */
export const skillBeside = () => paneRoom(window.innerWidth) > 1;

/* The Your skills form and this pane meet here. `editing` names the open draft: a skill name, '' for a new
 * skill, or null. `slot` is the element of the pane that shows that draft. `edit` asks the form to open a
 * skill. `saved` counts saves, so a read view reads the text again. Nothing here is stored or grants anything. */
export type SkillNote = {name: string; text: string; error: boolean};
type Bridge = {editing: string | null; slot: HTMLElement | null; saved: number; note: SkillNote | null; edit: ((name: string) => void) | null};
let bridge: Bridge = {editing: null, slot: null, saved: 0, note: null, edit: null};
const listeners = new Set<() => void>();
function change(next: Partial<Bridge>) {
  bridge = {...bridge, ...next};
  listeners.forEach(listener => listener());
}
const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };
export const useSkillBridge = () => useSyncExternalStore(subscribe, () => bridge);
export const skillBridge = {
  editing(name: string | null) { if (bridge.editing !== name) change({editing: name}); },
  saved() { change({saved: bridge.saved + 1}); },
  note(note: SkillNote | null) { change({note}); },
  editor(edit: ((name: string) => void) | null) { change({edit}); },
};

// One stable ref callback: React calls it only when the pane's editor element mounts or unmounts.
const holdSlot = (element: HTMLDivElement | null) => { if (bridge.slot !== element) change({slot: element}); };

export function skillPaneTitle(name: string) {
  return name || 'New skill';
}

function download(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], {type: 'text/markdown;charset=utf-8'}));
  const link = Object.assign(document.createElement('a'), {href: url, download: `${name}-SKILL.md`});
  document.body.append(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function SkillPane({scope, name, onClose}: {scope: SkillScope; name: string; onClose: () => void}) {
  const {editing, saved, note, edit} = useSkillBridge();
  const drafting = scope === 'personal' && editing === name;
  const [reading, setReading] = useState<{text: string | null; error: string}>({text: null, error: ''});
  useEffect(() => () => {
    if (scope === 'personal' && bridge.note?.name === name) skillBridge.note(null);
  }, [scope, name]);
  useEffect(() => {
    // A new skill pane holds only its draft: when the draft closes, the pane closes too.
    if (scope === 'personal' && !name && editing !== '') onClose();
  }, [scope, name, editing]);
  useEffect(() => {
    if (drafting || !name) return;
    let current = true;
    setReading({text: null, error: ''});
    (scope === 'personal' ? readPersonalSkill(name).then(value => value.text) : readCatalogSkillText(scope, name))
      .then(text => { if (current) setReading({text, error: ''}); })
      .catch(error => { if (current) setReading({text: null, error: scope === 'personal' ? skillErrorText(error) : "This skill's text is unavailable. Try again."}); });
    return () => { current = false; };
  }, [scope, name, drafting, saved]);
  if (drafting) return <div className="pane-body pane-skill-edit" ref={holdSlot}/>;
  const {text, error} = reading;
  const shownNote = scope === 'personal' && note?.name === name ? note : null;
  return <div className="pane-body pane-skill-read">
    <div className="pane-skill-tools">
      <span className="muted small">{SCOPE_LABELS[scope]}{text !== null ? ` · ${new TextEncoder().encode(text).length.toLocaleString('en-US')} bytes` : ''}</span>
      {scope === 'personal' && edit && <button type="button" className="secondary small-button" disabled={editing !== null}
        title={editing !== null ? 'Save or cancel the skill you are editing first.' : undefined}
        aria-label={`Edit ${name}`} onClick={() => { skillBridge.note(null); edit(name); }}>Edit</button>}
      {text !== null && <button type="button" className="secondary small-button" aria-label={`Download ${name}`}
        onClick={() => download(name, text)}>Download</button>}
    </div>
    {shownNote && <p className={'skill-note' + (shownNote.error ? ' error' : '')} role={shownNote.error ? 'alert' : 'status'}>{shownNote.text}</p>}
    <p className="muted small">Skill text does not change your company's rules.</p>
    {error ? <p role="status">{error}</p>
      : text === null ? <p className="muted" role="status">Loading…</p>
      : <CodeView text={text} language={languageOf('SKILL.md')} title={name} copyText={text}/>}
  </div>;
}
