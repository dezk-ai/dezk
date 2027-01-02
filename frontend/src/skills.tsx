import {createRoot} from 'react-dom/client';
import {useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode} from 'react';
import {ConfirmButton} from './confirm';
import {openBeside} from './panes';
import {skillBeside, type SkillScope} from './skill-pane';
import {diffLines, hasDiff, type DiffLine} from './text-diff';
import {knownPersonalSkills, PersonalSkills, subscribePersonalSkills, type PersonalActions, type PersonalSelection} from './personal-skills';
import {useSlot} from './slots';
export type Skill = {name: string; description: string; identifier: string; source: string; trust_level: string; scan_verdict?: string};
export type SkillActions = {
  remind: (conversation: string, name: string) => Promise<void>;
  detach: (conversation: string, name: string, source?: string) => Promise<void>;
  selectForBot: (bot: string, conversation: string, name: string) => Promise<{refused?: string}>;
  removeFromBot: (bot: string, name: string, source: string) => Promise<void>;
  /* ADR 0269: the list of the agent's skills page, and the switch's on action. */
  catalog?: (query: string) => Promise<CatalogRow[]>;
  addToBot?: (bot: string, name: string) => Promise<{refused?: string}>;
  /* Whether a message can bring in a Company or Platform skill that is off for this agent. Off by default. */
  catalogSkillsOf?: (bot: string) => boolean;
  setCatalogSkills?: (bot: string, on: boolean) => Promise<void>;
  /* The list's own copy of what the Agent settings Skills tab did: a newer revision, and the member's own skills. */
  updateSkill?: (bot: string, name: string) => Promise<void>;
  /* Every Update at once; the names whose update was refused. */
  updateAllSkills?: (bot: string) => Promise<string[]>;
  skillText?: (scope: string, name: string, revision?: number) => Promise<string>;
  publicSkills?: (query: string) => Promise<PublicSearch>;
  installPublic?: (bot: string, identifier: string) => Promise<void>;
  personal?: PersonalActions;
};
export type PublicSkill = {name: string; description: string; identifier: string; source: string; source_label: string;
  install_test: {url: string; description: string} | null; installable: boolean; reason: string};
export type PublicSearch = {skills: PublicSkill[]; error: string | null};
export type CatalogRow = {name: string; description: string; scope?: string; hub?: boolean; id?: string};
type State = {conversation: string; bot: string; botOwned: boolean; attached: Skill[] | null;
  selected: Skill[] | null; company: Skill[] | null; personalBot: string; personal: PersonalSelection[] | null;
  personalFailed: boolean; error: string; updates: string[]; assistant: boolean};

function useBusy() {
  const [busy, setBusy] = useState(''), [note, setNote] = useState('');
  const locked = useRef(false);
  const gen = useRef(0);
  async function run(key: string, action: () => Promise<string | void>) {
    if (locked.current) return;
    const runGen = gen.current;
    locked.current = true; setBusy(key); setNote('');
    try {
      const result = (await action()) || '';
      if (runGen === gen.current) setNote(result);
    } catch {
      if (runGen === gen.current) setNote('That could not be confirmed. Refresh before trying again.');
    } finally {
      if (runGen === gen.current) { locked.current = false; setBusy(''); }
    }
  }
  function reset() {
    gen.current += 1;
    locked.current = false;
    setBusy('');
    setNote('');
  }
  return {busy, note, reset, run};
}

