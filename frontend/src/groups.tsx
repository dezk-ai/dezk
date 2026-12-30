import {createRoot} from 'react-dom/client';
import {Fragment, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode} from 'react';
import {DeltaPanel, fetchPreview, type Preview} from './network_delta';
// docs/editions.md (amendment of 2026-11-26): an extension adds settings to the group editor and lines to the Groups tab
// (`groups.section`), and the text of the review and removal notes (`text`).
import {Slot, slotText, useSlot} from './slots';
import {formatRetiringDate} from './model-pill';
import {clearDeferredListenerReady, consumeDeferredEvent, markDeferredListenerReady} from './deferred-events';

type Person = {id: string; name: string; email: string};
type ModelChoice = {key: string; label: string; unavailable?: string;
  lifecycle?: 'active' | 'legacy' | 'retiring' | 'retired'; retires_on?: string; replacement?: string; replacement_label?: string};
type Group = {id: string; name: string; revision: number; subjects: string[]; hostnames: string[]; address_grants?: number; removal_blocked?: string;
  model_revision: number | null; inherit_models: boolean; allowed_models: string[]; default_model: string;
  review_revision: number | null; review: Record<string, string>;
  ssh_revision?: number | null; apps_enabled?: boolean};
export type GroupsSnapshot = {can_manage_models?:boolean;can_manage_security?:boolean;can_manage_network?:boolean;can_manage_members?:boolean;can_manage_sharing?:boolean; action: string; effective_action: string; network_preview: string; network_revision: number | null;
  people: Person[]; model_choices: ModelChoice[]; groups: Group[];
  inbound_apps_enabled?: boolean;
  review_classes: string[]; company_review_revision: number | null; company_review: Record<string, string> | null;
  review_model?: ReviewModel};
type ReviewModelChoice = {id: string; label: string; model: string; name: string; eligible: boolean; reason: string};
type ReviewModel = {revision: number | null; selected: {id: string; label: string; model: string; name: string; warning?: string} | null;
  choices: ReviewModelChoice[]; supported: string[]};
const NO_REVIEW_MODEL: ReviewModel = {revision: null, selected: null, choices: [], supported: []};

const REVIEW_LABELS: Record<string, {title: string; detail: string}> = {
  shell: {title: 'Workspace commands', detail: 'Shell commands an agent runs in the member\'s workspace.'},
  connector: {title: 'Connector actions', detail: 'Reads and writes an agent makes through company connectors.'},
};
const REVIEW_MODES: {value: string; label: string}[] = [
  {value: 'off', label: 'Off'}, {value: 'advisory', label: 'Advisory: record concerns, continue'},
  {value: 'required', label: 'Required: stop unless review passes'}];
const reviewTitle=(key:string)=>REVIEW_LABELS[key]?.title ?? key;

function ReviewModelPicker({data,csrf,model}: {data: GroupsSnapshot; csrf: string; model: ReviewModel}) {
  const initial=model.selected?.id ?? '';
  const [choice,setChoice]=useState(initial);
  const eligible=model.choices.filter(item=>item.eligible);
  const unavailable=model.choices.filter(item=>!item.eligible);
  // One line per reason, naming its endpoints, instead of one line per endpoint.
  const reasons=new Map<string,string[]>();
  for (const item of unavailable) reasons.set(item.reason,[...(reasons.get(item.reason)||[]),item.label]);
  const why=unavailable.length>0&&<details className="muted small review-model-unavailable">
    <summary>Why other endpoints can't be chosen ({unavailable.length})</summary>
    <ul>{[...reasons].map(([reason,labels])=><li key={reason}><span className="review-model-reason">{reason[0].toUpperCase()+reason.slice(1)}:</span> {labels.join(', ')}</li>)}</ul></details>;
  if (!eligible.length&&!model.selected) return <div className="review-model-form">
    <p className="muted small">No endpoint can be the review model yet.</p>{why}</div>;
  return <form method="post" action={data.action} className="review-model-form">
    <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/><input type="hidden" name="review_model_select" value="1"/>
    <input type="hidden" name="review_model_revision" value={model.revision ?? ''}/>
    <label htmlFor="review-model-endpoint">Review model</label>
    <select id="review-model-endpoint" name="review_model_endpoint" value={choice} onChange={event=>setChoice(event.target.value)}>
      <option value="">No review model (automated review off)</option>
      {model.selected&&!model.choices.some(item=>item.id===initial)&&<option value={initial}>{model.selected.name} · endpoint {model.selected.label} (earlier revision)</option>}
      {model.choices.filter(item=>item.eligible||item.id===initial).map(item=><option key={item.id} value={item.id}>{item.name} · endpoint {item.label}</option>)}
    </select>
    {model.selected?.warning&&<p className="muted small" role="alert">{model.selected.warning}</p>}
    {why}
    <button type="submit" disabled={choice===initial}>Save review model</button>{choice!==initial&&<span className="muted small model-unsaved">Not saved yet</span>}
  </form>;
}

