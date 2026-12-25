import {createRoot} from 'react-dom/client';
import {ConfirmButton} from './confirm';
import {Fragment, memo, useMemo, useState, type ReactNode} from 'react';
import {Csrf} from './form-fields';
import {RoleSetEditor,OwnershipEditor,InvitationRoles,roleHelpEntries,unassignedRoles} from './company_roles';
import {savedStamp} from './time';
import {Badge} from './model-pill';
// docs/editions.md (amendment of 2026-11-26): an extension adds Overview cards (`company.card`), parts of a person's details
// (`people.panel`), rows of the role help (`role.help`) and the text of the role help and of invitations (`text`).
import {Slot, slotText, useSlot} from './slots';
import {SetupList, type SetupStep} from './setup-todos';

/* docs/editions.md: an extension's `people.panel` entry reads its own fields of a person and of the actions, with its own
 * type; this type has the fields that the open page reads. */
export type Person = {id: string; name: string; email: string; role: string; roles: string[];
  status: string; status_value: string; teams: string[]; editable: boolean; protected_reason: string; computer_freed?: boolean; factor_resettable?: boolean;
  computer_size: string;
  role_editable?:boolean;capabilities?:string[];role_revision?:number;ownership_editable?:boolean;last_owner?:boolean};
// ADR 0139: the closed computer size catalog and the company default.
type SizeChoice = {value: string; label: string; memory_gib?: number; vcpus?: number; disk_gib?: number};
type Sizes = {choices: SizeChoice[]; default: string; applies: string};
// An invitation that can still be accepted.
type Pending = {id: string; email: string; roles: string[]; groups?: string[]; invited_by: string; created_at: string; expires_at: string};
type GroupChoice = {id: string; name: string};
export type PeopleSnapshot = {pending?: Pending[]; role_capabilities?:Record<string,string[]>;can_manage_roles?:boolean;can_manage_groups?:boolean;groups?:GroupChoice[];can_manage_sizes?:boolean;rows: Person[]; roles: [string, string][]; invitations: boolean;  invitation_sign_in?: string;
  actions: {roles?:string;ownership?:string;status: string; invite: string; revoke_invitation?: string; size: string; default_size: string; reset_computer?: string}; sizes: Sizes};
/** The props of a `people.panel` entry: the place in a person's details (after the groups, after the roles, or after
 * the actions), the person, the People snapshot and the CSRF token. */
export type PeoplePanel = {place: 'computer' | 'roles' | 'access'; person: Person; data: PeopleSnapshot; csrf: string};
/** The props of a `people.panel` entry at the invitation form: the intro sentence (`invite-intro`) and a part of the
 * form (`invite`). */
export type InvitePanel = {place: 'invite-intro' | 'invite'; data: PeopleSnapshot};
/** The props of a `company.card` entry: the Overview snapshot, the card frame of the Overview, and the click handler of a
 * link that opens the Security tab. */
export type CompanyCard = {data: CompanySnapshot; Card: typeof Card; openSecurity: typeof openSecurity};
/** The data of a `company.card` entry that adds a part to the open Network card, before its policy line. */
export type CompanyNetworkPart = {network: (data: CompanySnapshot) => ReactNode};
/* ADR 0178 amendment 2026-10-21: the Overview's cards. A card's field is null when the
 * viewer does not have its Admin tab; the server sends nothing for it then. */
export type OverviewModel = {name: string};
export type OverviewConnector = {name: string; audience: string; state: string};
export type CompanySnapshot = {company: string; viewer: string; email: string; role: string; teams: string[];
  model: OverviewModel | null; connectors: OverviewConnector[] | null; network: {saved_at: string} | null;
  people: PeopleSnapshot | null; computer_size: string; logo?: string; logo_manage?: string};

/** Open the Admin modal's Security tab when it is there; the link is the fallback.
 * The tab then opens the section holding the card the link names. */
