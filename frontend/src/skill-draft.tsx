/* ADR 0202 /learn: a personal skill that the bot drafted, under its reply. The card shows
 * the full text as plain text. Nothing is active until the member chooses Save; Edit opens
 * the text in the Skills panel form, and Cancel removes the draft. A draft that names an
 * existing skill replaces it only after the member confirms. The bot cannot save it.
 * ADR 0202 note 2026-10-21: after a save, the owner's bot of this conversation also uses
 * the skill. A refused or failed selection keeps the save and says that the bot does not use it. */
import {useEffect, useState} from 'react';
import {editPersonalSkillDraft, listedSkillDigest, personalSkillDigest, savePersonalSkill, skillErrorText, skillFailure,
  SKILL_MESSAGES} from './personal-skills-api';
import {readComputer, type ComputerStatus as FilesStatus} from './computer-state';
import {skillBeside} from './skill-pane';

export type SkillDraft = {id: string; name: string; description: string; text: string; created: number};
export type SkillDraftActions = {
  skillDraft: (conversation: string, id: string) => Promise<SkillDraft>;
  closeSkillDraft: (conversation: string, id: string) => Promise<unknown>;
  openSkills?: () => void;
  /** Opens Manage computer in the panel, where Restart computer is. */
  openComputers?: () => void;
  /** Selects a saved skill for the bot of this conversation. Null when the member does not
   * own that bot; otherwise the bot's name and the store's refusal, if any. */
  addSkillToBot?: (conversation: string, name: string, description: string) => Promise<{bot: string; refused?: string} | null>;
};
/* The computer's state for Save: `restart` when its image has no workspace-skills-v1. */
type Place = 'checking' | 'ready' | 'off' | 'restart' | 'unavailable';
const placeOf = (status: FilesStatus): Place => status.state === 'asleep' ? 'off'
  : status.state !== 'awake' ? 'unavailable' : status.skills === true ? 'ready' : 'restart';
/* Cards that mount together share one status read. */
let shared: {at: number; value: Promise<FilesStatus>} | null = null;
function currentStatus(fresh = false) {
  if (fresh || !shared || Date.now() - shared.at > 5000) shared = {at: Date.now(), value: readComputer()};
  return shared.value;
}
const CLOSED = {
  saved: 'Saved to your skills. Choose which agents use it in Skills.',
  canceled: 'Canceled. Nothing was saved.',
  gone: 'This draft was saved, canceled, or expired.',
};
/* The closed card's text after a save, from the selection for the conversation's bot. */
async function addToBot(actions: SkillDraftActions, conversation: string, draft: SkillDraft) {
  if (!actions.addSkillToBot) return CLOSED.saved;
  let result: {bot: string; refused?: string} | null;
  try { result = await actions.addSkillToBot(conversation, draft.name, draft.description || ''); }
  catch { return 'Saved to your skills, but it was not added to this agent. Choose Use with this agent in Skills.'; }
  if (!result) return CLOSED.saved;
  if (!result.refused || /already selected/i.test(result.refused)) return `Saved and added to ${result.bot}.`;
  return `Saved to your skills. It was not added to ${result.bot}. ${result.refused}`;
}