function CompanyReview({data,csrf}: {data: GroupsSnapshot; csrf: string}) {
  const model=data.review_model ?? NO_REVIEW_MODEL;
  const initial=Object.fromEntries(data.review_classes.map(key=>[key,data.company_review?.[key] ?? 'required']));
  const [modes,setModes]=useState<Record<string,string>>(initial);
  const changed=data.review_classes.some(key=>modes[key]!==initial[key]);
  const supported=model.supported.length?model.supported.join(', '):'Claude Haiku 4.5';
  return <section className="company-review" aria-labelledby="company-review-title">
    <h3 id="company-review-title">Automated review</h3>
    {model.selected ? <div className="review-model-status">
      <p><strong>Review model: {model.selected.name}</strong>, from the endpoint {model.selected.label}, using the company’s Anthropic API key.</p>
      <p className="muted small">It reviews workspace commands and connector actions in the modes set below. It always reviews browser actions, schedules and delegation in required mode. It sees only the proposed action and the company statement. Its answer is a recommendation the platform checks; it cannot allow what policy denies, and it is not a security boundary.</p>
    </div> : <div className="review-model-status" role="status">
      <p><strong>Automated review is off.</strong> Workspace commands and connector actions are not reviewed.</p>
      <ol className="muted small review-model-steps"><li>On the Models tab, add the company's Anthropic key and an endpoint for {supported}, and test it.</li>
        <li>Choose that endpoint here as the review model.</li></ol>
      <details className="muted small"><summary>More</summary>Browser, schedule and delegation actions are not judged while review is off.</details>
    </div>}
    {data.can_manage_models!==false&&<ReviewModelPicker data={data} csrf={csrf} model={model}/>}
    {model.selected&&data.can_manage_security!==false ? <form method="post" action={data.action}>
      <p className="muted small">This is the company baseline; a group can require review for its members but never turn it off. {slotText('groups.review-note', 'Human approvals and permissions apply either way.')}</p>
      <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/><input type="hidden" name="company_review" value="1"/>
      <input type="hidden" name="review_revision" value={data.company_review_revision ?? ''}/>
      {data.review_classes.map(key=><div className="review-row" key={key}>
        <label htmlFor={`company-review-${key}`}>{reviewTitle(key)}</label>
        <p className="muted small">{REVIEW_LABELS[key]?.detail}</p>
        <select id={`company-review-${key}`} name={`review_${key}`} value={modes[key]} onChange={event=>setModes({...modes,[key]:event.target.value})}>
          {REVIEW_MODES.map(mode=><option key={mode.value} value={mode.value}>{mode.label}</option>)}</select>
      </div>)}
      <button type="submit" disabled={!changed}>Save review settings</button>{changed&&<span className="muted small model-unsaved">Not saved yet</span>}
    </form> : <p className="muted small">Review modes appear here once a review model is chosen. {slotText('groups.review-note', 'Human approvals and permissions apply either way.')}</p>}
  </section>;
}

type Effective = {subject: {id: string; name: string}; dimensions: {name: string; value: unknown}[];
  explanation: unknown; model: {available: boolean; key?: string | null; source?: string; reason?: string};
  review?: {modes: Record<string, string>; sources: Record<string, string[]>}};

/** What a `groups.section` entry adds to the group editor. Its hook takes {group, data} and gives its sections, the
 * hidden fields of its policy, whether the administrator changed it, and whether it shares the group's extra policy
 * revision. Its data holds the fields of a new group. */