function openSecurity(event: {preventDefault: () => void; currentTarget: HTMLAnchorElement}) {
  const tab = document.querySelector<HTMLElement>('[data-tab="settings-security-tab"]');
  if (!tab) return;
  event.preventDefault();
  tab.click();
  const card = new URL(event.currentTarget.href, location.href).hash.slice(1);
  if (card) window.dispatchEvent(new CustomEvent('security-open-card', {detail: card}));
}
/** A link that opens another tab of the same Admin modal; the route is the fallback. */
function TabLink({tab, children, label}: {tab: string; children: string; label: string}) {
  return <a className="overview-manage" href={`#drawer=settings&tab=${tab}`} aria-label={label} onClick={event => {
    const button = document.querySelector<HTMLElement>(`[data-tab="settings-${tab}-tab"]`);
    if (!button) return;
    event.preventDefault();
    button.click();
    button.focus();
  }}>{children}</a>;
}
/** Follow a setup step's link inside the Admin modal; the link is the fallback. */
function openStep(event: React.MouseEvent<HTMLAnchorElement>, step: SetupStep) {
  if (step.security) { openSecurity(event); return; }
  const tab = new URLSearchParams(step.href.slice(1)).get('tab');
  const button = document.querySelector<HTMLElement>(`[data-tab="settings-${tab}-tab"]`);
  if (!button) return;
  event.preventDefault();
  button.click();
  button.focus();
  if (step.key === 'managed_ai') {
    window.dispatchEvent(new CustomEvent('platform:managed-ai-setup', {detail: {tab}}));
  }
}
function Card({id, title, action, children}: {id: string; title: string; action?: ReactNode; children: ReactNode}) {
  return <section className="overview-card" id={`overview-card-${id}`} aria-labelledby={`overview-card-${id}-title`}>
    <h3 id={`overview-card-${id}-title`}>{title}</h3>
    <div className="overview-card-body">{children}</div>
    {action && <p className="overview-card-action">{action}</p>}
  </section>;
}
function Fact({label, children, id}: {label: string; children: ReactNode; id?: string}) {
  return <div><dt>{label}</dt><dd id={id}>{children}</dd></div>;
}
export function Overview({data}: {data: CompanySnapshot}) {
  const networkParts = useSlot('company.card').filter(entry => !!(entry.data as Partial<CompanyNetworkPart> | undefined)?.network);
  const logo = data.logo
    ? <img className="overview-logo" src={data.logo} alt={`${data.company} logo`}/>
    : data.logo_manage ? <span className="overview-logo overview-logo-empty" aria-hidden="true">+</span> : null;
  return <div className="company-overview">
    <header className="overview-head" id="overview-head">
      {logo && (data.logo_manage
        ? <a className="overview-logo-link" href={data.logo_manage} onClick={openSecurity}
          aria-label={data.logo ? 'Change logo' : 'Add logo'} title={data.logo ? 'Change logo' : 'Add logo'}>{logo}{!data.logo && <span>Add logo</span>}</a>
        : logo)}
      <div className="overview-name">
        <h2 id="overview-company">{data.company}</h2>
        <p className="muted" id="overview-person">{data.email || data.viewer} · {data.role}</p>
      </div>
    </header>
    <SetupList open={openStep}/>
    <div className="overview-cards">
      <Card id="you" title="You">
        <dl className="overview-facts">
          {data.email && data.viewer !== data.email && <Fact label="Name">{data.viewer}</Fact>}
          <Fact label="Groups" id="overview-groups">{data.teams.join(', ') || 'None'}</Fact>
          <Fact label="Computer" id="overview-computer-size">{data.computer_size}</Fact>
        </dl>
      </Card>
      {data.model && <Card id="model" title="Model" action={data.model.name
        ? <TabLink tab="models" label="Change model">Change model →</TabLink>
        : <TabLink tab="models" label="Add a model">Add a model →</TabLink>}>
        {data.model.name ? <>
          <p className="overview-model"><strong id="overview-model-name">{data.model.name}</strong> <Badge model={data.model} place="icon"/></p>
          <p className="muted small">Members can pick a model for each agent where their groups allow it.</p>
        </> : <p id="overview-no-model">Your company has no model yet.</p>}
      </Card>}
      {data.connectors && <Card id="connectors" title="Connectors" action={<TabLink tab="connectors" label="Manage connectors">Manage →</TabLink>}>
        {data.connectors.length ? <ul className="overview-list">{data.connectors.map(row => <li key={row.name}>
          <span className="overview-mono">{row.name}</span> · {row.audience}{row.state && <span className="muted"> · {row.state}</span>}</li>)}</ul>
          : <p className="muted">No connectors yet.</p>}
      </Card>}
      {data.network && <Card id="network" title="Network" action={<TabLink tab="network" label="Manage network">Manage →</TabLink>}>
        {networkParts.map(entry => <Fragment key={entry.id}>{(entry.data as CompanyNetworkPart).network(data)}</Fragment>)}
        <p id="overview-network">{data.network.saved_at ? `Policy saved ${savedStamp(data.network.saved_at)}` : 'No policy saved yet. Agents cannot reach the internet.'}</p>
      </Card>}
      <Slot name="company.card" props={{data, Card, openSecurity}}/>
    </div>
  </div>;
}
const sizeLabel = (sizes: Sizes, value: string) => sizes.choices.find(choice => choice.value === value)?.label || value;
const sizeName = (value: string) => value ? value[0].toUpperCase() + value.slice(1) : value;
const sizeOption = (_sizes: Sizes, choice: SizeChoice) => choice.label;
/** What choosing another size changes: the computer changes size at its next cold start (ADR 0139). */
function SizeChange({from, to, members}: {sizes: Sizes; from: string; to: string; members?: number}) {
  if (from === to) return null;
  if (members === 0) return <p className="muted small size-change" role="status">No member follows the company default now; new members will.</p>;
  return <p className="muted small size-change" role="status">{`${members === undefined ? 'The computer changes' : 'Their computers change'} to ${sizeName(to)} the next time ${members === undefined ? 'it starts' : 'each starts'} from cold.`}</p>;
}
/** A member's computer size: their own, or the company default (ADR 0139). Any member,
 * including an administrator themself, may be given a size. */
