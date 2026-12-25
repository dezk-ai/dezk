/* ADR 0202: "Your skills" in the bot's Skills panel. A personal skill is a folder on the
 * member's computer; the page lists, reads, saves, and deletes it through the Files edge
 * skills routes, and selects it for the member's own bots through the chat actions.
 * The page grants nothing: the edge, the guest, and the content service check every call.
 * It never starts the computer by itself and never repeats a write automatically. */
import {useEffect, useId, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import {ConfirmButton} from './confirm';
import {openBeside} from './pane-state';
import {skillBeside, skillBridge, useSkillBridge} from './skill-pane';
import {readComputer, type ComputerStatus} from './computer-state';
import {deletePersonalSkill, listPersonalSkills, readPersonalSkill, savePersonalSkill, SKILL_NAME, SKILL_REFUSALS,
  SKILL_UNCONFIRMED, SkillsError, subscribePersonalSkillDraft, template, type PersonalActions, type PersonalSelection,
  type PersonalSkill, type PersonalSkillDraft, type PersonalSkillListing} from './personal-skills-api';
export {assistantSkillAnswer, editPersonalSkillDraft, knownPersonalSkills, listedSkillDigest, personalSkillDigest,
  readPersonalSkill, savePersonalSkill, SKILL_MESSAGES, SKILL_NAME, skillErrorText, skillFailure, skillTextTooLarge,
  subscribePersonalSkills, template, type AssistantSkillAnswer, type PersonalActions, type PersonalSelection,
  type PersonalSkill, type SkillFailure} from './personal-skills-api';

type Status = ComputerStatus;
type Listing = PersonalSkillListing;
type Draft = PersonalSkillDraft;
const frontDescription = (text: string) => (text.match(/^---\r?\n(?:[^\n]*\n)*?description:[ \t]*([^\r\n]*)/) || ['', ''])[1].trim();
const size = (bytes: number) => bytes < 1024 ? `${bytes} B` : `${Math.round(bytes / 102.4) / 10} KiB`;

export function PersonalSkills({bot, botOwned, actions, knownSelection}: {
    bot: string; botOwned: boolean; actions: PersonalActions;
    knownSelection?: {bot: string; items: PersonalSelection[] | null; failed: boolean}}) {
  const [status, setStatus] = useState<Status | null>(null);
  const statusRef = useRef<Status | null>(null);
  statusRef.current = status;
  const [listing, setListing] = useState<Listing | null>(null);
  const [selected, setSelected] = useState<PersonalSelection[] | null>(null);
  const [draft, setDraftState] = useState<Draft | null>(null);
  const {slot} = useSkillBridge();
  /* A draft opens in the skill pane beside the chat when the screen has room; the pane shows this
   * form through a portal. Without a pane, or after the member closes it, the form stays in this section. */
  const openDraft = (value: Draft | null) => {
    setDraftState(value);
    const key = value ? value.fixed ? value.name : '' : null;
    if (key !== null) skillBridge.note(null);
    skillBridge.editing(key);
    if (key !== null && !statusRef.current) void refresh();
    if (key !== null && skillBeside()) openBeside({kind: 'skill', scope: 'personal', name: key});
  };
  const [busy, setBusy] = useState('');
  const [note, setNote] = useState<{text: string; error: boolean} | null>(null);
  const [modalOpen, setModalOpen] = useState(() => typeof document !== 'undefined' && !document.getElementById('agent-settings')?.hidden);
  useEffect(() => {
    const modal = document.getElementById('agent-settings');
    if (!modal || typeof MutationObserver === 'undefined') return;
    const sync = () => setModalOpen(!modal.hidden);
    sync();
    const observer = new MutationObserver(sync);
    observer.observe(modal, {attributes: true, attributeFilter: ['hidden']});
    return () => observer.disconnect();
  }, []);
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
      const listed = await listPersonalSkills();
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
  useEffect(() => {
    if (!visible) return;
    if (!bot || !botOwned) { setSelected([]); return; }
    if (knownSelection && knownSelection.bot === bot) {
      if (knownSelection.items !== null) { setSelected(knownSelection.items); return; }
      if (!knownSelection.failed) { setSelected(null); return; }
    }
    setSelected(null);
    void refreshSelection();
  }, [bot, botOwned, visible, knownSelection?.items, knownSelection?.failed]);
  useEffect(() => {
    const unsubscribe = subscribePersonalSkillDraft(value => {openDraft(value); setNote(null);});
    skillBridge.editor(name => void editLatest.current(name));
    return () => {unsubscribe(); skillBridge.editor(null); skillBridge.editing(null);};
  }, []);
  async function run(key: string, action: () => Promise<string>) {
    if (busy) return;
    setBusy(key); setNote(null);
    try {setNote({text: await action(), error: false});}
    catch (error) {setNote({text: error instanceof SkillsError ? error.message : SKILL_UNCONFIRMED, error: true});}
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
      const beside = skillBeside();
      if (beside && current.source === 'panel') window.dispatchEvent(new CustomEvent('platform:bot-skills'));
      await refresh();
      let message = `Saved ${current.name}.`;
      if (current.use && !current.digest && botOwned && bot) {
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
        message = refused ? `Saved ${current.name}. It was not added to ${label}. ${refused}` : `Saved and added to ${label}.`;
      }
      if (beside && current.source === 'learn') skillBridge.note({name: current.name, text: message, error: false});
      return message;
    });
  }
  async function remove(skill: PersonalSkill) {
    await run('delete:' + skill.name, async () => {
      await deletePersonalSkill(skill.name, skill.digest);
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

  const inPane = !!draft && !!slot;
  const form = draft && <SkillForm draft={draft} busy={busy === 'save'} offerUse={botOwned && !!bot} onChange={setDraftState} onSave={save}
    onCancel={() => {openDraft(null); setNote(null);}}/>;
  const noteLine = note?.text && <p className={'skill-note' + (note.error ? ' error' : '')} role={note.error ? 'alert' : 'status'}>{note.text}</p>;
  if (status && status.state === 'awake' && !status.skills) {
    if (!inPane) return null;
    return createPortal(<><p className="muted small" role="status">Personal skills need a computer restart.</p>{noteLine}<div className="personal-skill-form-actions"><button type="button" className="secondary" onClick={() => {openDraft(null); setNote(null);}}>Close</button></div></>, slot);
  }
  const chosen = new Set((selected || []).map(item => item.name));
  const present = new Set((listing?.skills || []).map(item => item.name));
  const missing = (selected || []).filter(item => listing && !present.has(item.name));
  const unavailableNotice = status && status.state !== 'awake' && (
    status.state === 'asleep'
      ? <p className="muted small">Your own skills not used here show when your computer is on.</p>
      : <div className="personal-skills-off">
          <p className="muted small">Your skills are not available right now.</p>
          <button type="button" className="secondary" disabled={!!busy} onClick={() => void refresh()}>Refresh</button>
        </div>
  );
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
              {listing && listing.count >= listing.limit && <span className="muted small">{SKILL_REFUSALS.limit}</span>}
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
    {(!inPane || modalOpen) && noteLine}
    {inPane && createPortal(<>{unavailableNotice}{form}{noteLine}</>, slot)}
  </section>;
}

function SkillForm({draft, busy, offerUse, onChange, onSave, onCancel}: {draft: Draft; busy: boolean; offerUse: boolean;
    onChange: (draft: Draft) => void; onSave: (draft: Draft) => void; onCancel: () => void}) {
  const nameId = useId(), textId = useId(), hintId = useId();
  const nameInput = useRef<HTMLInputElement>(null);
  const textInput = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {(draft.fixed ? textInput.current : nameInput.current)?.focus();}, []);
  const rename = (name: string) => {
    // Keep the front matter name equal to the folder name while it still matches.
    const text = draft.text.replace(/^(---\r?\nname:)[^\n]*$/m, (whole, head) =>
      whole.trim() === `${head}${draft.name ? ' ' + draft.name : ''}`.trim() ? `${head} ${name}` : whole);
    onChange({...draft, name, text});
  };
  return <form className="personal-skill-form" aria-label={draft.digest ? `Edit ${draft.name}` : 'New skill'}
    onSubmit={event => {event.preventDefault(); onSave(draft);}}
    onKeyDown={event => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        if (!busy) onCancel();
      }
    }}>
    <label htmlFor={nameId}>Name</label>
    <input id={nameId} ref={nameInput} value={draft.name} readOnly={draft.fixed}
      autoComplete="off" spellCheck={false} maxLength={64} aria-describedby={hintId}
      onChange={event => rename(event.target.value)}/>
    <label htmlFor={textId}>SKILL.md</label>
    <textarea id={textId} ref={textInput} value={draft.text} rows={12} spellCheck={false}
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