function Row({skill, attached, selected, company, conversation, bot, botOwned, actions, control}: {skill: Skill; attached: boolean; selected?: boolean; company?: boolean; conversation: string; bot?: string; botOwned?: boolean; actions: SkillActions;
    control: ReturnType<typeof useBusy>}) {
  const key = skill.identifier || skill.name;
  const working = control.busy === key;
  // One click pokes the bot about a skill it already has. New Hermes skills are
  // not attached from here (ADR 0132).
  return <li className={'chat-skill' + (attached ? ' attached' : company ? ' company' : '')}>
    <button type="button" className="skill-main" disabled={!conversation || !!control.busy} aria-busy={working} title={skill.identifier}
      onClick={() => void control.run(key, async () => {
        await actions.remind(conversation, skill.name); return `Reminded the agent about ${skill.name}.`;
      })}>
      <span className="skill-name">{skill.name}<span className="skill-tag">{attached ? (skill.source === 'personal' ? 'your skill · attached · click to remind' : 'attached · click to remind') : selected ? 'selected for this agent' : company ? 'from your company · click to remind' : skill.trust_level}</span></span>
      <span className="skill-description">{skill.description || 'No description.'}</span>
      <span className="skill-source muted">{SOURCE_LABELS[skill.source] || skill.source}{skill.scan_verdict ? ' · scan ' + skill.scan_verdict : ''}</span>
    </button>
    {(attached || selected) && <div className="skill-actions">{attached && <button type="button" className="secondary" disabled={!!control.busy}
      onClick={() => void control.run(key + ':detach', async () => { await actions.detach(conversation, skill.name, skill.source); return `Detached ${skill.name}.`; })}>Detach</button>}
    {attached && botOwned && bot && skill.source !== 'personal' && <button type="button" className="secondary" disabled={!!control.busy}
      onClick={() => void control.run(key + ':select', async () => {
        const result = await actions.selectForBot(bot, conversation, skill.name);
        return result.refused || `Selected ${skill.name} for this agent.`;
      })}>Use with this agent</button>}
    {selected && botOwned && bot && <ConfirmButton label="Remove from agent" disabled={!!control.busy} danger
      confirm="Remove from agent" cancel="Keep skill"
      question={`Remove ${skill.name} from this agent? Its next turns no longer load it.`}
      onConfirm={() => void control.run(key + ':remove', async () => {
        await actions.removeFromBot(bot, skill.name, skill.source); return `Removed ${skill.name} from this agent.`;
      })}/>}</div>}
  </li>;
}