function SizeForm({person, data, csrf}: {person: Person; data: PeopleSnapshot; csrf: string}) {
  const proposal = new URLSearchParams(location.search);
  const proposed = proposal.get('computer_member') === person.id && proposal.get('computer_size') === 'large';
  const [size, setSize] = useState(proposed ? 'large' : person.computer_size);
  return <form method="post" action={data.actions.size} className="people-size">
    <Csrf value={csrf}/><input type="hidden" name="membership" value={person.id}/>
    <label htmlFor={`size-${person.id}`}>Computer of {person.name}</label>
    <div className="company-role-controls"><select id={`size-${person.id}`} name="size" value={size} onChange={e => setSize(e.target.value)}>
      <option value="">Company default ({sizeOption(data.sizes, data.sizes.choices.find(choice => choice.value === data.sizes.default) || {value: data.sizes.default, label: sizeLabel(data.sizes, data.sizes.default)})})</option>
      {data.sizes.choices.map(choice => <option key={choice.value} value={choice.value}>{sizeOption(data.sizes, choice)}</option>)}
    </select><button className="secondary" type="submit" disabled={size === person.computer_size}>Save size</button></div>
    <SizeChange sizes={data.sizes} from={person.computer_size || data.sizes.default} to={size || data.sizes.default}/>
  </form>;
}
function DefaultSize({data, csrf}: {data: PeopleSnapshot; csrf: string}) {
  const [size, setSize] = useState(data.sizes.default);
  // Members on the company default: active and suspended ones.
  const following = data.rows.filter(row => !row.computer_size && row.status_value !== 'deleted').length;
  return <form method="post" action={data.actions.default_size} id="company-computer-size" className="company-computer-size">
    <Csrf value={csrf}/><h4>Computer sizes</h4>
    {/* docs/editions.md: an extension's slot text can replace this help. */}
    <p className="muted small">{slotText('people.size-help', 'Each member\'s computer runs at their own size or the company default. ')}{data.sizes.applies}</p>
    <label htmlFor="company-default-size">Company default</label>
    <div className="company-role-controls"><select id="company-default-size" name="size" value={size} onChange={e => setSize(e.target.value)}>
      {data.sizes.choices.map(choice => <option key={choice.value} value={choice.value}>{sizeOption(data.sizes, choice)}</option>)}
    </select><button className="secondary" type="submit" disabled={size === data.sizes.default}>Save default</button></div>
    <SizeChange sizes={data.sizes} from={data.sizes.default} to={size} members={following}/>
  </form>;
}
/* Resetting wipes a member's computer; account, roles, agents and connections stay. */
function ResetComputer({person, action, csrf}: {person: Person; action: string; csrf: string}) {
  const [open, setOpen] = useState(false);
  const [command, setCommand] = useState('');
  const [typed, setTyped] = useState('');
  if (!open) return <button type="button" className="secondary danger" onClick={() => { setCommand(crypto.randomUUID()); setOpen(true); }}>Reset computer…</button>;
  const matches = !!person.email && typed.trim().toLowerCase() === person.email.toLowerCase();
  return <form method="post" action={action} className="people-delete">
    <Csrf value={csrf}/><input type="hidden" name="membership" value={person.id}/><input type="hidden" name="command" value={command}/>
    <p><strong>Reset {person.name}&apos;s computer?</strong> The computer&apos;s files and browser state are erased and cannot be recovered.
      Their account, roles, agents, and connections stay. Their next turn starts on a fresh computer.</p>
    <label htmlFor={`reset-computer-${person.id}`}>Type {person.email} to confirm</label>
    <input id={`reset-computer-${person.id}`} name="confirm" autoComplete="off" value={typed} onChange={event => setTyped(event.target.value)}/>
    <div className="company-role-controls">
      <button type="submit" className="danger" disabled={!matches}>Reset computer</button>
      <button type="button" className="secondary" onClick={() => { setOpen(false); setCommand(''); setTyped(''); }}>Cancel</button>
    </div>
  </form>;
}
/* ADR 0150: deleting frees a suspended member's computer. The text entry people.delete-note may replace the open sentence
 * about their records. */
