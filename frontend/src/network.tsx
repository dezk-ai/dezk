// docs/editions.md: an extension adds sections to this tab (`connections.section` entries with the place network-tab).
import {slotText, useSlot} from './slots';
import {createRoot} from 'react-dom/client';
import {Fragment, useEffect, useRef, useState, type FormEvent, type ReactNode, type RefObject} from 'react';
import {CLASS_LABELS, DeltaPanel, fetchPreview, observable, type Delta, type Preview} from './network_delta';
import {stamp} from './time';

type Rule = {id: number; action: 'allow' | 'deny'; host: string; scope: string; locked: boolean};
type AddressValue = {cidr: string; protocol: 'tcp'; port_start: number; port_end: number};
type AddressRule = AddressValue & {id: number; action: 'allow' | 'deny'; scope: string; locked: boolean};
// ADR 0120 observe mode: the tenant's one observed candidate and its report.
export type Observation = {state: string; started_at: string; expires_at: string; base_revision: number; observed_revision: number;
  delta_counts: Record<string, number>; candidate_digest: string; observe_url: string; enforce_url: string; withdraw_url: string; report_url: string};
export type ReportRow = {subject: string; kind: string; destination: string; reason: string; count: number; first_seen: number; last_seen: number};
export type Report = {rows: ReportRow[]; overflow: number; rows_total: number; unavailable: boolean; configured: boolean};
// An ADR 0120 egress access request awaiting the approver. `reason` is bot
// text and is rendered as text only; `grant_preview` is the exact entry an
// approval adds; `delta` is null past the snapshot's per-page compile bound.
export type EgressRequest = {id: string; subject: {id: string; name: string}; team: string | null;
  candidate_teams: {id: string; name: string}[]; kind: 'hostname' | 'address'; destination: string;
  rule: Record<string, unknown>; reason: string; created_at: string; expires_at: string; policy_revision: number;
  stale: boolean; ceiling_refusal: string | null; grant_preview: Record<string, Record<string, unknown[]>> | null;
  delta_team: string | null; delta: Delta | null};
export type NetworkSnapshot = {can_edit_policy?:boolean; action: string; preview: string; observe_action: string; observation: Observation | null;
  revision: number | null; saved_at: string; mode: string; served_mode: string; served_modes?: string[];
  egress_action?: string; egress_requests?: EgressRequest[];
  company_defaults: string[]; company_restrictions: string[]; company_locks: string[]; team_grants: Record<string,string[]>;
  company_address_grants: AddressValue[]; company_address_restrictions: AddressValue[]; company_address_locks: AddressValue[];
  team_address_grants: Record<string,AddressValue[]>;
  teams: {id: string; name: string}[]; retired_teams?: string[]; groups: {name: string; members: string[]; connectors: string[]}[]};