export type GroupSection = {changed: boolean; sections: ReactNode; policy: ReactNode; hasPolicy?: boolean};
function useGroupSections(group: Group, data: GroupsSnapshot): GroupSection {
  const parts = useSlot('groups.section').filter(entry => entry.hook).map(entry => ({id: entry.id, ...entry.hook!({group, data}) as GroupSection}));
  return {changed: parts.some(part => part.changed), hasPolicy: parts.some(part => part.hasPolicy),
    sections: parts.map(part => <Fragment key={part.id}>{part.sections}</Fragment>),
    policy: parts.map(part => <Fragment key={part.id}>{part.policy}</Fragment>)};
}
const blank = (): Group => ({...Object.assign({}, ...useSlot('groups.section').map(entry => entry.data ?? {})), id: '', name: '', revision: 0, subjects: [], hostnames: [], model_revision: null, inherit_models: true,
  allowed_models: [], default_model: '', review_revision: null, review: {}, ssh_revision: null});

// One group's settings, or a new group's (``creating``): the same native form,
// which the server saves as a new group when it names no group and revision.
function GroupEditor({group,data,csrf,creating=false,onCancel}: {group: Group; data: GroupsSnapshot; csrf: string; creating?: boolean; onCancel?: () => void}) {
  const canModels=data.can_manage_models!==false;const canSecurity=data.can_manage_security!==false;const canMembers=data.can_manage_members!==false;
  const canSharing=data.can_manage_sharing!==false;
  const [name,setName]=useState(group.name);
  const [members,setMembers]=useState(new Set(group.subjects));
  const [filter,setFilter]=useState('');
  const [hostnames,setHostnames]=useState(group.hostnames.join('\n'));
  const [inherit,setInherit]=useState(group.inherit_models);
  const [allowed,setAllowed]=useState(new Set(group.allowed_models));
  const [defaultModel,setDefaultModel]=useState(group.default_model);
  const modelChanged=inherit!==group.inherit_models||defaultModel!==group.default_model||[...allowed].sort().join()!==[...group.allowed_models].sort().join();
  const initialReview=Object.fromEntries(data.review_classes.map(key=>[key,group.review[key] ?? 'inherit']));
  const [review,setReview]=useState<Record<string,string>>(initialReview);
  const extended=useGroupSections(group,data);
  const [appsEnabled,setAppsEnabled]=useState(!!group.apps_enabled);
  const [removing,setRemoving]=useState(false);
  // A removed group applies its network grants and audiences to no one, so the server refuses removal until they move.
  const grantBlock=group.removal_blocked||'';
  const changed=data.review_classes.some(key=>review[key]!==initialReview[key]) || name!==group.name || hostnames!==group.hostnames.join('\n') || inherit!==group.inherit_models ||
    defaultModel!==group.default_model || [...members].sort().join()!==[...group.subjects].sort().join() ||
    [...allowed].sort().join()!==[...group.allowed_models].sort().join() ||
    extended.changed ||
    (!!data.inbound_apps_enabled&&appsEnabled!==!!group.apps_enabled);
  const toggle=(set:Set<string>,value:string,on:boolean)=>{const next=new Set(set);on?next.add(value):next.delete(value);return next;};
  // A hostname change is reviewed before it is saved (ADR 0120): the first
  // submit posts the form to the preview URL and shows the delta; "Confirm
  // save" submits the same form with the preview's confirmation token.
  const form=useRef<HTMLFormElement>(null);
  const [preview,setPreview]=useState<Preview|null>(null);
  const [previewError,setPreviewError]=useState('');
  const [reviewing,setReviewing]=useState(false);
  const confirming=useRef(false);
  const networkChanged=data.network_revision!==null && hostnames.split('\n').map(h=>h.trim()).filter(Boolean).sort().join('\n')!==[...group.hostnames].sort().join('\n');
  const key=JSON.stringify([hostnames,[...members].sort()]);
  const current=preview&&preview.key===key?preview:null;
  const reviewChange=async()=>{
    if(!form.current)return;
    setReviewing(true);setPreviewError('');
    try{setPreview(await fetchPreview(data.network_preview,form.current,key));}
    catch(error){setPreview(null);setPreviewError(error instanceof Error?error.message:'The change could not be reviewed.');}
    finally{setReviewing(false);}
  };
  const [saving,setSaving]=useState(false);
  const confirm=()=>{confirming.current=true;form.current?.requestSubmit();};
  const submit=(event:FormEvent)=>{
    if(saving){event.preventDefault();return;}
    if(networkChanged && !(confirming.current && current)){event.preventDefault();void reviewChange();}
    else setSaving(true);
    confirming.current=false;
  };
  const query=filter.trim().toLowerCase();
  const shown=data.people.filter(person=>!query||(person.name+' '+person.email).toLowerCase().includes(query));
  const shownSet=new Set(shown);
  const id=creating?'new':group.id;
  return <section className="group-card" id={`group-${id}`} aria-labelledby={`group-title-${id}`}>
    <header className="group-card-head"><div><h3 id={`group-title-${id}`}>{creating?'New group':group.name}</h3>
      <p className="muted small">{members.size} {members.size===1?'member':'members'}</p></div></header>
    <form method="post" action={data.action} ref={form} onSubmit={submit}>
      <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>
      {current && networkChanged && <input type="hidden" name="confirm" value={current.confirm}/>}
      {!creating&&<><input type="hidden" name="group" value={group.id}/><input type="hidden" name="revision" value={group.revision}/></>}
      {canModels&&(creating||modelChanged)&&<><input type="hidden" name="model_policy" value="1"/><input type="hidden" name="model_revision" value={group.model_revision ?? ''}/></>}
      {canSecurity&&data.review_model?.selected&&<><input type="hidden" name="review_policy" value="1"/><input type="hidden" name="review_revision" value={group.review_revision ?? ''}/></>}
      {canSecurity&&extended.policy}
      {canSecurity&&(extended.hasPolicy||data.inbound_apps_enabled)&&<><input type="hidden" name="ssh_policy" value="1"/><input type="hidden" name="ssh_revision" value={group.ssh_revision ?? ''}/></>}
      {!canSecurity&&canSharing&&data.inbound_apps_enabled&&<><input type="hidden" name="apps_policy" value="1"/><input type="hidden" name="ssh_revision" value={group.ssh_revision??''}/></>}
      <section className="group-section"><label htmlFor={`group-name-${id}`}>Group name</label><input id={`group-name-${id}`} name="name" required maxLength={200} value={name} autoFocus={creating} placeholder="Engineering" onChange={event=>setName(event.target.value)}/></section>
      {!canMembers&&group.subjects.map(subject=><input type="hidden" key={subject} name="subjects" value={subject}/>)}
      {!canMembers&&<p className="muted small">A Security administrator manages group membership because it changes access and restrictions.</p>}
      <fieldset className="group-section" disabled={!canMembers}><legend>Members · {members.size} selected</legend>
        <p className="muted small">A person can belong to several groups. Their settings combine: hostnames from every group are allowed, models narrow to those every group allows, and review uses the strictest setting. Company restrictions always apply.</p>
        {data.people.length>8&&<input className="group-member-filter" type="search" aria-label="Find people" placeholder="Find people" value={filter} onChange={event=>setFilter(event.target.value)}/>}
        <div className="group-choices">
        {data.people.map(person=><label className="check" key={person.id} hidden={!shownSet.has(person)}><input type="checkbox" name="subjects" value={person.id} checked={members.has(person.id)} onChange={event=>setMembers(toggle(members,person.id,event.target.checked))}/><span>{person.name}{person.email && person.email!==person.name ? <small>{person.email}</small> : null}</span></label>)}
      </div>{!shown.length&&<p className="muted small">No one matches.</p>}</fieldset>
      {data.can_manage_network!==false&&data.network_revision!==null && <fieldset className="group-section"><legend>Network hostnames</legend><input type="hidden" name="network_revision" value={data.network_revision}/><p className="muted small">Extra hostnames this group’s members may reach, one per line. Company deny rules still apply. IP rules are set on the Network tab.</p><label htmlFor={`group-hostnames-${id}`}>Allowed hostnames</label><textarea id={`group-hostnames-${id}`} name="hostnames" rows={4} value={hostnames} placeholder="gitlab.example.com" onChange={event=>setHostnames(event.target.value)}/></fieldset>}
      <fieldset className="group-section" disabled={!canModels}><legend>Models</legend><label className="check"><input type="checkbox" name="inherit_models" checked={inherit} onChange={event=>{const next=event.target.checked;setInherit(next);if(!next&&defaultModel&&!allowed.has(defaultModel))setDefaultModel('');}}/> Inherit the company model catalog</label>
        <p className="muted small">With inheritance, members can choose any company model for each agent. To limit the choice, turn off inheritance and select the allowed models. Other groups can restrict this list further. Selecting none disables model use.</p>
        {/* GUI sweep: a model this deployment does not serve is marked, and can only be removed. */}
        <div className="group-choices">{data.model_choices.filter(choice => allowed.has(choice.key) || (!choice.lifecycle || choice.lifecycle === 'active')).map(choice=>{
          const nonActive = choice.lifecycle === 'legacy' || choice.lifecycle === 'retiring' || choice.lifecycle === 'retired';
          const tag = choice.lifecycle === 'retiring' ? (choice.retires_on ? `retiring ${formatRetiringDate(choice.retires_on)}` : 'retiring') : choice.lifecycle === 'legacy' ? 'legacy' : choice.lifecycle === 'retired' ? 'retired' : '';
          const note = choice.unavailable || tag;
          const lockedOut = (!!choice.unavailable || nonActive) && !allowed.has(choice.key);
          return <label className={'check'+(note?' unavailable':'')} key={choice.key} title={note||undefined}><input type="checkbox" name="allowed_models" value={choice.key} disabled={inherit||lockedOut} checked={!inherit&&allowed.has(choice.key)} onChange={event=>{setAllowed(toggle(allowed,choice.key,event.target.checked));if(!event.target.checked&&defaultModel===choice.key)setDefaultModel('');}}/> {choice.label}{note&&<span className="muted small"> · {note.toLowerCase()}</span>}</label>;
        })}</div>
        <label htmlFor={`group-default-${id}`}>Default model</label><select id={`group-default-${id}`} name="default_model" value={defaultModel} onChange={event=>setDefaultModel(event.target.value)}><option value="">Inherit company default</option>{data.model_choices.filter(choice=>(inherit||allowed.has(choice.key))&&(choice.key===defaultModel||!choice.lifecycle||choice.lifecycle==='active')).map(choice=>{
          const nonActive = choice.lifecycle === 'legacy' || choice.lifecycle === 'retiring' || choice.lifecycle === 'retired';
          const tag = choice.lifecycle === 'retiring' ? (choice.retires_on ? ` (retiring ${formatRetiringDate(choice.retires_on)})` : ' (retiring)') : choice.lifecycle === 'legacy' ? ' (legacy)' : choice.lifecycle === 'retired' ? ' (retired)' : '';
          return <option key={choice.key} value={choice.key} disabled={(!!choice.unavailable||nonActive)&&choice.key!==defaultModel}>{choice.label}{tag}{choice.unavailable?' — not served here':''}</option>;
        })}</select>
      </fieldset>
      <fieldset className="group-section" disabled={!canSecurity}><legend>Automated review</legend>{!data.review_model?.selected ? <p className="muted small">Automated review is not active because no review model is selected. Choose one in the company’s <a href="#company-review-title" onClick={event=>{event.preventDefault();document.getElementById('company-review-title')?.scrollIntoView({block:'start'});}}>Automated review</a> section after the groups, then set group review here.</p> : <><p className="muted small">A group can only make review stricter than the company baseline. A member in several groups gets the strictest setting.</p>
        {data.review_classes.map(key=><div className="review-row" key={key}><label htmlFor={`group-review-${key}-${id}`}>{reviewTitle(key)}</label>
          <select id={`group-review-${key}-${id}`} name={`review_${key}`} value={review[key]} onChange={event=>setReview({...review,[key]:event.target.value})}>
            <option value="inherit">Company baseline</option>{REVIEW_MODES.filter(mode=>mode.value!=='off').map(mode=><option key={mode.value} value={mode.value}>{mode.label}</option>)}</select></div>)}</>}
      </fieldset>
      {extended.sections}
      {canSharing&&data.inbound_apps_enabled&&<fieldset className="group-section"><legend>Inbound apps</legend>
        <p className="muted small">Lets a member share an app their agent built, on one port of their workspace, at a public link. The member approves each app and the command that starts it. Anyone with the link can reach the app.</p>
        <label className="check"><input type="checkbox" name="apps_enabled" checked={appsEnabled} onChange={event=>setAppsEnabled(event.target.checked)}/> Share apps that agents build at public links</label>
      </fieldset>}
      {networkChanged && <DeltaPanel preview={current} error={previewError} busy={reviewing} onConfirm={confirm} idPrefix={`group-${id}`}/>}
      <div className="group-actions"><button type="submit" disabled={(!creating&&!changed)||!name.trim()||reviewing||saving}>{networkChanged?(current?'Review again':'Review and save'):creating?'Create group':'Save group'}</button>
        {creating&&<button type="button" className="secondary" onClick={onCancel}>Cancel</button>}
        {!creating&&changed&&<span className="muted small model-unsaved">Not saved yet</span>}</div>
    </form>
    {!creating&&canSecurity&&(removing ? <section className="group-remove-confirm" role="region" aria-labelledby={`group-remove-title-${id}`}>
      <h4 id={`group-remove-title-${id}`}>Remove {group.name}?</h4>
      {grantBlock ? <p role="alert">{grantBlock}</p> : <p>{slotText('groups.removal-end', 'Its access ends for {members} when the updated policy applies.')
        .replace('{members}', `${group.subjects.length} ${group.subjects.length===1?'member':'members'}`)}</p>}
      <div className="group-actions">{!grantBlock&&<form method="post" action={data.action}>
        <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/><input type="hidden" name="remove_group" value={group.id}/>
        <input type="hidden" name="revision" value={group.revision}/><button type="submit" className="danger">Confirm removal</button>
      </form>}<button type="button" className="secondary" autoFocus onClick={()=>setRemoving(false)}>Cancel</button></div>
    </section> : <button type="button" className="secondary danger" onClick={()=>setRemoving(true)}>Remove group</button>)}
  </section>;
}