function DeleteMember({person, action, csrf}: {person: Person; action: string; csrf: string}) {
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState('');
  if (!open) return <button type="button" className="secondary danger" onClick={() => setOpen(true)}>Delete…</button>;
  const matches = !!person.email && typed.trim().toLowerCase() === person.email.toLowerCase();
  return <form method="post" action={action} className="people-delete">
    <Csrf value={csrf}/><input type="hidden" name="membership" value={person.id}/>
    <p><strong>Delete {person.name}?</strong> Their computer and the files on it are deleted and cannot be recovered.
      {' '}{slotText('people.delete-note', 'Their conversations, agents, and other records are erased by the daily cleanup after their computer is freed.')} This cannot be undone.</p>
    <label htmlFor={`delete-${person.id}`}>Type {person.email} to confirm</label>
    <input id={`delete-${person.id}`} name="confirm" autoComplete="off" value={typed} onChange={event => setTyped(event.target.value)}/>
    <div className="company-role-controls">
      <button type="submit" className="danger" name="action" value="delete" disabled={!matches}>Delete member</button>
      <button type="button" className="secondary" onClick={() => { setOpen(false); setTyped(''); }}>Cancel</button>
    </div>
  </form>;
}
const MemberCard = memo(function MemberCard({person, data, csrf,expanded,onToggle}: {person: Person; data: PeopleSnapshot; csrf: string;expanded:boolean;onToggle:()=>void}) {
  return <li id={`person-${person.id}`} className="company-person" data-status={person.status_value}>
    <button type="button" className="company-person-summary" aria-expanded={expanded} aria-controls={`person-details-${person.id}`} onClick={onToggle}>
      <span className="company-person-identity"><strong>{person.name}</strong>{person.email && person.email !== person.name && <span className="muted small">{person.email}</span>}</span>
      <span className="company-person-role">{person.roles.map(role=>data.roles.find(([value])=>value===role)?.[1]||role).join(', ')||person.role}</span><span className="company-member-status">{person.status}</span><span aria-hidden="true">{expanded?'▾':'▸'}</span>
    </button>
    {expanded&&<div id={`person-details-${person.id}`} className="company-person-details">
    <p className="company-person-groups"><strong>Groups:</strong> {person.teams.join(', ') || 'None'}</p>
    <Slot name="people.panel" props={{place: 'computer', person, data, csrf}}/>
    {person.capabilities&&<p className="muted small">Can manage: {person.capabilities.join('; ')||'Own permitted workspace only'}</p>}
    <Slot name="people.panel" props={{place: 'roles', person, data, csrf}}/>
    {person.editable ? <div className="company-person-actions">
      {person.role_editable!==false&&data.actions.roles&&<RoleSetEditor id={person.id} name={person.name} roles={person.roles} revision={person.role_revision??0} catalog={data.roles} capabilities={data.role_capabilities} action={data.actions.roles} csrf={csrf}/>}
      {(person.status_value === 'active' || person.status_value === 'suspended') && <form method="post" action={data.actions.status} className="people-status">
        <Csrf value={csrf}/><input type="hidden" name="membership" value={person.id}/>
        {person.status_value === 'active'
          ? <ConfirmButton label="Suspend" confirm={`Suspend ${person.name}`} cancel="Keep access" submit={{name: 'action', value: 'suspend'}}
            question={`Suspend ${person.name}? Their access to chats, agents, rooms and their computer ends within a few minutes. You can reactivate them later.`}/>
          : <button className="secondary" type="submit" name="action" value="reactivate">Reactivate</button>}
      </form>}
      {person.status_value === 'suspended' && <DeleteMember person={person} action={data.actions.status} csrf={csrf}/>}
      {data.actions.reset_computer && person.status_value !== 'deleted' && <ResetComputer person={person} action={data.actions.reset_computer} csrf={csrf}/>}
      {person.factor_resettable && <form method="post" action={data.actions.status} className="people-status">
        <Csrf value={csrf}/><input type="hidden" name="membership" value={person.id}/>
        <ConfirmButton label="Reset authenticator" confirm={`Reset authenticator for ${person.name}`} cancel="Keep it" submit={{name: 'action', value: 'factor-reset'}}
          question={`Reset ${person.name}'s authenticator? Their recovery codes stop working, they are signed out now, and they set up a new app at their next sign-in. Check that this request really comes from them.`}/>
      </form>}
    </div> : person.status_value === 'deleted'
      ? (person.computer_freed
        ? <p className="muted small">Deleted. {slotText('people.deleted-note', 'Their computer is deleted and its storage is reclaimed later. Their conversations, agents, and other records are erased by the daily cleanup.')}</p>
        : <form method="post" action={data.actions.status} className="people-status">
          <Csrf value={csrf}/><input type="hidden" name="membership" value={person.id}/>
          <p className="muted small">Deleted. Their computer couldn't be removed yet. Choose Retry freeing the computer. If it keeps failing, ask whoever runs Dezk for your company.</p>
          <button className="secondary" type="submit" name="action" value="free">Retry freeing the computer</button>
        </form>)
      : <><p>{person.role}</p><p className="muted small">{person.protected_reason}</p></>}
    <Slot name="people.panel" props={{place: 'access', person, data, csrf}}/>
    {person.ownership_editable&&data.actions.ownership&&person.roles&&<OwnershipEditor id={person.id} name={person.name} roles={person.roles} revision={person.role_revision??0} lastOwner={!!person.last_owner} active={person.status_value==='active'} action={data.actions.ownership} csrf={csrf}/>}
    {data.can_manage_sizes!==false&&<SizeForm person={person} data={data} csrf={csrf}/>}
    </div>}
  </li>;
});
// What each role opens, as tenancy/views.py and the role sets grant it. docs/editions.md (amendment of 2026-11-26): an
// extension adds the help of its roles as `role.help` entries (company_roles.tsx) and the text of a separate grant.
function roleHelp(extra: [string, string][]): [string, string][] {
  return [
    ['Member', slotText('roles.help.member', 'Uses agents in their own workspace.')],
    ['Security administrator', slotText('roles.help.security-admin', 'Company settings, including retention, and People. Cannot grant ownership or manage owners.')],
    ['Company owner', slotText('roles.help.company-owner', 'Full administration of this company and ownership delegation. No access to other companies or raw connector credentials.')],
    ['Network administrator', 'The Admin Network tab only.'],
    ...extra,
    ['Activity viewer', 'The company activity view: who is active and what each agent is doing, with tool names, run times, tokens, cost, and model. No messages, tool arguments, results, files, or screens.'],
  ];
}
function RoleHelp({capabilities,catalog}:{capabilities?:Record<string,string[]>;catalog:[string,string][]}) {
  const extra = roleHelpEntries().flatMap(entry => entry.help), unassigned = unassignedRoles();
  return <details className="company-role-help"><summary>What each role can do</summary>
    <dl>{(capabilities?catalog.filter(([role])=>!unassigned.includes(role)).map(([role,label])=>[label,capabilities[role]?.join('; ')||'Own permitted workspace only']):roleHelp(extra)).map(([role, help]) => <div key={role}><dt>{role}</dt><dd>{help}</dd></div>)}</dl>
    <p className="muted small">Personal connections and credentials stay with each person whatever their role.</p>
  </details>;
}
const day = (iso: string) => new Date(iso).toLocaleDateString([], {day: 'numeric', month: 'short'});