const modes = [
  {value:'none', label:'Block all outbound access', help:'No public hostnames are allowed. Saved allow rules remain available for a later mode change.'},
  {value:'allow-all', label:'Allow public hostnames except denied destinations', help:'Public hostnames are allowed, subject to deny rules and platform restrictions. Private addresses remain blocked.'},
  {value:'defaults-plus-team', label:'Allow company and group destinations only', help:'Company allow rules and the member’s group grants are combined. Deny rules still apply.'},
  {value:'team-only', label:'Allow group destinations only', help:'Only the member’s group grants allow access. Company allow rules are ignored; company deny rules still apply.'},
];
function initialRules(data: NetworkSnapshot): Rule[] {
  const rules: Rule[] = [];
  const add = (host: string, action: Rule['action'], locked = false, scope = 'company') => rules.push({id: rules.length, host, action, scope, locked});
  data.company_defaults.forEach(host => add(host, 'allow'));
  data.company_restrictions.forEach(host => add(host, 'deny'));
  data.company_locks.forEach(host => add(host, 'deny', true));
  Object.entries(data.team_grants).forEach(([team, hosts]) => hosts.forEach(host => add(host, 'allow', false, team)));
  return rules;
}
function fields(rules: Rule[]) {
  const defaults: string[] = [], restrictions: string[] = [], locks: string[] = [];
  const grants: Record<string,string[]> = {};
  for (const rule of rules) {
    const host = rule.host.trim();
    if (rule.scope !== 'company') (grants[rule.scope] ??= []).push(host);
    else if (rule.action === 'allow') defaults.push(host);
    else if (rule.locked) locks.push(host);
    else restrictions.push(host);
  }
  return {company_defaults:defaults.join('\n'),company_restrictions:restrictions.join('\n'),company_locks:locks.join('\n'),team_grants:JSON.stringify(grants)};
}
function initialAddressRules(data: NetworkSnapshot): AddressRule[] {
  const rules: AddressRule[] = [];
  const add = (value: AddressValue, action: AddressRule['action'], locked = false, scope = 'company') =>
    rules.push({id: rules.length, ...value, action, scope, locked});
  data.company_address_grants.forEach(rule => add(rule, 'allow'));
  data.company_address_restrictions.forEach(rule => add(rule, 'deny'));
  data.company_address_locks.forEach(rule => add(rule, 'deny', true));
  Object.entries(data.team_address_grants).forEach(([team, values]) => values.forEach(rule => add(rule, 'allow', false, team)));
  return rules;
}
function addressFields(rules: AddressRule[]) {
  const grants: AddressValue[] = [], restrictions: AddressValue[] = [], locks: AddressValue[] = [];
  const teamGrants: Record<string,AddressValue[]> = {};
  for (const rule of rules) {
    const value: AddressValue = {cidr:rule.cidr.trim(),protocol:'tcp',port_start:rule.port_start,port_end:rule.port_end};
    if (rule.scope !== 'company') (teamGrants[rule.scope] ??= []).push(value);
    else if (rule.action === 'allow') grants.push(value);
    else if (rule.locked) locks.push(value);
    else restrictions.push(value);
  }
  return {company_address_grants:JSON.stringify(grants),company_address_restrictions:JSON.stringify(restrictions),
    company_address_locks:JSON.stringify(locks),team_address_grants:JSON.stringify(teamGrants)};
}
// How the two rule sets meet, as the enforcement code decides it; shown under
// both tabs as help, closed until asked for.
function CombineHelp() {
  return <details className="network-help"><summary>How hostname and IP rules combine</summary>
    <ul>
      <li><strong>Each connection is checked by one set.</strong> A connection to a name, such as api.example.com, is checked against the hostname rules. A connection made straight to an IP address is checked against the IP rules.</li>
      <li><strong>The default policy covers hostnames only.</strong> Without IP rules, direct IP connections are blocked under every default policy.</li>
      <li><strong>The two sets do not cover each other.</strong> Allowing a hostname does not open its server’s IP address. Denying a hostname blocks secure connections that name it, even at an allowed IP address, but not connections that name no site. To block a service completely, deny its hostname and its IP range.</li>
      <li><strong>An IP allow is broad.</strong> It permits direct connections to that range on the allowed ports. A secure connection that names a site also needs that site allowed by the hostname rules; one that names no site is allowed by the IP rule alone. Allow IP ranges only for servers you trust.</li>
      <li><strong>Groups only add access.</strong> A member gets the allows from every group they belong to. Company deny and locked rules always win, in both sets.</li>
      <li><strong>Some addresses are always blocked.</strong> Loopback, link-local, multicast, reserved and platform addresses cannot be allowed. Private ranges such as 10.0.0.0/8 are reachable only through an explicit IP allow.</li>
    </ul>
    <p className="muted small">The platform enforces both sets for each computer. Saved changes reach running computers within a few minutes.</p>
  </details>;
}
async function fetchReport(url: string): Promise<Report> {
  const response = await fetch(url, {credentials: 'same-origin', headers: {Accept: 'application/json'}});
  const payload = await response.json().catch(() => ({}));
  if (!response.ok || !Array.isArray(payload.rows)) throw new Error(payload.error || 'The observation report could not be read.');
  return payload as Report;
}
const when = (seconds: number) => stamp(new Date(seconds * 1000));
// The observation beside the enforced policy: its dates, the delta that
// admitted it, the node's report of what it would deny, and its two ends.
function ObservationPanel({observation, csrf}: {observation: Observation; csrf: string}) {
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const load = async () => {
    setLoading(true); setError('');
    try {setReport(await fetchReport(observation.report_url));}
    catch (failure) {setReport(null); setError(failure instanceof Error ? failure.message : 'The observation report could not be read.');}
    finally {setLoading(false);}
  };
  useEffect(() => {void load();}, [observation.report_url]);
  const counts = Object.entries(observation.delta_counts).filter(([, count]) => count > 0);
  const end = (url: string, id: string, label: string) => <form method="post" action={url} className="network-observation-end">
    <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/><button type="submit" id={id} className={id.endsWith('withdraw') ? 'secondary' : ''}>{label}</button></form>;
  return <section className="network-observation" id="network-observation" aria-labelledby="network-observation-title">
    <h4 id="network-observation-title">Trying out a restriction</h4>
    <p className="muted small">Started {stamp(new Date(observation.started_at))} · ends {stamp(new Date(observation.expires_at))} unless enforced or withdrawn.
      {' '}The current rules stay in force during the trial; nothing changes for members until you apply the restriction.</p>
    {counts.length ? <p className="muted small">Change under observation: {counts.map(([cls, count]) => `${CLASS_LABELS[cls] || cls} · ${count}`).join(', ')}</p>
      : <p className="muted small">This restriction changes no member’s reachable destinations.</p>}
    <div className="network-rule-heading"><h4>Connections the restriction would block</h4><button type="button" className="secondary" id="network-observation-refresh" onClick={() => void load()} disabled={loading}>Refresh</button></div>
    {loading && !report && <p className="muted small" role="status">Reading the report…</p>}
    {error && <p className="error" role="alert">{error}</p>}
    {report && !report.configured && <p className="muted small" id="network-observation-unconfigured">Trial reports aren't available for your company, so this tab can't show what the restriction would block. Ask whoever runs Dezk for your company.</p>}
    {report && report.configured && report.unavailable && <p className="error" role="alert" id="network-observation-unavailable">The trial report can't be loaded right now. The trial keeps running; try again later.</p>}
    {report && !report.unavailable && !report.rows.length && <p className="muted small">Nothing would have been blocked so far.</p>}
    {report && report.rows.length > 0 && <div className="audit-table-scroll" role="region" aria-label="Observation report" tabIndex={0}><table className="audit-table">
      <thead><tr><th scope="col">Member</th><th scope="col">Kind</th><th scope="col">Destination</th><th scope="col">Reason</th><th scope="col">Count</th><th scope="col">First seen</th><th scope="col">Last seen</th></tr></thead>
      <tbody id="network-observation-rows">{report.rows.map(row => <tr key={[row.subject, row.kind, row.destination, row.reason].join('|')}>
        <td title={row.subject}>{row.subject.slice(0, 8)}</td><td>{row.kind}</td><td>{row.destination}</td><td>{row.reason}</td><td>{row.count}</td><td>{when(row.first_seen)}</td><td>{when(row.last_seen)}</td></tr>)}</tbody></table></div>}
    {report && report.rows_total > report.rows.length && <p className="muted small">Showing {report.rows.length} of {report.rows_total} destinations.</p>}
    {report && report.overflow > 0 && <p className="muted small" id="network-observation-overflow">{report.overflow} more connections were counted but not listed because the report is full.</p>}
    <div className="network-save">{end(observation.enforce_url, 'network-observation-enforce', 'Apply the restriction')}{end(observation.withdraw_url, 'network-observation-withdraw', 'Cancel the trial')}</div>
  </section>;
}
/** What the hook of a `connections.section` entry with the place network-tab receives: the snapshot, the root of the tab
 * (to know when it shows), the selected section, and the tab button of a section. */
export type NetworkSectionProps = {data: NetworkSnapshot; csrf: string; root: RefObject<HTMLDivElement | null>;
  section: string; setSection: (section: string) => void; tab: (name: string, label: string) => ReactNode};
/** The parts of the sections that the hook gives, at their places: `status` after the introduction, `tabs` after the
 * Access policy tab, and `panels` before the policy panel. */
export type NetworkSection = {status?: ReactNode; tabs?: ReactNode; panels?: ReactNode};
// The decided requests of this page view, by request id: a decision answers
// in place, so its card is replaced by this line rather than the page reloading.
type Decided = Record<string, {destination: string; text: string; ok: boolean}>;
function Network({data: initial, csrf}: {data: NetworkSnapshot; csrf: string}) {
  // An access-request decision answers with the fresh snapshot (2026-10-11): a
  // full-page post reset the open tab, the scroll and the other cards.
  const [data, setData] = useState(initial);
  const [decided, setDecided] = useState<Decided>({});
  const [order, setOrder] = useState(() => (initial.egress_requests ?? []).map(item => item.id));
  // The snapshot the policy form's rules were taken from; a decision that
  // saves a new revision moves it forward unless the form has unsaved edits.
  const [base, setBase] = useState(initial);
  const [rules, setRules] = useState(() => initialRules(base));
  const [addressRules, setAddressRules] = useState(() => initialAddressRules(base));
  const [mode, setMode] = useState(base.mode);
  const nextId = useRef(rules.length);
  const form = useRef<HTMLFormElement>(null);
  const dirty = mode !== base.mode || JSON.stringify(rules) !== JSON.stringify(initialRules(base))
    || JSON.stringify(addressRules) !== JSON.stringify(initialAddressRules(base));
  // ADR 0026 amendment 2026-10-13: a node-authority deployment serves each company its own mode.
  const served = data.served_modes?.length ? data.served_modes : data.served_mode ? [data.served_mode] : [];
  const servedHere = (value: string) => !served.length || served.includes(value);
  const supported = servedHere(mode);
  const update = (id: number, values: Partial<Rule>) => setRules(current => current.map(rule => {
    if (rule.id !== id) return rule;
    const changed = {...rule, ...values};
    if (changed.scope !== 'company') {changed.action = 'allow'; changed.locked = false;}
    if (changed.action === 'allow') changed.locked = false;
    return changed;
  }));
  const add = () => {const id = nextId.current++; setRules(current => [...current,{id,host:'',action:'allow',scope:'company',locked:false}]);};
  const nextAddressId = useRef(addressRules.length);
  const updateAddress = (id: number, values: Partial<AddressRule>) => setAddressRules(current => current.map(rule => {
    if (rule.id !== id) return rule;
    const changed = {...rule, ...values};
    if (changed.scope !== 'company') {changed.action = 'allow'; changed.locked = false;}
    if (changed.action === 'allow') changed.locked = false;
    return changed;
  }));
  const addAddress = () => {const id = nextAddressId.current++; setAddressRules(current => [...current,
    {id,cidr:'',protocol:'tcp',port_start:443,port_end:443,action:'allow',scope:'company',locked:false}]);};
  const reset = () => {setBase(data); setRules(initialRules(data)); setAddressRules(initialAddressRules(data)); setMode(data.mode);
    nextId.current = initialRules(data).length; nextAddressId.current = initialAddressRules(data).length;};
  useEffect(() => {if (data !== base && !dirty) reset();}, [data]);
  const decide = (id: string, destination: string, answer: DecisionAnswer) => {
    // A refusal is kept too, so a request that left the list still shows why.
    setDecided(current => ({...current, [id]: {destination, text: answer.text, ok: answer.ok}}));
    if (answer.network) {
      const fresh = answer.network;
      setOrder(current => [...current, ...(fresh.egress_requests ?? []).map(item => item.id).filter(next => !current.includes(next))]);
      setData(fresh);
    }
  };
  const [view,setView]=useState<'hostnames'|'addresses'>('hostnames');
  const root=useRef<HTMLDivElement>(null);
  // Without the policy, the first section of an extension shows; it selects itself.
  const [section,setSection]=useState(data.can_edit_policy===false?'':'policy');
  const sectionNav=useRef<HTMLDivElement>(null);
  useEffect(()=>{
    const nav=sectionNav.current;
    const settings=nav?.closest<HTMLElement>('#settings');
    if(!nav||!settings)return;
    const header=settings.querySelector<HTMLElement>(':scope > .drawer-head');
    const tabs=settings.querySelector<HTMLElement>(':scope > .tabs');
    const previous=settings.style.getPropertyValue('--settings-header-height');
    const measure=()=>{
      const height=header?.getBoundingClientRect().height||0;
      settings.style.setProperty('--settings-header-height',`${height}px`);
      nav.style.setProperty('--network-sticky-top',`${height+(tabs?.getBoundingClientRect().height||0)}px`);
    };
    measure();
    const observer=new ResizeObserver(measure);
    if(header)observer.observe(header);
    if(tabs)observer.observe(tabs);
    return()=>{observer.disconnect();
      if(previous)settings.style.setProperty('--settings-header-height',previous);
      else settings.style.removeProperty('--settings-header-height');};
  },[]);
  // The change is reviewed before it is saved (ADR 0120): the first submit
  // posts the form to the preview URL and shows the delta; "Confirm save"
  // submits the same form with the preview's confirmation token.
  const [preview,setPreview]=useState<Preview|null>(null);
  const [previewError,setPreviewError]=useState('');
  const [reviewing,setReviewing]=useState(false);
  const confirming=useRef(false);
  const key=JSON.stringify([mode,fields(rules),addressFields(addressRules)]);
  const current=preview&&preview.key===key?preview:null;
  const review=async()=>{
    if(!form.current)return;
    setReviewing(true);setPreviewError('');
    try{setPreview(await fetchPreview(data.preview,form.current,key));}
    catch(error){setPreview(null);setPreviewError(error instanceof Error?error.message:'The change could not be reviewed.');}
    finally{setReviewing(false);}
  };
  // Confirm and observe submit the same reviewed form; observe posts it to
  // the observe action instead of the save action, and only when the delta
  // has no widening class (ADR 0120).
  const proceed=(action: string)=>{const target=form.current;if(!target)return;confirming.current=true;target.action=action;target.requestSubmit();target.action=data.action;};
  const confirm=()=>proceed(data.action);
  const observe={
    enabled:Boolean(current&&observable(current.delta)&&!data.observation),
    reason:data.observation?'A restriction is already on trial; apply or cancel it first.':'Only a change that removes access can be observed.',
    onObserve:()=>proceed(data.observe_action),
  };
  // A rule kept for a removed group applies to no one, and the server refuses to save it.
  const retired=(scope: string) => scope!=='company' && !data.teams.some(team=>team.id===scope);
  const retiredRules=rules.filter(rule=>retired(rule.scope)).length;
  const retiredAddressRules=addressRules.filter(rule=>retired(rule.scope)).length;
  const retiredLabel=(scope: string) => `${data.retired_teams?.includes(scope)?'Removed':'Unavailable'} group ${scope.slice(0,8)} — applies to no one`;
  const retiredNote=<p className="error network-retired-note" role="note">This rule belongs to a removed group, so it applies to no one. Choose a group or Company, or remove the rule.</p>;
  // Only the open tab's rule cards are rendered; an unfinished rule on the other
  // tab opens that tab instead of saving, so the browser can point at it.
  const submit=(event: FormEvent) => {
    if (retiredRules || retiredAddressRules) {event.preventDefault(); setPreview(null);
      setPreviewError('Some rules still belong to a removed group. Choose a current group or Company for each, or remove them, before saving.');
      setView(retiredRules ? 'hostnames' : 'addresses');}
    else if (view!=='hostnames' && rules.some(rule=>!rule.host.trim())) {event.preventDefault(); setView('hostnames');}
    else if (view!=='addresses' && addressRules.some(rule=>!rule.cidr.trim())) {event.preventDefault(); setView('addresses');}
    else if (!(confirming.current && current)) {event.preventDefault(); void review();}
    confirming.current=false;
  };
  const tab=(name: typeof view, label: string) => <button type="button" role="tab" id={`network-tab-${name}`} aria-controls={`network-panel-${name}`}
    aria-selected={view===name} className={'tab'+(view===name?' active':'')} onClick={()=>setView(name)}>{label}</button>;
  const sectionTab=(name: typeof section,label: string)=><button type="button" role="tab"
    id={`network-section-${name}`} aria-controls={`network-section-panel-${name}`} aria-selected={section===name}
    className={'tab'+(section===name?' active':'')} onClick={()=>setSection(name)}>{label}</button>;
  const added=useSlot('connections.section').filter(entry=>(entry.data as {place?: string} | undefined)?.place==='network-tab')
    .map(entry=>({id:entry.id,...entry.hook?.({data,csrf,root,section,setSection,tab:sectionTab} satisfies NetworkSectionProps) as NetworkSection}));
  const parts=(part: keyof NetworkSection)=>added.map(item=><Fragment key={item.id}>{item[part]}</Fragment>);
  return <div ref={root} className="network-policy"><h3>Network</h3>
    <p className="muted">{slotText('network.subtitle', 'Control internet access.')}</p>
    {parts('status')}
    <div ref={sectionNav} className="tabs network-sections" role="tablist" aria-label="Network settings">
      {data.can_edit_policy!==false&&sectionTab('policy','Access policy')}
      {parts('tabs')}
      {data.egress_action&&sectionTab('requests',`Access requests · ${(data.egress_requests??[]).length}`)}
    </div>
    {parts('panels')}
    {data.can_edit_policy!==false&&<div role="tabpanel" id="network-section-panel-policy" aria-labelledby="network-section-policy" hidden={section!=='policy'}>
    <h3>Outbound access policy</h3>
    <p className="muted small">{slotText('network.policy-help', 'Choose the destinations computers can reach directly.')}</p>
    <p className="network-saved">{data.revision===null?'No policy saved. Outbound access is blocked.':`Saved revision ${data.revision}`}
      {data.saved_at&&<span className="muted small"> · {stamp(new Date(data.saved_at))}</span>}</p>
    <p className="muted small">Saved policy is separate from connection status. It does not confirm when running computers have applied it.</p>
    {data.observation&&<ObservationPanel observation={data.observation} csrf={csrf}/>}
    {(retiredRules>0||retiredAddressRules>0)&&<p className="error" role="alert" id="network-retired-rules">{[[retiredRules,'hostname rule'],[retiredAddressRules,'IP rule']].filter(([count])=>count).map(([count,noun])=>`${count} ${noun}${count===1?'':'s'}`).join(' and ')} still {retiredRules+retiredAddressRules===1?'belongs':'belong'} to a removed group and {retiredRules+retiredAddressRules===1?'applies':'apply'} to no one. Choose a current group or Company for each, or remove {retiredRules+retiredAddressRules===1?'it':'them'}.</p>}
    <form ref={form} method="post" action={data.action} id="network-form" onSubmit={submit}>
      <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>
      {Object.entries(fields(rules)).map(([name,value]) => <input key={name} type="hidden" name={name} value={value}/>)}
      {Object.entries(addressFields(addressRules)).map(([name,value]) => <input key={name} type="hidden" name={name} value={value}/>)}
      <input type="hidden" name="mode" value={mode}/>
      {current && <input type="hidden" name="confirm" value={current.confirm}/>}
      <div className="tabs network-tabs" role="tablist" aria-label="Network rules">
        {tab('hostnames',`Hostnames · ${rules.length}`)}{tab('addresses',`IP addresses · ${addressRules.length}`)}</div>
      <CombineHelp/>
      {view==='hostnames' && <section role="tabpanel" id="network-panel-hostnames" aria-labelledby="network-tab-hostnames">
        <p className="muted small">Hostname rules cover connections your computers make to a name, over HTTPS on port 443. A connection made straight to an IP address uses the IP rules instead.</p>
        <label htmlFor="network-mode">Default policy for hostnames</label><select id="network-mode" aria-label="Default policy" value={mode} onChange={event => setMode(event.target.value)}>
          {modes.map(choice => <option key={choice.value} value={choice.value} disabled={!servedHere(choice.value)}>
            {choice.label}{servedHere(choice.value) ? '' : ' — unavailable here'}</option>)}
        </select><p className="muted small">{modes.find(choice => choice.value === mode)?.help}</p>
        {served.length === 1 && <p className="muted small">Your company can use “{modes.find(choice => choice.value === served[0])?.label || served[0]}”.</p>}
        <div className="network-rule-heading"><h3>Hostname rules · {rules.length}</h3><button id="network-add-rule" type="button" className="secondary" onClick={add}>Add rule</button></div>
        <p className="muted small">Deny overrides allow. A locked deny cannot be overridden by an exception. Group rules can only allow destinations.</p>
        <details><summary>Hostname examples</summary><p className="muted small">Use example.com for that exact name. Use *.example.com for subdomains; it does not include example.com itself. IP addresses, paths, public suffix wildcards and ports other than HTTPS 443 are not accepted.</p></details>
        <ul id="network-rules" className="network-rule-list">{rules.map((rule,index) => <li key={rule.id} className="network-rule-card">
          <div className="network-rule-heading"><strong>Rule {index+1}</strong><button type="button" className="secondary danger" aria-label={`Remove rule ${index+1}`} onClick={() => setRules(current => current.filter(item => item.id !== rule.id))}>Remove</button></div>
          <label htmlFor={`network-host-${rule.id}`}>Hostname for rule {index+1}</label><input id={`network-host-${rule.id}`} value={rule.host} onChange={e => update(rule.id,{host:e.target.value})} placeholder="api.example.com" required pattern="\S+" maxLength={253} spellCheck={false} autoCapitalize="none" autoFocus={rule.host === ''}/>
          <div className="network-rule-controls"><div><label htmlFor={`network-action-${rule.id}`}>Action</label><select id={`network-action-${rule.id}`} value={rule.action} disabled={rule.scope !== 'company'} onChange={e => update(rule.id,{action:e.target.value as Rule['action']})}><option value="allow">Allow</option><option value="deny">Deny</option></select></div>
            <div><label htmlFor={`network-scope-${rule.id}`}>Applies to</label><select id={`network-scope-${rule.id}`} value={rule.scope} onChange={e => update(rule.id,{scope:e.target.value})}>
              <option value="company">Company</option>{data.teams.map(team => <option key={team.id} value={team.id}>Group: {team.name}</option>)}
              {retired(rule.scope) && <option value={rule.scope}>{retiredLabel(rule.scope)}</option>}
            </select></div></div>
          {retired(rule.scope) && retiredNote}
          <label className="check"><input type="checkbox" checked={rule.locked} disabled={rule.scope !== 'company' || rule.action !== 'deny'} onChange={e => update(rule.id,{locked:e.target.checked})}/> Locked company deny</label>
          <p className="muted small">HTTPS · port 443</p>
        </li>)}</ul>
        {!rules.length && <p className="muted">No hostname rules. The default policy above still applies.</p>}
      </section>}
      {view==='addresses' && <section role="tabpanel" id="network-panel-addresses" aria-labelledby="network-tab-addresses">
        <p className="muted small">IP rules cover connections made straight to an IPv4 address, on any TCP port. The default hostname policy does not apply here: with no IP rules, direct connections to IP addresses are blocked.</p>
        <div className="network-rule-heading"><h3>IP address and port rules · {addressRules.length}</h3>
          <button id="network-add-address-rule" type="button" className="secondary" onClick={addAddress}>Add IP rule</button></div>
        <p className="muted small">Allow or deny outbound TCP connections to an IPv4 address range and inclusive port range. Deny overrides allow. Group rules can only allow access.</p>
        <details><summary>IP rule examples</summary><p className="muted small">Use 203.0.113.8/32 for one address or 203.0.113.0/24 for a range. Use the same start and end port for one port. IPv6 and UDP are not available yet.</p></details>
        <ul id="network-address-rules" className="network-rule-list">{addressRules.map((rule,index) => <li key={rule.id} className="network-rule-card">
          <div className="network-rule-heading"><strong>IP rule {index+1}</strong><button type="button" className="secondary danger" aria-label={`Remove IP rule ${index+1}`} onClick={() => setAddressRules(current => current.filter(item => item.id !== rule.id))}>Remove</button></div>
          <label htmlFor={`network-cidr-${rule.id}`}>IPv4 range for IP rule {index+1}</label><input id={`network-cidr-${rule.id}`} value={rule.cidr} onChange={e => updateAddress(rule.id,{cidr:e.target.value})} placeholder="203.0.113.0/24" required pattern="\S+" maxLength={18} spellCheck={false} autoCapitalize="none" autoFocus={rule.cidr === ''}/>
          <div className="network-port-controls"><div><label htmlFor={`network-port-start-${rule.id}`}>Start port</label><input id={`network-port-start-${rule.id}`} type="number" min="1" max="65535" required value={rule.port_start} onChange={e => updateAddress(rule.id,{port_start:Number(e.target.value)})}/></div>
            <div><label htmlFor={`network-port-end-${rule.id}`}>End port</label><input id={`network-port-end-${rule.id}`} type="number" min="1" max="65535" required value={rule.port_end} onChange={e => updateAddress(rule.id,{port_end:Number(e.target.value)})}/></div></div>
          <div className="network-rule-controls"><div><label htmlFor={`network-address-action-${rule.id}`}>Action</label><select id={`network-address-action-${rule.id}`} value={rule.action} disabled={rule.scope !== 'company'} onChange={e => updateAddress(rule.id,{action:e.target.value as AddressRule['action']})}><option value="allow">Allow</option><option value="deny">Deny</option></select></div>
            <div><label htmlFor={`network-address-scope-${rule.id}`}>Applies to</label><select id={`network-address-scope-${rule.id}`} value={rule.scope} onChange={e => updateAddress(rule.id,{scope:e.target.value})}>
              <option value="company">Company</option>{data.teams.map(team => <option key={team.id} value={team.id}>Group: {team.name}</option>)}
              {retired(rule.scope) && <option value={rule.scope}>{retiredLabel(rule.scope)}</option>}
            </select></div></div>
          {retired(rule.scope) && retiredNote}
          <label className="check"><input type="checkbox" checked={rule.locked} disabled={rule.scope !== 'company' || rule.action !== 'deny'} onChange={e => updateAddress(rule.id,{locked:e.target.checked})}/> Locked company deny</label>
          <p className="muted small">TCP only</p>
        </li>)}</ul>
        {!addressRules.length && <p className="muted">No direct IP address access is allowed.</p>}
      </section>}
      {!supported && <p className="error" role="alert">Choose the policy available for your company before saving.</p>}
      <DeltaPanel preview={current} error={previewError} busy={reviewing} onConfirm={confirm} idPrefix="network" observe={observe}/>
      <div className="network-save"><button type="submit" disabled={!supported || reviewing || (!dirty && data.revision !== null)}>{current ? 'Review again' : 'Review and save'}</button>
        {dirty && <><button type="button" className="secondary" onClick={reset}>Discard changes</button><span className="muted small" role="status">Unsaved changes</span></>}
        {dirty && data.revision !== base.revision && <p className="muted small" role="status" id="network-base-stale">An approved access request saved revision {data.revision} while you were editing. Your edits are still based on revision {base.revision ?? 'none'}; review shows what they would change, or discard them to start from the new revision.</p>}
      </div>
    </form>

    <details className="network-groups"><summary>Groups and access</summary><ul id="policy-team-rows">{data.groups.map(group => <li key={group.name}><h4>{group.name}</h4><p className="muted small">Members: {group.members.join(', ') || 'None'}</p><p className="muted small">Connectors: {group.connectors.join(', ') || 'None'}</p></li>)}</ul>
      {!data.groups.length && <p className="muted small">No active groups. Group-only rules currently grant nobody access.</p>}
    </details>
    </div>}
    {data.egress_action&&<div role="tabpanel" id="network-section-panel-requests" aria-labelledby="network-section-requests" hidden={section!=='requests'}>
      <EgressRequests data={data} csrf={csrf} decided={decided} order={order} onDecided={decide}/>
    </div>}
  </div>;
}
const CEILING_LABELS: Record<string,string> = {
  'mode-none': 'the default policy blocks all outbound access',
  'company-locked': 'a locked company deny covers it',
  restricted: 'a company deny rule covers it',
  'platform-denied': 'the platform denies it',
  'mandatory-mediated': 'the platform mediates it and it cannot be granted directly',
};
type DecisionAnswer = {ok: boolean; text: string; network: NetworkSnapshot | null};
// Post one decision and answer in place; the server's checks are
// those of the plain form post, which still works without script.
async function postDecision(form: HTMLFormElement, submitter: HTMLElement | null): Promise<DecisionAnswer> {
  const body = new FormData(form);
  if (submitter instanceof HTMLButtonElement && submitter.name) body.set(submitter.name, submitter.value);
  const response = await fetch(form.action, {method: 'POST', body: new URLSearchParams(body as unknown as Record<string, string>), credentials: 'same-origin',
    headers: {Accept: 'application/json', 'X-CSRFToken': String(body.get('csrfmiddlewaretoken') ?? '')}});
  const payload = await response.json().catch(() => null);
  if (!payload || typeof payload.text !== 'string') throw new Error('The decision could not be confirmed. Reload to see whether it was applied.');
  return {ok: payload.ok === true, text: payload.text, network: payload.network ?? null};
}
function EgressRequestCard({item, data, csrf, onDecided}: {item: EgressRequest; data: NetworkSnapshot; csrf: string;
  onDecided: (id: string, destination: string, answer: DecisionAnswer) => void}) {
  const [team, setTeam] = useState(item.team ?? (item.candidate_teams.length === 1 ? item.candidate_teams[0].id : ''));
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState('');
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true); setFailure('');
    try {
      const answer = await postDecision(event.currentTarget, (event.nativeEvent as SubmitEvent).submitter);
      if (!answer.ok) setFailure(answer.text);
      onDecided(item.id, item.destination, answer);
    } catch (error) {setFailure(error instanceof Error ? error.message : 'The decision could not be confirmed.');}
    finally {setBusy(false);}
  };
  const chooser = item.candidate_teams.length > 1;
  const groupName = (id: string | null) => item.candidate_teams.find(candidate => candidate.id === id)?.name ?? id ?? '';
  const refused = item.ceiling_refusal !== null;
  const canApprove = !refused && item.candidate_teams.length > 0 && (!chooser || Boolean(team)) && data.revision !== null;
  const preview = item.grant_preview ? Object.entries(item.grant_preview).map(([field, entries]) =>
    Object.entries(entries).map(([group, values]) => `${field}[${groupName(group)}] += ${values.map(value =>
      typeof value === 'string' ? value : JSON.stringify(value)).join(', ')}`).join('; ')).join('; ') : '';
  const delta: Preview | null = item.delta ? {delta: item.delta, confirm: '', key: item.id} : null;
  const prefix = `egress-${item.id}`;
  return <li className="network-rule-card egress-request" id={prefix}>
    <div className="network-rule-heading"><strong>{item.destination}</strong><span className="muted small">{item.kind === 'hostname' ? 'Hostname · HTTPS 443' : 'IP range · TCP'}</span></div>
    <p className="muted small">Requested by {item.subject.name} · {stamp(new Date(item.created_at))} · expires {new Date(item.expires_at).toLocaleDateString()}</p>
    {item.reason && <p className="egress-reason"><span className="muted small">Reason given by the agent: </span>{item.reason}</p>}
    {item.stale && <p className="muted small" role="status">The network policy changed since this request was made (revision {item.policy_revision}); approval re-checks it against the current revision.</p>}
    {refused && <p className="error" role="alert">This grant is not permitted: {CEILING_LABELS[item.ceiling_refusal as string] ?? item.ceiling_refusal}. Change the company rules first, or reject the request.</p>}
    {!refused && !item.candidate_teams.length && <p className="error" role="alert">The requester no longer belongs to a group this request can grant to.</p>}
    <form method="post" action={data.egress_action} className="egress-decision" onSubmit={submit}>
      <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>
      <input type="hidden" name="request_id" value={item.id}/>
      <input type="hidden" name="network_revision" value={data.revision ?? ''}/>
      {chooser ? <><label htmlFor={`${prefix}-team`}>Group that receives this grant</label>
        <select id={`${prefix}-team`} name="team" required value={team} onChange={event => setTeam(event.target.value)}>
          <option value="">Choose a group</option>{item.candidate_teams.map(candidate => <option key={candidate.id} value={candidate.id}>{candidate.name}</option>)}</select></>
        : <input type="hidden" name="team" value={team}/>}
      {!chooser && team && <p className="muted small">Group: {groupName(team)}</p>}
      {preview && <p className="muted small egress-grant-preview">Grant added on approval: <code>{preview}</code></p>}
      {delta && <DeltaPanel preview={delta} error="" busy={false} idPrefix={prefix}/>}
      {!refused && item.delta_team && item.delta === null && <p className="muted small">The change review is not shown for this request; approval still compares and bounds it.</p>}
      {chooser && item.delta_team && item.delta && item.delta_team !== team && <p className="muted small">The review above is for {groupName(item.delta_team)}; approval compares the chosen group.</p>}
      <label htmlFor={`${prefix}-note`}>Note to the requester (optional)</label>
      <input id={`${prefix}-note`} name="note" maxLength={200} value={note} onChange={event => setNote(event.target.value)}/>
      <div className="network-save">
        <button type="submit" name="decision" value="approve" disabled={!canApprove || busy}>Approve</button>
        <button type="submit" name="decision" value="reject" className="secondary" formNoValidate disabled={busy}>Reject</button>
      </div>
      {failure && <p className="error" role="alert">{failure}</p>}
    </form>
  </li>;
}
function EgressRequests({data, csrf, decided, order, onDecided}: {data: NetworkSnapshot; csrf: string; decided: Decided;
  order: string[]; onDecided: (id: string, destination: string, answer: DecisionAnswer) => void}) {
  const items = data.egress_requests ?? [];
  const byId = new Map(items.map(item => [item.id, item]));
  // A decided request keeps its place as one line; the others stay as they were.
  const rows = order.filter(id => decided[id] || byId.has(id));
  return <section className="egress-requests" aria-labelledby="egress-requests-title">
    <h3 id="egress-requests-title">Access requests · {items.length}</h3>
    <p className="muted small">Agents ask for destinations they were denied. Approving adds the destination to the chosen group’s allow rules as a new revision, within the company deny rules; running computers pick it up within a few minutes.</p>
    {!items.length && <p className="muted small">No pending requests.</p>}
    <ul id="egress-requests" className="network-rule-list">{rows.map(id => decided[id] && !byId.has(id)
      ? <li key={id} className="network-rule-card egress-request decided" id={`egress-${id}`}><p role={decided[id].ok ? 'status' : 'alert'}><strong>{decided[id].destination}</strong> · {decided[id].text}</p></li>
      : <EgressRequestCard key={id} item={byId.get(id)!} data={data} csrf={csrf} onDecided={onDecided}/>)}</ul>
  </section>;
}
export function mountNetwork(root: HTMLElement, data: NetworkSnapshot, csrf: string) {
  const view = createRoot(root); view.render(<Network data={data} csrf={csrf}/>);
  return {clear() {view.render(null);}};
}