export function SkillDraftCard({id, conversation, actions}: {id: string; conversation: string; actions: SkillDraftActions}) {
  const [draft, setDraft] = useState<SkillDraft | null>(null);
  const [closed, setClosed] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [replace, setReplace] = useState<string | null>(null);
  const [place, setPlace] = useState<Place>('checking');
  useEffect(() => {
    let live = true;
    void currentStatus().then(value => { if (live) setPlace(placeOf(value)); });
    return () => { live = false; };
  }, []);
  useEffect(() => {
    let live = true;
    actions.skillDraft(conversation, id).then(value => { if (live) setDraft(value); })
      .catch(() => { if (live) setClosed(CLOSED.gone); });
    return () => { live = false; };
  }, [id, conversation, actions]);
  async function close(outcome: string) {
    try { await actions.closeSkillDraft(conversation, id); } catch { /* the draft expires on its own */ }
    setClosed(outcome); setReplace(null);
  }
  async function save(confirmed: string | null) {
    if (!draft || busy) return;
    setBusy(true); setError('');
    try {
      const now = placeOf(await currentStatus(true));
      setPlace(now);
      // Nothing is sent when the computer cannot hold personal skills.
      if (now === 'restart') return;
      if (now === 'off') throw new Error('Your computer is off. Start it from Skills or Files, then choose Save.');
      if (now !== 'ready') throw new Error(SKILL_MESSAGES.unreachable);
      if (confirmed === null) {
        // The list finds an existing name first. A failed list does not block Save:
        // the save itself refuses an existing name.
        const existing = await listedSkillDigest(draft.name).catch(() => null);
        if (existing) { setReplace(existing); return; }
      }
      try {
        await savePersonalSkill(draft.name, draft.text, confirmed ?? '', 'learn');
      } catch (cause) {
        // A new save refuses an existing name; the member then confirms a replace
        // of the text whose digest the page reads now.
        if (confirmed !== null || skillFailure(cause).code !== 'exists') throw cause;
        setReplace(await personalSkillDigest(draft.name));
        return;
      }
      await close(await addToBot(actions, conversation, draft));
    } catch (cause) {
      const failure = skillFailure(cause);
      if (failure.reason === 'restart') setPlace('restart');
      setError(cause instanceof Error && !('status' in cause) ? cause.message : skillErrorText(cause));
    } finally { setBusy(false); }
  }
  if (closed) return <section className="app-approval-card compact skill-draft" aria-label="Skill draft">
    <p role="status">{draft ? <strong>{draft.name}</strong> : 'Skill draft'}: {closed}</p>
  </section>;
  if (!draft) return null;
  return <section className="app-approval-card skill-draft" aria-label={`Skill draft ${draft.name}`}>
    <p className="eyebrow">DRAFT SKILL · NOT SAVED</p>
    <p><strong>{draft.name}</strong>{draft.description ? <>: {draft.description}</> : null}</p>
    <p className="muted small">The agent wrote this text. Read it before you save it. A saved skill is a file on your computer that your agents read as untrusted content.</p>
    <pre className="proposal-text skill-draft-text" tabIndex={0} aria-label={`Full text of ${draft.name}`}>{draft.text}</pre>
    {replace !== null ? <div className="app-actions" role="group" aria-label="Confirm replace">
        <p>You already have a skill named {draft.name}. Replace it with this text?</p>
        <button type="button" disabled={busy} onClick={() => void save(replace)}>Replace skill</button>
        <button type="button" className="secondary" disabled={busy} onClick={() => setReplace(null)}>Keep my skill</button>
      </div>
      : place === 'restart' ? <div className="app-actions" role="group" aria-label="Restart needed">
        <p role="status">{SKILL_MESSAGES.restart}</p>
        {actions.openComputers && <button type="button" onClick={() => actions.openComputers?.()}>Manage computer</button>}
        <button type="button" className="secondary" disabled={busy} onClick={() => void currentStatus(true).then(value => setPlace(placeOf(value)))}>Check again</button>
        <button type="button" className="secondary" disabled={busy} onClick={() => void close(CLOSED.canceled)}>Cancel</button>
      </div>
      : <div className="app-actions">
        <button type="button" disabled={busy || place === 'checking'} onClick={() => void save(null)}>{busy ? 'Saving…' : 'Save'}</button>
        <button type="button" className="secondary" disabled={busy}
          onClick={() => { if (!skillBeside()) actions.openSkills?.(); editPersonalSkillDraft(draft.name, draft.text); }}>Edit</button>
        <button type="button" className="secondary" disabled={busy} onClick={() => void close(CLOSED.canceled)}>Cancel</button>
      </div>}
    {error && place !== 'restart' && <p className="security-message error" role="alert">{error}</p>}
  </section>;
}