// Plain labels only where the policy name is unambiguous; others keep their own name.
const DIMENSION_LABELS: Record<string, string> = {browser: 'Browser tools', destinations: 'Network destinations', operations: 'Allowed operations'};
function plain(value: unknown): string {
  if (value === null || value === undefined) return 'Not set';
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (Array.isArray(value)) return value.length ? value.map(plain).join(', ') : 'None';
  if (typeof value === 'object') return Object.entries(value as Record<string, unknown>).map(([key, item]) => `${key.replace(/_/g, ' ')}: ${plain(item)}`).join('; ');
  return String(value);
}
const dimensionLabel=(name:string)=>DIMENSION_LABELS[name] ?? name.charAt(0).toUpperCase()+name.slice(1).replace(/[_.]/g,' ');

function EffectiveSettings({data}: {data: GroupsSnapshot}) {
  const [subject,setSubject]=useState('');
  const [result,setResult]=useState<Effective|null>(null);
  const [error,setError]=useState('');
  const [loading,setLoading]=useState(false);
  async function load(value:string){setSubject(value);setResult(null);setError('');if(!value)return;setLoading(true);
    try{const url=new URL(data.effective_action,location.href);url.searchParams.set('format','json');url.searchParams.set('subject',value);
      const response=await fetch(url,{credentials:'same-origin',headers:{Accept:'application/json'}});const body=await response.json();
      if(!response.ok||body.error)throw new Error(body.error||'Effective settings could not be loaded.');setResult(body);
    }catch(reason){setError(reason instanceof Error?reason.message:'Effective settings could not be loaded.');}finally{setLoading(false);}}
  return <section className="effective-settings"><h3>Effective settings</h3><p className="muted small">What one member is allowed, combining all their groups. Changes reach their computer within a few minutes.</p>
    <label htmlFor="effective-member">Member</label><select id="effective-member" value={subject} onChange={event=>load(event.target.value)}><option value="">Choose a member</option>{data.people.map(person=><option key={person.id} value={person.id}>{person.name}</option>)}</select>
    {loading&&<p role="status">Loading effective settings…</p>}{error&&<p className="error" role="alert">{error}</p>}
    {result&&<div className="effective-result"><h4>{result.subject.name}</h4><dl>{result.dimensions.map(row=><div key={row.name}><dt>{dimensionLabel(row.name)}</dt><dd>{plain(row.value)}</dd></div>)}</dl><h4>Model</h4><p>{result.model.available ? `${result.model.key} · ${result.model.source}` : result.model.reason}</p>{result.review&&<><h4>Automated review</h4><dl>{Object.entries(result.review.modes).map(([key,mode])=><div key={key}><dt>{reviewTitle(key)}</dt><dd>{mode} · {result.review!.sources[key].join(', ')}</dd></div>)}</dl></>}<details><summary>Policy sources and restrictions</summary><pre>{JSON.stringify(result.explanation,null,2)}</pre><p className="muted small">Raw values</p><pre>{JSON.stringify(Object.fromEntries(result.dimensions.map(row=>[row.name,row.value])),null,2)}</pre></details></div>}
  </section>;
}