function InvitationGroups({groups}: {groups: GroupChoice[]}) {
  const [selected, setSelected] = useState<string[]>([]);
  if (!groups.length) return null;
  const active = selected.filter(id => groups.some(group => group.id === id));
  return <fieldset><legend>Initial groups (optional)</legend>
    {active.length > 0 && <input type="hidden" name="groups" value={JSON.stringify(active)}/>}
    <p className="muted small">Assigned when the person accepts, before their computer first starts.</p>
    {groups.map(group => <label className="check" key={group.id}>
      <input type="checkbox" aria-label={`Initial group ${group.name}`} checked={active.includes(group.id)}
        onChange={event => setSelected(old => (event.target.checked ? [...old, group.id] : old.filter(id => id !== group.id)).sort())}/>{group.name}</label>)}
  </fieldset>;
}

function PendingInvitations({rows, action, csrf}: {rows: Pending[]; action?: string; csrf: string}) {
  return <section className="company-pending" aria-label="Pending invitations">
    <h4>Pending invitations ({rows.length})</h4>
    <ul className="company-pending-list">{rows.map(row => <li key={row.id}>
      <div><strong>{row.email}</strong> <span className="muted small">{row.roles.join(', ')}{row.groups?.length ? ` · Groups: ${row.groups.join(', ')}` : ''}</span><br/>
        <span className="muted small">Invited by {row.invited_by} on {day(row.created_at)} · expires {day(row.expires_at)}</span></div>
      {action && <form method="post" action={action}><Csrf value={csrf}/><input type="hidden" name="invitation" value={row.id}/>
        <button type="submit" className="secondary small-button danger" aria-label={`Revoke the invitation for ${row.email}`}>Revoke</button></form>}
    </li>)}</ul>
  </section>;
}

