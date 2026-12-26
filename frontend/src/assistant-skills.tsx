/* ADR 0209 phase 1: the skill reads of the built-in assistants on their page. The page
 * answers a personal skill read from the member's own computer (personal-skills.tsx), and says
 * plainly when the computer is off, with the Files start control. The page grants nothing:
 * the edge, the guest, and the server check every call, and skill text is untrusted content. */
import {useEffect, useState} from 'react';
import {createPortal} from 'react-dom';
import {usePanelHost} from './assistant-about';
import {pageCsrf, post} from './client';
import {assistantSkillAnswer} from './personal-skills';
import {startComputer} from './computer-state';

export type SkillPending = {call: string; kind: 'skills_list' | 'skill_read'; target?: string | null};
export const isSkillRead = (item: {kind: string}): item is SkillPending & {kind: SkillPending['kind']} =>
  item.kind === 'skills_list' || item.kind === 'skill_read';

/** The page's answer to one skill read; `off` is told when the computer is off. */
export async function answerSkillRead(item: SkillPending, off: () => void) {
  const answered = await assistantSkillAnswer(item.kind, item.target);
  if ('computer' in answered && answered.computer === 'off') off();
  return {call: item.call, ...answered};
}

/** The plain notice when an assistant could not read personal skills because the computer is off. */
export function SkillsComputerOff({onDismiss}: {onDismiss: () => void}) {
  const [phase, setPhase] = useState<'off' | 'starting' | 'started' | 'refused'>('off');
  const start = async () => {
    setPhase('starting');
    try { await startComputer(); setPhase('started'); } catch { setPhase('refused'); }
  };
  return <p className="assistant-notice assistant-skills-off" role="status">
    {phase === 'started' ? 'Your computer is starting. Ask the assistant again in a moment.'
      : phase === 'refused' ? 'Your computer did not start. Try again from the computer status at the top.'
        : 'Your computer is off, so the assistant cannot read your personal skills.'}{' '}
    {(phase === 'off' || phase === 'starting') && <button type="button" className="secondary small" disabled={phase === 'starting'}
      onClick={() => void start()}>{phase === 'starting' ? 'Starting…' : 'Start computer'}</button>}{' '}
    <button type="button" className="quiet small" onClick={onDismiss}>Dismiss</button>
  </p>;
}

type HeldSkill = {name: string; description: string; revision: number; default: boolean; update: boolean};
type SkillListing = {skills: HeldSkill[]; available: {name: string; description: string}[]; refused?: string};

/** ADR 0241 amendment: an assistant's default skills, which its member can add to or remove.
 * The server checks each change, and a skill grants nothing. */
export function AssistantSkillsPanel({api, open, target}: {api: string; open: boolean; target?: HTMLElement | null}) {
  const panelHost = usePanelHost(open && target === undefined, 'skills');
  const host = target === undefined ? panelHost : open ? target : null;
  const [listing, setListing] = useState<SkillListing | null>(null);
  const [choice, setChoice] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!open) return;
    fetch(api, {credentials: 'same-origin'}).then(async response => {
      if (!response.ok) throw new Error();
      const loaded = await response.json() as SkillListing;
      if (!Array.isArray(loaded?.skills) || !Array.isArray(loaded?.available)) throw new Error();
      return loaded;
    }).then(setListing).catch(() => setError('Skills could not be loaded. Try refreshing.'));
  }, [api, open]);
  const act = async (action: 'add' | 'update' | 'remove', name: string) => {
    setBusy(true); setError('');
    try {
      const next = await post<SkillListing>(api, pageCsrf(), {body: {action, name}});
      setListing(next); setError(next.refused || ''); setChoice('');
    } catch (_) {
      setError('That change was not saved. Try again.');
    } finally { setBusy(false); }
  };
  if (!host) return null;
  return createPortal(<div className="assistant-skills">
    <div className="section-row"><h3>Skills</h3></div>
    {error && <p className="error" role="alert">{error}</p>}
    {listing && !listing.skills.length && <p className="muted small">This assistant has no skills.</p>}
    <ul className="bot-skill-list">{listing?.skills.map(skill => <li key={skill.name}>
      <span className="bot-skill-label" title={skill.description}>{skill.name}{skill.default ? ' (default)' : ''}</span>
      {skill.update && <button type="button" className="bot-skill-update" aria-label={`Update ${skill.name}`} disabled={busy}
        onClick={() => { void act('update', skill.name); }}>Update available</button>}
      <button type="button" className="quiet" aria-label={`Remove ${skill.name}`} disabled={busy}
        onClick={() => { void act('remove', skill.name); }}>Remove</button>
    </li>)}</ul>
    {!!listing?.available.length && <form className="assistant-skill-add" onSubmit={event => {
      event.preventDefault();
      if (choice) void act('add', choice);
    }}>
      <label>Add a skill <select value={choice} onChange={event => setChoice(event.target.value)}>
        <option value="">Choose a skill</option>
        {listing.available.map(skill => <option key={skill.name} value={skill.name}>{skill.name}</option>)}
      </select></label>
      <button type="submit" className="secondary" disabled={busy || !choice}>Add</button>
    </form>}
  </div>, host);
}