function Skills({state, actions}: {state: State; actions: SkillActions}) {
  const control = useBusy();
  useEffect(() => { control.reset(); }, [state.conversation, state.bot]);
  const owned = state.botOwned && !!state.bot && !!actions.catalog && !state.assistant;
  if (!state.bot) return <div className="skills"><p className="muted small">Select an agent to see its skills.</p></div>;
  if (state.assistant) return <div className="skills"><p className="muted small">Choose this assistant's skills in its own Skills view, at the top of Agents.</p></div>;
  return <div className="skills">
    {state.error && <p role="status">{state.error}</p>}
    {owned && <AgentSkills conversation={state.conversation} bot={state.bot} selected={state.selected}
      personal={state.personalBot === state.bot ? state.personal : undefined}
      personalFailed={state.personalBot === state.bot && state.personalFailed}
      updates={state.updates} actions={actions} control={control}/>}
    {/* ADR 0269: an owned agent offers no new attachment, and a stored one stays until its conversation ends. */}
    {!owned && <p className="muted">Only this agent's owner can change its skills. The agent can still look up Company and Platform skills.</p>}
    {(state.attached?.length ?? 0) > 0 && <>
      <p className="eyebrow">ATTACHED TO THIS CONVERSATION</p>
      <ul id="chat-skill-attached" className="skill-list">
        {(state.attached || []).map(skill => <Row key={skill.name} skill={skill} attached conversation={state.conversation}
              bot={state.bot} botOwned={state.botOwned} actions={actions} control={control}/>)}
      </ul></>}
    {actions.personal && <PersonalSkills bot={state.bot} botOwned={state.botOwned} actions={actions.personal}
      knownSelection={state.personalBot === state.bot ? {bot: state.bot, items: state.personal, failed: state.personalFailed} : undefined}/>}
    {control.note && <p role="status" className="skill-note">{control.note}</p>}
  </div>;
}

const SOURCE_LABELS: Record<string, string> = {platform: 'Platform', company: 'Company', personal: 'Yours'};
type View = 'on' | 'all' | 'platform' | 'public';

/* ADR 0269: a public skill keeps its own action, because the company controls its install. It has no switch:
 * an install reaches the computer and does not select the skill for an agent. */
function PublicSkillSource({skill}: {skill: PublicSkill}) {
  return <>
    <span className="agent-skill-meta"><span className="agent-skill-source">{skill.source_label || 'Public'}</span></span>
    {skill.install_test && <span className="muted small">
      <a href={skill.install_test.url} target="_blank" rel="noopener noreferrer">Revision tested by Dezk</a>{' '}
      {skill.install_test.description}
    </span>}
  </>;
}

function PublicSkills({bot, query, actions}: {bot: string; query: string; actions: SkillActions}) {
  const [found, setFound] = useState<PublicSearch | null>(null), [failed, setFailed] = useState(false);
  const [asked, setAsked] = useState<Record<string, 'sending' | 'sent' | 'unconfirmed'>>({});
  const wanted = query.trim();
  useEffect(() => {
    setFound(null); setFailed(false);
    if (!wanted) return;
    let current = true;
    // A public search leaves this install, so it waits for the member to stop typing.
    const wait = setTimeout(() => {
      actions.publicSkills?.(wanted).then(value => { if (current) setFound(value); }).catch(() => { if (current) setFailed(true); });
    }, 500);
    return () => { current = false; clearTimeout(wait); };
  }, [actions, wanted]);
  const ask = (identifier: string) => {
    setAsked(now => ({...now, [identifier]: 'sending'}));
    actions.installPublic?.(bot, identifier).then(() => setAsked(now => ({...now, [identifier]: 'sent'})))
      .catch(() => setAsked(now => ({...now, [identifier]: 'unconfirmed'})));
  };
  const installable = found?.skills.filter(skill => skill.installable) ?? [];
  const unavailable = found?.skills.filter(skill => !skill.installable) ?? [];
  return <>
    <p className="muted small">A search here goes to the public Hermes hub. Source labels show where a skill comes from. Installing a skill puts it on your computer without selecting it for an agent or giving it tools or permissions.</p>
    {!wanted ? <p className="muted small">Enter a search to find public skills.</p>
      : failed ? <p role="status">The public skill hub could not answer. Try again later.</p>
      : found === null ? <p className="muted small">Searching…</p>
      : found.error ? <p role="status">{found.error}</p>
      : <>
        {installable.length === 0 && <p role="status" className="muted">
          {unavailable.length ? 'No matching skills can be installed.' : 'No matching skills.'}
        </p>}
        {installable.length > 0 && <ul className="agent-skill-list">
          {installable.map(skill => { const state = asked[skill.identifier];
            return <li key={skill.identifier} className="agent-skill agent-skill-public">
              <span className="agent-skill-text"><span className="agent-skill-name">{skill.name}</span>
                <span className="skill-description">{skill.description || 'No description.'}</span>
                {state === 'sent' && <span role="status" className="muted small">Installation requested. Check chat for the result.</span>}
                {state === 'unconfirmed' && <span role="status" className="muted small">The request was not confirmed. Check chat before you ask again.</span>}
                <PublicSkillSource skill={skill}/></span>
              <button type="button" className="secondary" aria-label={`Ask agent to install ${skill.name}`} disabled={!!state}
                onClick={() => ask(skill.identifier)}>{state === 'sent' ? 'Request sent' : state === 'unconfirmed' ? 'Check chat' : 'Ask to install'}</button>
            </li>; })}
        </ul>}
        {unavailable.length > 0 && <details>
          <summary>Unavailable results ({unavailable.length})</summary>
          <ul className="agent-skill-list">
            {unavailable.map(skill => <li key={skill.identifier} className="agent-skill">
              <span className="agent-skill-text"><span className="agent-skill-name">{skill.name}</span>
                <span className="muted small">{skill.reason || 'This skill cannot be installed.'}</span>
                <PublicSkillSource skill={skill}/>
              </span>
            </li>)}
          </ul>
        </details>}
      </>}
  </>;
}

/* ADR 0269: one list with one switch for each skill of an agent that the member owns. On means that the
 * skill is in this agent's list. Off leaves a Company or Platform skill for the agent to look up. The list
 * reads selections and the catalog only, so it does not depend on how a turn reads a skill. */
function AgentSkills({conversation, bot, selected, personal: suppliedPersonal, personalFailed: suppliedPersonalFailed, updates, actions, control}: {
    conversation: string; bot: string; selected: Skill[] | null; personal?: PersonalSelection[] | null; personalFailed: boolean;
    updates: string[]; actions: SkillActions; control: ReturnType<typeof useBusy>}) {
  const [fallbackPersonal, setFallbackPersonal] = useState<PersonalSelection[] | null>(null);
  const [fallbackPersonalFailed, setFallbackPersonalFailed] = useState(false);
  // The Your skills section's last list: empty with the computer off, and this list reads no computer itself.
  const mine = useSyncExternalStore(subscribePersonalSkills, knownPersonalSkills) || [];
  const personal = suppliedPersonal ?? fallbackPersonal ?? [];
  const personalFailed = suppliedPersonalFailed || (suppliedPersonal === undefined && fallbackPersonalFailed);
  const botRef = useRef(bot);
  botRef.current = bot;
  const readPersonal = () => {
    const target = bot;
    actions.personal?.list(target).then(items => {
      if (botRef.current !== target) return;
      setFallbackPersonal(Array.isArray(items) ? items : []);
      setFallbackPersonalFailed(false);
    }).catch(() => {
      if (botRef.current !== target) return;
      setFallbackPersonal([]);
      setFallbackPersonalFailed(true);
    });
  };
  useEffect(() => {
    setFallbackPersonal(null);
    setFallbackPersonalFailed(false);
  }, [bot]);
  useEffect(() => {
    if (!actions.personal || suppliedPersonal !== undefined || suppliedPersonalFailed) return;
    readPersonal();
  }, [actions, bot, suppliedPersonal, suppliedPersonalFailed]);
  const [query, setQuery] = useState(''), [view, setView] = useState<View>('on');
  const onOnly = view === 'on';
  const [catalog, setCatalog] = useState<CatalogRow[] | null>(null), [failed, setFailed] = useState(false);
  const needCatalog = view === 'all' || view === 'platform' || !!query.trim();
  useEffect(() => {
    if (!needCatalog) return;
    let current = true;
    const wait = setTimeout(() => {
      (actions.catalog ? actions.catalog(query) : Promise.resolve([])).then(rows => {
        if (current) { setCatalog(rows); setFailed(false); }
      }).catch(() => { if (current) setFailed(true); });
    }, query ? 200 : 0);
    return () => { current = false; clearTimeout(wait); };
  }, [actions, query, needCatalog]);
  const lowered = query.trim().toLowerCase();
  const {outdated, every, rows} = useMemo(() => {
    const outdated = updates.filter(name => (selected || []).some(skill => skill.name === name));
    const listed = (selected || []).filter(skill => !lowered || skill.name.toLowerCase().includes(lowered)
      || skill.description.toLowerCase().includes(lowered));
    const matches = (name: string, description = '') => !lowered || name.toLowerCase().includes(lowered) || description.toLowerCase().includes(lowered);
    const yours = personal.filter(item => matches(item.name, item.description));
    const on = new Set([...(selected || []).map(skill => skill.name), ...personal.map(item => item.name)]);
    const every: {name: string; description: string; source: string; on: boolean; hub?: boolean; catalog?: CatalogRow; pinnedRevision?: number}[] = [
      ...yours.map(item => ({name: item.name, description: item.description, source: 'personal', on: true})),
      ...listed.map(skill => {
        const rev = /@(\d+)$/.exec(skill.identifier)?.[1];
        return {name: skill.name, description: skill.description, source: skill.source, on: true,
          pinnedRevision: rev ? Number(rev) : undefined};
      }),
      ...(onOnly ? [] : [...mine.filter(item => !on.has(item.name) && matches(item.name, item.description)).map(item => (
          {name: item.name, description: item.description, source: 'personal', on: false})),
        ...(catalog || []).filter(row => !on.has(row.name)).map(row => (
          {name: row.name, description: row.description, source: row.scope || 'platform', on: false, hub: row.hub, catalog: row}))])];
    // The Platform filter keeps the rows that the list labels Platform, on or off.
    const rows = view === 'platform' ? every.filter(row => row.source === 'platform') : every;
    return {outdated, every, rows};
  }, [updates, selected, lowered, personal, onOnly, mine, catalog, view]);
  // docs/editions.md: a `skill.control` entry may show its own words in place of the switch of a catalog row that it
  // marks, from the fields of the row that the server sent; the open list shows the switch on each row.
  const rowControls = useSlot('skill.control');
  const markedControl = (row: typeof every[number]): ReactNode =>
    row.catalog ? rowControls.map(entry => entry.render?.(row.catalog)).find(node => node != null && node !== false) : undefined;
  const [reading, setReading] = useState<{key: string; text: string | null; failed?: boolean} | null>(null);
  const [diffing, setDiffing] = useState<{key: string; name: string; revision: number; lines: DiffLine[] | null; failed?: boolean} | null>(null);
  useEffect(() => {
    setQuery('');
    setView('on');
    setCatalog(null);
    setFailed(false);
    setReading(null);
    setDiffing(null);
  }, [conversation, bot]);
  const reviewDiff = (key: string, source: string, name: string, revision: number) => {
    if (diffing?.key === key) { setDiffing(null); return; }
    setDiffing({key, name, revision, lines: null});
    Promise.all([
      actions.skillText!(source, name, revision),
      actions.skillText!(source, name),
    ]).then(([before, after]) => {
      setDiffing(now => now?.key === key ? {key, name, revision, lines: diffLines(before, after)} : now);
    }).catch(() => {
      setDiffing(now => now?.key === key ? {key, name, revision, lines: null, failed: true} : now);
    });
  };
  const read = (key: string, source: string, name: string) => {
    // With room for a pane, the skill opens beside the chat; a phone keeps the text in its row.
    if (skillBeside()) { setReading(null); openBeside({kind: 'skill', scope: source as SkillScope, name}); return; }
    if (reading?.key === key) { setReading(null); return; }
    setReading({key, text: null});
    actions.skillText?.(source, name).then(text => setReading(now => now?.key === key ? {key, text} : now))
      .catch(() => setReading(now => now?.key === key ? {key, text: null, failed: true} : now));
  };
  const toggle = (row: typeof rows[number]) => void control.run('switch:' + row.name, async () => {
    if (row.on) {
      await actions.removeFromBot(bot, row.name, row.source);
      if (row.source === 'personal' && suppliedPersonal === undefined && !suppliedPersonalFailed) readPersonal();
      return `${row.name} is off for this agent.`;
    }
    if (row.source === 'personal') {
      const result = await actions.personal?.select(bot, row.name, row.description);
      if (suppliedPersonal === undefined && !suppliedPersonalFailed) readPersonal();
      return result?.refused || `${row.name} is on for this agent.`;
    }
    const result = await actions.addToBot?.(bot, row.name);
    return result?.refused || `${row.name} is on for this agent.`;
  });
  const catalogOn = actions.catalogSkillsOf?.(bot) === true;
  const setCatalogSkills = (wanted: boolean) => void control.run('catalog-skills', async () => {
    await actions.setCatalogSkills?.(bot, wanted);
    return wanted ? 'A message that matches a skill that is off can now bring it in.' : 'Only skills that are on come in by themselves.';
  });
  return <section className="agent-skills" aria-label="Skills for this agent">
    <div className="agent-skills-tools">
      <input type="search" aria-label="Search skills" placeholder={view === 'public' ? 'Search public skills' : 'Search skills'} value={query} maxLength={100}
        onChange={event => setQuery(event.currentTarget.value)}
        onKeyDown={event => {
          if (event.key === 'Escape' && query) {
            event.preventDefault();
            event.stopPropagation();
            setQuery('');
          }
        }}/>
      <div className="agent-skills-filter" role="group" aria-label="Show">
        {([['on', 'On', 'On for this agent'], ['all', 'All', 'All'], ['platform', 'Platform', 'Platform'],
          ...actions.publicSkills ? [['public', 'Public', 'Public']] : []] as [View, string, string][]).map(([value, label, name]) =>
          <button key={value} type="button" className={view === value ? '' : 'secondary'} aria-label={name} aria-pressed={view === value} onClick={() => setView(value)}>{label}</button>)}
      </div>
    </div>
    {view === 'public' ? <PublicSkills bot={bot} query={query} actions={actions}/> : <>
    {/* A Company skill stays at its selected revision until the member updates it, so say so. */}
    {!!outdated.length && <p className="agent-skill-updates" role="status">
      <span className="agent-skill-updates-text">This agent uses an older revision of {outdated.length === 1 ? '1 skill' : `${outdated.length} skills`}: {outdated.join(', ')}.</span>
      {actions.updateAllSkills && <button type="button" className="secondary small" disabled={!!control.busy}
        aria-busy={control.busy === 'update-all'} onClick={() => void control.run('update-all', async () => {
          const refused = await actions.updateAllSkills!(bot);
          return refused.length ? `Not updated: ${refused.join(', ')}. Try again.` : `Updated ${outdated.length} skills.`;
        })}>Update all</button>}</p>}
    <p className="muted small">An agent can still look up a Company or Platform skill that is off.</p>
    {actions.setCatalogSkills && <label className="check agent-skills-catalog"><input type="checkbox" checked={catalogOn}
      disabled={!!control.busy} onChange={event => setCatalogSkills(event.currentTarget.checked)}/> Bring in a skill that is off when
      a message matches its keywords</label>}
    {failed && <p role="status">Skills Hub is unavailable, so only this agent's skills are listed.</p>}
    {personalFailed && <p role="status">Your own skills could not be loaded.</p>}
    <ul className="agent-skill-list">
      {selected === null ? <li className="skel-region"><span className="visually-hidden" role="status">Loading…</span>
          {[0, 1, 2].map(i => <div key={i} className="skel-row" aria-hidden="true">
            <span className="skel-bar" style={{width: `${50 + i * 12}%`}}/>
            <span className="skel-bar sm" style={{width: '75%'}}/>
          </div>)}</li>
        : rows.length === 0 ? <li className="muted">{onOnly ? (lowered ? 'None of the skills that are on match. Choose All to search every skill.'
          : 'No skills are on for this agent. Choose All to add one.') : lowered ? 'No matching skills.'
          : view === 'platform' ? 'No Platform skills to show.' : 'No skills to show.'}</li>
        : rows.map(row => { const key = row.source + ':' + row.name;
          // Only a skill in this install has text to read. On a phone, a personal skill opens in Your skills below;
          // with room for a pane, it opens beside the chat as the others do.
          const readable = (row.source === 'platform' || row.source === 'company') && !row.hub && !!actions.skillText
            || row.source === 'personal' && skillBeside();
          return <li key={key} className="agent-skill" data-on={row.on}>
          <span className="agent-skill-text">{readable ? <button type="button" className="agent-skill-name agent-skill-read"
              aria-expanded={skillBeside() ? undefined : reading?.key === key} onClick={() => read(key, row.source, row.name)}>{row.name}</button>
            : <span className="agent-skill-name">{row.name}</span>}
            <span className="skill-description">{row.description || 'No description.'}</span>
            <span className="agent-skill-meta"><span className="agent-skill-source">{SOURCE_LABELS[row.source] || 'Skill'}</span>
              {row.on && updates.includes(row.name) && actions.updateSkill && <>
                {actions.skillText && row.pinnedRevision !== undefined && (row.source === 'platform' || row.source === 'company') &&
                  <button type="button" className="quiet small agent-skill-diff"
                    aria-label={`Review changes for ${row.name}`} aria-expanded={diffing?.key === key}
                    disabled={!!control.busy} onClick={() => reviewDiff(key, row.source, row.name, row.pinnedRevision!)}>Review changes</button>}
                <button type="button" className="secondary small agent-skill-update"
                  aria-label={`Update ${row.name}`} disabled={!!control.busy} onClick={() => void control.run('update:' + row.name, async () => {
                    await actions.updateSkill?.(bot, row.name); setDiffing(now => now?.key === key ? null : now); return `Updated ${row.name}.`;
                  })}>Update</button>
              </>}</span></span>
          {markedControl(row) ??
            /* Owner, 2026-11-15: a button that read "Off" looked like a state, not a control. A sliding switch with
             * its state under it reads as something to press, and the title says what pressing does. */
            <button type="button" role="switch" className="agent-skill-switch" aria-checked={row.on} aria-label={row.name}
            title={row.on ? 'Turn off for this agent' : 'Turn on for this agent'}
            disabled={!!control.busy} aria-busy={control.busy === 'switch:' + row.name} onClick={() => toggle(row)}>
            <span className="agent-skill-switch-track" aria-hidden="true"><span className="agent-skill-switch-knob"/></span>
            <span className="agent-skill-switch-state">{row.on ? 'On' : 'Off'}</span></button>}
          {diffing?.key === key && <div className="diff-preview skill-diff-preview" role="region" aria-label={`Changes for ${row.name}`}>
            <div className="diff-head"><span>Revision {diffing.revision} → latest</span>
              <button type="button" className="quiet small" onClick={() => setDiffing(null)}>Close</button></div>
            {diffing.failed ? <p className="small" role="alert">Could not load skill diff. Try again.</p>
              : diffing.lines === null ? <p className="muted small" role="status">Loading diff…</p>
              : !hasDiff(diffing.lines) ? <p className="muted small">No text differences in SKILL.md.</p>
              : <div className="diff-lines" tabIndex={0}>{diffing.lines.map((line, index) =>
                <div key={index} className={`diff-line ${line.kind}`}>{line.kind === 'add' ? '+ ' : line.kind === 'remove' ? '− ' : line.kind === 'same' ? '  ' : ''}{line.text}</div>)}</div>}
            {diffing.lines !== null && !diffing.failed && <div className="diff-actions">
              <button type="button" className="small" disabled={!!control.busy} onClick={() => void control.run('update:' + row.name, async () => {
                await actions.updateSkill?.(bot, row.name); setDiffing(null); return `Updated ${row.name}.`;
              })}>Apply update</button>
              <button type="button" className="secondary small" onClick={() => setDiffing(null)}>Close</button>
            </div>}
          </div>}
          {reading?.key === key && <div className="agent-skill-body">{reading.failed ? <p role="status">This skill's text is unavailable. Try again.</p>
            : reading.text === null ? <div className="skel-region"><span className="visually-hidden" role="status">Loading…</span><span className="skel-bar" style={{width: '70%'}} aria-hidden="true"/><span className="skel-bar sm" style={{width: '50%'}} aria-hidden="true"/></div>
            : <><p className="muted small">Skill text does not change your company's rules.</p><pre tabIndex={0}>{reading.text}</pre></>}</div>}
        </li>; })}
    </ul>
    </>}
  </section>;
}

export function mountSkills(container: HTMLElement, actions: SkillActions) {
  const root = createRoot(container);
  let state: State = {conversation: '', bot: '', botOwned: false, attached: null, selected: null, company: null, personalBot: '', personal: null, personalFailed: false, error: '', updates: [], assistant: false};
  const render = () => root.render(<Skills state={state} actions={actions}/>);
  render();
  return {
    update(conversation: string, attached: Skill[] | null, error = '') { state = {...state, conversation, attached, error}; render(); },
    bot(bot: string, owned: boolean, selected: Skill[] | null) { state = {...state, bot, botOwned: owned, selected}; render(); },
    personal(bot: string, personal: PersonalSelection[] | null, personalFailed = false) {
      state = {...state, personalBot: bot, personal, personalFailed}; render();
    },
    company(skills: Skill[] | null) { state = {...state, company: skills}; render(); },
    changed() { render(); },
    assistant(assistant: boolean) { state = {...state, assistant}; render(); },
    updates(names: string[]) { state = {...state, updates: names}; render(); },
  };
}

/* Opens "Your skills" in the Agent settings Skills tab: the section scrolls into view and takes focus once shown. */
export function revealPersonalSkills(tries = 40) {
  const section = document.querySelector<HTMLElement>('#chat-bot-skills:not([hidden]) .personal-skills');
  if (!section || !section.offsetParent) {
    if (tries > 0) requestAnimationFrame(() => revealPersonalSkills(tries - 1));
    return;
  }
  requestAnimationFrame(() => { section.scrollIntoView({block: 'start'}); section.focus({preventScroll: true}); });
}