const nameCollator = new Intl.Collator(undefined, {sensitivity: 'base', numeric: true});

export function People({data, csrf}: {data: PeopleSnapshot; csrf: string}) {
  const invite = useSlot('people.panel');
  const invitePart = (place: InvitePanel['place']) => invite.map(entry => entry.render?.({place, data} satisfies InvitePanel)).find(Boolean) ?? null;
  const requested = new URLSearchParams(location.search).get('computer_member');
  const target = data.can_manage_sizes === false ? undefined : data.rows.find(person => person.id === requested);
  const [query, setQuery] = useState(target?.email || '');
  const [status, setStatus] = useState('all');
  const [role,setRole]=useState('all');const [group,setGroup]=useState('all');const [sort,setSort]=useState('az');
  const [page,setPage]=useState(0);const [expanded,setExpanded]=useState<string|null>(target?.id || null);
  const statusOptions = useMemo(
    () => [...new Map(data.rows.map(row => [row.status_value, row.status])).entries()],
    [data.rows],
  );
  const groupOptions = useMemo(
    () => [...new Set(data.rows.flatMap(row => row.teams))].sort((a, b) => a.localeCompare(b)),
    [data.rows],
  );
  const rows = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase();
    return data.rows.filter(person => (status === 'all' || person.status_value === status) &&
      (role === 'all' || person.roles.includes(role)) && (group === 'all' || person.teams.includes(group)) &&
      (!needle || [person.name, person.email, person.role, ...person.teams].join(' ').toLocaleLowerCase().includes(needle)))
      .sort((a, b) => (sort === 'za' ? -1 : 1) * (nameCollator.compare(a.name, b.name) || a.email.localeCompare(b.email) || a.id.localeCompare(b.id)));
  }, [data.rows, query, status, role, group, sort]);
  const pageSize=20;const pages=Math.max(1,Math.ceil(rows.length/pageSize));const current=Math.min(page,pages-1);
  const visible=rows.slice(current*pageSize,(current+1)*pageSize);
  const reset=()=>{setPage(0);setExpanded(null);};
  return <div className="company-people"><h3>People</h3>
    <p className="muted small">Role changes take effect within a few minutes. Suspension ends access within a few minutes and keeps the member’s history.</p>
    <RoleHelp capabilities={data.role_capabilities} catalog={data.roles}/>
    {data.can_manage_sizes!==false&&<DefaultSize data={data} csrf={csrf}/>}
    <details className="company-invite"><summary>Invite a person</summary>
      {data.invitations ? <><p className="muted small">{invitePart('invite-intro')
          // Name what the link opens; under the authenticator policy with no provider it is a password.
          ??(data.invitation_sign_in==='password'?'Create a private link to set a password and an authenticator app, shown once and valid for 24 hours.'
          :slotText('people.invite-link', 'Create a private sign-in link, shown once and valid for 24 hours.'))}</p>
        <form method="post" action={data.actions.invite} id="people-invite-form">
          <Csrf value={csrf}/><label htmlFor="people-invite-email">Email</label><input id="people-invite-email" type="email" name="email" required maxLength={254} autoComplete="email"/>
          {invitePart('invite')}
          {data.can_manage_groups && !!data.groups?.length && <InvitationGroups groups={data.groups}/>}
          {(data.actions.roles||data.role_capabilities)?<InvitationRoles catalog={data.can_manage_roles===false?data.roles.filter(([role])=>role==='member'):data.roles}/>:<><label htmlFor="people-invite-role">Invitation role</label><select id="people-invite-role" name="role" defaultValue="member">
            {data.roles.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select><button type="submit">Create invitation</button></>}
        </form></> : <p id="people-invite-disabled" className="muted small">{slotText('people.invitation-unavailable', 'Invitations need a sign-in method that isn\'t set up for your company.')} Ask whoever runs Dezk for your company.</p>}
    </details>
    {!!data.pending?.length && <PendingInvitations rows={data.pending} action={data.actions.revoke_invitation} csrf={csrf}/>}
    <div className="company-people-filters"><div><label htmlFor="people-search">Find people</label>
      <input id="people-search" type="search" placeholder="Name, email, role or group" value={query} onChange={e => {setQuery(e.target.value);reset();}}/></div>
      <div><label htmlFor="people-status-filter">Membership status</label><select id="people-status-filter" value={status} onChange={e => {setStatus(e.target.value);reset();}}>
        <option value="all">All statuses</option>{statusOptions.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></div>
      <div><label htmlFor="people-role-filter">Role</label><select id="people-role-filter" value={role} onChange={e=>{setRole(e.target.value);reset();}}><option value="all">All roles</option>{data.roles.map(([value,label])=><option key={value} value={value}>{label}</option>)}</select></div>
      <div><label htmlFor="people-group-filter">Group</label><select id="people-group-filter" value={group} onChange={e=>{setGroup(e.target.value);reset();}}><option value="all">All groups</option>{groupOptions.map(name=><option key={name} value={name}>{name}</option>)}</select></div>
      <div><label htmlFor="people-sort">Sort people</label><select id="people-sort" value={sort} onChange={e=>{setSort(e.target.value);reset();}}><option value="az">Name · A–Z</option><option value="za">Name · Z–A</option></select></div>
      <button type="button" className="secondary" onClick={()=>{setQuery('');setStatus('all');setRole('all');setGroup('all');setSort('az');reset();}}>Clear filters</button></div>
    <p className="muted small" role="status">{rows.length} of {data.rows.length} people</p>
    <ul id="people-rows" className="company-people-list">{visible.map(person => <MemberCard key={person.id} person={person} data={data} csrf={csrf} expanded={expanded===person.id} onToggle={()=>setExpanded(old=>old===person.id?null:person.id)}/>)}</ul>
    {pages>1&&<nav className="company-people-pages" aria-label="People pages"><button type="button" className="secondary" disabled={current===0} onClick={()=>{setPage(current-1);setExpanded(null);}}>Previous people</button><span>Page {current+1} of {pages}</span><button type="button" className="secondary" disabled={current===pages-1} onClick={()=>{setPage(current+1);setExpanded(null);}}>Next people</button></nav>}
    {!rows.length && <p>No people match these filters.</p>}
  </div>;
}
export function mountCompanyOverview(overview: HTMLElement, snapshot: CompanySnapshot) {
  const overviewRoot = createRoot(overview);
  overviewRoot.render(<Overview data={snapshot}/>);
  return {clear() {overviewRoot.render(null);}};
}
export function mountCompanyPeople(people: HTMLElement, snapshot: PeopleSnapshot, csrf: string) {
  const peopleRoot = createRoot(people);
  peopleRoot.render(<People data={snapshot} csrf={csrf}/>);
  return {clear() {peopleRoot.render(null);}};
}
export function mountCompany(overview: HTMLElement, people: HTMLElement | null, snapshot: CompanySnapshot, csrf: string) {
  const o = mountCompanyOverview(overview, snapshot);
  const p = people && snapshot.people ? mountCompanyPeople(people, snapshot.people, csrf) : null;
  return {clear() {o.clear(); p?.clear();}};
}