const SELECTED='ap.admin.group';
export function Groups({data,csrf}: {data:GroupsSnapshot;csrf:string}) {
  const sorted=useMemo(()=>[...data.groups].sort((a,b)=>a.name.localeCompare(b.name)),[data.groups]);
  // The chosen group survives the save's page reload in this tab only.
  const [selected,setSelected]=useState<string>(()=>{let saved='';try{saved=sessionStorage.getItem(SELECTED)||'';}catch(_){saved='';}
    return sorted.some(group=>group.id===saved)?saved:sorted[0]?.id||'';});
  const [creating,setCreating]=useState(!sorted.length);
  const choose=(id:string)=>{setCreating(false);setSelected(id);try{sessionStorage.setItem(SELECTED,id);}catch(_){}};
  const current=sorted.find(group=>group.id===selected);
  // A Security switch changes which group settings exist; this tab's data is from page load.
  const [stale,setStale]=useState(false);
  useEffect(()=>{const changed=()=>setStale(true);window.addEventListener('company-policy-changed',changed);
    markDeferredListenerReady('company-policy-changed');
    if(consumeDeferredEvent('company-policy-changed').fired)changed();
    return ()=>{window.removeEventListener('company-policy-changed',changed);clearDeferredListenerReady('company-policy-changed');};},[]);
  return <div className="groups-view">{stale&&<p className="notice" role="status">Security settings changed. <button type="button" className="secondary" onClick={()=>window.location.reload()}>Reload groups</button></p>}<p className="muted">Groups set shared model, network and review settings for their members. Personal credentials remain personal.</p>
    <Slot name="groups.section" props={{data}}/>
    <div className="groups-layout">
      <nav className="groups-list" aria-labelledby="groups-list-title">
        <div className="groups-list-head"><h3 id="groups-list-title">Groups · {sorted.length}</h3>
          <button id="new-group" type="button" className="secondary" aria-pressed={creating} onClick={()=>setCreating(true)}>+ New group</button></div>
        {sorted.length ? <ul>{sorted.map(group=><li key={group.id}><button type="button" className={'group-item'+(!creating&&group.id===selected?' active':'')}
          aria-current={!creating&&group.id===selected?'true':undefined} onClick={()=>choose(group.id)}>
          <span className="group-item-name">{group.name}</span><small>{group.subjects.length} {group.subjects.length===1?'member':'members'}</small></button></li>)}</ul>
          : <p className="muted small">No groups yet.</p>}
      </nav>
      <div className="groups-detail">
        {creating ? <GroupEditor key="new" group={blank()} data={data} csrf={csrf} creating onCancel={sorted.length?()=>setCreating(false):undefined}/>
          : current ? <GroupEditor key={current.id} group={current} data={data} csrf={csrf}/>
          : <p className="muted">Choose a group, or create one.</p>}
      </div>
    </div>
    <CompanyReview data={data} csrf={csrf}/>
    <EffectiveSettings data={data}/>
  </div>;
}

export function mountGroups(container:HTMLElement,data:GroupsSnapshot,csrf:string){const root=createRoot(container);root.render(<Groups data={data} csrf={csrf}/>);return{clear(){root.unmount();}};}
