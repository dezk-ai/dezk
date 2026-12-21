// docs/editions.md (amendment of 2026-11-26): an extension adds providers, rows and forms to Connections through the slots
// `connections.provider` and `connections.section` (slots.tsx). The open edition's providers are MCP servers with a
// pasted token or no credential.
import {ConnectorRow, type Status} from './connector-row';
import {Form, InPlace, NameInput} from './connection-form';
import {slotText, useSlot, type SlotName} from './slots';
import {plural} from './text';
import {createRoot} from 'react-dom/client';
import {Fragment,useId,useRef,useState,type ReactNode} from 'react';

export type Grant = {id: string; label: string; name: string; account: string; status: string; offered: boolean;
  rename: string; revoke: string};
export type Provider = {id: string; name: string; kind: string; enabled: boolean;
  origin: string; operations: string[]; personal: boolean; connect: string | null; grants: Grant[];
  revision?:number;unavailable_reason?:string;connect_unavailable_reason?:string};
/** An earlier connection. An extension's server may add its own fields. */
export type HistoryRow = {provider: string; account: string; status: string; hint?: string; at: string};
export type Snapshot = {member?:string|null;refresh?:string;selected: boolean; slots: {used: number; bound: number} | null; providers: Provider[];
  history: HistoryRow[];
  mcp_budget?: {bytes: number; tools: number; limit_bytes: number; limit_tools: number} | null};
type Group='attention'|'accounts'|'servers';
/** The props of the row of one provider. */
export type ProviderProps = {provider: Provider; snapshot: Snapshot; csrf: string; onConnected: (data: unknown) => void};
/** What an extension adds to Connections: the `data` of an entry of the slot `connections.provider`. An entry with `owns`
 * renders the rows of the providers that it owns. */
export type ConnectionsProvider = {
  owns?: (provider: Provider) => boolean;
  group?: (provider: Provider) => 'accounts' | 'servers';
  status?: (provider: Provider) => Status;
  action?: (props: ProviderProps) => ReactNode;
  render?: (props: ProviderProps) => ReactNode;
  /** The status words of an earlier connection, from the extension's own fields of the row. */
  history?: (row: HistoryRow & Record<string, unknown>) => string;
  /** The group of the row that the hook of the entry adds, when the row is not in the Accounts group of the page. */
  rowGroup?: RowGroup;
};
/** A group of rows that an extension adds to Connections, after the groups of the page. Its rows open only when the page
 * has no row of its own. */
export type RowGroup = {id: string; title: string};
/** A row that an extension adds to Connections: the `hook` of an entry of the slot `connections.provider`. It takes the
 * page's snapshot, member, CSRF token and list id, and gives null when it has no row. The row is in the Accounts group,
 * or in the group that the data of its entry gives (`rowGroup`). A row that stays mounted while it has nothing to show
 * is `absent`: a group whose rows are all absent has no title. */
export type ConnectionsRow = (only: boolean) => {key: string; status: Status; node: (status: Status) => ReactNode; absent?: boolean};
export type ConnectionsRowProps = {snapshot: Snapshot & Record<string, unknown>; member: string | null | undefined; csrf: string; list: string};
// The offered slot entries do not change after the page renders, so each read gives the same list.
const extensions = () => useSlot('connections.provider').flatMap(entry => entry.data ? [entry.data as ConnectionsProvider] : []);
/** The extension that owns a provider; the open edition has none. */
const ownerOf = (provider: Provider) => extensions().find(extension => extension.owns?.(provider));
/** The data of a `connections.section` entry with the place `token`: whether it takes the connection of a provider in
 * place of the pasted token form. */
export type TokenPart = {place: 'token'; takes: (provider: Provider) => boolean};
const tokenParts = () => useSlot('connections.section').map(entry => entry.data as TokenPart | undefined)
  .filter((part): part is TokenPart => part?.place === 'token');
/** The entries of a slot that an extension places at `place` (`data.place`), rendered with `props`. */
export const placed = (slot: SlotName, place: string, props: unknown) => useSlot(slot)
  .filter(entry => (entry.data as {place?: string} | undefined)?.place === place)
  .map(entry => <Fragment key={entry.id}>{entry.render?.(props)}</Fragment>);
function Connection({grant, provider, csrf}: {grant: Grant; provider: Provider; csrf: string}) {
  const state = !provider.enabled ? 'Access paused' : 'connected';
  return <li className="connection" data-grant-status={grant.status} data-grant={grant.id} data-label={grant.name} data-offered={String(grant.offered)}>
    <span className={'connection-dot'+(!provider.enabled?' withheld':'')} aria-hidden="true"/>
    <span className="connection-name"><strong>{grant.name}</strong><span className="connection-account">{grant.account}</span>
      <span className="connection-state">{state}</span></span>
    <details className="connection-menu"><summary aria-label={`Actions for ${grant.name}`}>⋯</summary><div className="connection-actions">
      <Form action={grant.rename} csrf={csrf} className="connection-rename"><NameInput value={grant.label} placeholder={grant.name}/><button className="secondary">Rename</button></Form>
      <RevokeConnection grant={grant} provider={provider} csrf={csrf}/>
    </div></details>
    </li>;
}
export function RevokeConnection({grant, provider, csrf}: {grant: Grant; provider: Provider; csrf: string}) {
  // Revoking ends every bot's use of this account at once; ask first, naming it.
  const [confirming, setConfirming] = useState(false);
  if (!confirming) return <button type="button" className="secondary danger" onClick={() => setConfirming(true)}>Revoke</button>;
  return <div className="connection-revoke-confirm" role="group" aria-label={`Revoke ${grant.name}`}>
    <p><strong>Revoke {grant.name}{grant.account ? ` (${grant.account})` : ''}?</strong></p>
    <p className="muted small">Agents lose access to this {provider.name} account at once, including scheduled routines. {slotText('connections.reconnect-note', 'To use it again, connect it again.')}</p>
    <Form action={grant.revoke} csrf={csrf}>
      <button type="button" className="secondary" onClick={() => setConfirming(false)}>Cancel</button>
      {' '}<button className="danger">Revoke {grant.name}</button>
    </Form>
  </div>;
}
/** The pasted token form of a personal MCP server. */
export function ConnectForm({provider, snapshot, csrf, onConnected}: {provider: Provider; snapshot: Snapshot; csrf: string;onConnected:(data:unknown)=>void}) {
  // The form posts in place: the token stays out of React state, and the form shows the server's validation notices.
  const [expanded, setExpanded] = useState(false);
  const [connected, setConnected] = useState(false);
  if(!provider.personal)return null;
  if(!provider.connect)return provider.connect_unavailable_reason?<p role="status">{provider.connect_unavailable_reason}</p>:null;
  const label=provider.grants.length?'Add another account':'Connect account';
  return <div className="connection-add">
    {connected&&<p role="status">Account connected.</p>}
    {!expanded?<button type="button" className={provider.grants.length?'secondary':''} onClick={()=>{setConnected(false);setExpanded(true);}}>{label}</button>:<>
      <h4>{provider.grants.length?'Add or replace an account':'Connect account'}</h4>
      {tokenParts().some(part=>part.takes(provider))
        ? placed('connections.section','token',{label:provider.id,revision:provider.revision,action:provider.connect,csrf,selected:snapshot.selected,
          onDismiss:()=>setExpanded(false),onConnected:(data:unknown)=>{setExpanded(false);setConnected(true);onConnected(data);},replacements:provider.grants})
        : <><Form action={provider.connect} csrf={csrf} id={`mcp-connect-${provider.id}`} className="mcp-connect" done={answer=>{if(answer.ok)setExpanded(false);}}>
          <label>Server token<input name="token" type="password" autoComplete="off" minLength={8} maxLength={4096} required aria-label={`${provider.name} token`}/></label>
          <label>Account name <NameInput/></label>
          {provider.grants.length>0&&<label>Account to replace<select name="reconnect" defaultValue=""><option value="">None — add another account</option>{provider.grants.map(g=><option key={g.id} value={g.id}>{g.name} ({g.account})</option>)}</select></label>}
          <button disabled={!snapshot.selected}>Connect account</button>{' '}<button type="button" className="secondary" onClick={()=>setExpanded(false)}>Cancel</button>
        </Form><p className="muted small">The host keeps your token outside the computer, so agents do not get it.</p></>}
    </>}
  </div>;
}
const GROUPS:[Group,string][]=[['attention','Needs attention'],['accounts','Accounts'],['servers','Tool servers']];
/** The status of the row of an MCP server. */
export function serverStatus(provider:Provider):Status{
  if(!provider.enabled)return {text:'Not available',tone:'off'};
  const tools=provider.operations.length?plural(provider.operations.length,'tool'):'';
  if(!provider.personal)return {text:tools||'Available',tone:'ok'};
  return provider.grants.length?{text:[provider.grants.map(grant=>grant.name).join(', '),tools].filter(Boolean).join(' · '),tone:'ok'}
    :{text:['Not connected',tools].filter(Boolean).join(' · '),tone:'off'};
}
function Server({provider,snapshot,csrf,onConnected}:ProviderProps){
  const [notice,setNotice]=useState<{text:string;error:boolean}|null>(null);const shown=useRef<HTMLParagraphElement>(null);
  // A revoked row takes its focused button away; the result then takes the focus.
  const tell=(text:string,error:boolean)=>{setNotice({text,error});requestAnimationFrame(()=>{
    const active=document.activeElement;if(!active||active===document.body||!active.isConnected)shown.current?.focus();});};
  const place=useRef({apply:onConnected,tell});place.current.apply=onConnected;place.current.tell=tell;
  const tools=<>{provider.enabled && provider.operations.length>0 && <details className="connection-tools"><summary className="muted small">Show {provider.operations.length} tool{provider.operations.length===1?'':'s'}</summary><ul className="connection-tool-list" aria-label={`${provider.name} tools`}>{provider.operations.map(operation=><li key={operation} className="chip">{operation.replace(/_/g,' ')}</li>)}</ul></details>}</>;
  return <InPlace.Provider value={place.current}>{!provider.enabled && <p role="status" className="muted">{provider.unavailable_reason||'Not available for this company right now: an administrator must configure or enable it. Your connections are kept.'}</p>}
      {provider.enabled && <p className="muted small">MCP server at <code>{provider.origin}</code> · {provider.operations.length ? `${provider.operations.length} tool${provider.operations.length===1?'':'s'} enabled` : 'no tool enabled yet'}.</p>}
      {provider.personal ? <><ul className="connections" id={`mcp-grants-${provider.id}`}>
        {provider.grants.map(g=><Connection key={g.id} grant={g} provider={provider} csrf={csrf}/>)}</ul>
        <p ref={shown} tabIndex={-1} role="status" className={'connection-notice'+(notice?.error?' error':'')} hidden={!notice}>{notice?.text}</p>{tools}<ConnectForm provider={provider} snapshot={snapshot} csrf={csrf} onConnected={onConnected}/></>:
        <><p className="muted small">No personal credential is required for this connector.</p>{tools}</>}</InPlace.Provider>;
}
function Connections({snapshot, csrf, onConnected}: {snapshot: Snapshot; csrf: string;onConnected:(data:unknown)=>void}) {
  const slots=snapshot.slots;const slotOver=!!slots&&slots.used>slots.bound;
  const budget=snapshot.mcp_budget;const budgetOver=!!budget&&(budget.tools>budget.limit_tools||budget.bytes>budget.limit_bytes);
  const slotNotice=slots?<p id="connection-slots" className={'muted small'+(slotOver?' connection-slots-over':'')}>
    {slotOver?slotText('connections.slots-over', "You offer agents more connected tools ({used}) than an agent can use ({bound}). Revoke some, or your agents won't start.").replace('{used}', String(slots.used)).replace('{bound}', String(slots.bound)):`Agents can use ${slots.used} of ${slots.bound} connected tools.`}</p>:null;
  const budgetNotice=budget&&budget.tools>0?<p id="mcp-member-budget" className={'muted small'+(budgetOver?' connection-slots-over':'')}>
    {budgetOver?`Your agents can carry up to ${budget.tools} MCP tools (${(budget.bytes/1024).toFixed(1)} KB), past the ${budget.limit_tools} tools and ${(budget.limit_bytes/1024).toFixed(0)} KB a turn holds: an agent that uses them all has the rest dropped at turn time. Narrow the agent's tools, disconnect a server, or ask an administrator to enable fewer.`
    :`Your agents carry up to ${budget.tools} of ${budget.limit_tools} MCP tools (${(budget.bytes/1024).toFixed(1)} of ${(budget.limit_bytes/1024).toFixed(0)} KB); an agent whose tools you narrowed carries fewer.`}</p>:null;
  const list=useId();
  // The status words of an earlier connection: an extension's, from its own fields of the row, or the row's status.
  const historyStatus=(row:HistoryRow)=>extensions().find(extension=>extension.history)?.history?.(row as HistoryRow&Record<string,unknown>)??row.status;
  // An extension's rows (a hook of the slot connections.provider); the open edition has none.
  const added=useSlot('connections.provider').flatMap(entry=>{
    const row=entry.hook?.({snapshot,member:snapshot.member,csrf,list} satisfies ConnectionsRowProps) as ConnectionsRow|null|undefined;
    return row?[{row,group:(entry.data as ConnectionsProvider|undefined)?.rowGroup}]:[];});
  const extraRows=added.flatMap(({row,group})=>group?[]:[row]);
  // The rows of an extension's own groups, after the rows of the page.
  const ownRows=added.flatMap(({row,group})=>group?[{row,group}]:[]);
  const only=snapshot.providers.length+extraRows.length===1;
  const rows:{key:string;group:string;status:Status;node:(status:Status)=>ReactNode;absent?:boolean}[]=[
    ...extraRows.map(row=>({...row(only),group:'accounts'})),
    ...snapshot.providers.map(provider=>{const owner=ownerOf(provider);const props={provider,snapshot,csrf,onConnected};
      return {key:provider.id,group:(owner?.group?.(provider)??'servers') as Group,status:owner?.status?owner.status(provider):serverStatus(provider),node:(status:Status)=>
      <ConnectorRow list={list} key={provider.id} name={provider.name} glyph={provider.name.trim().charAt(0).toUpperCase()} label={provider.name} status={status} open={only}
        action={owner?.action?.(props)}>
        {owner?.render?owner.render(props):<Server {...props}/>}</ConnectorRow>};}),
    ...ownRows.map(({row,group})=>({...row(!snapshot.providers.length&&!extraRows.length),group:group.id})),
  ];
  const groups=[...GROUPS,...ownRows.map(({group})=>[group.id,group.title] as [string,string])].filter(([id],at,all)=>all.findIndex(other=>other[0]===id)===at);
  // One list: React moves a keyed row to its new group, so a row that needs attention keeps its open forms.
  return <div className="connector-list">
    {slots&&!slotOver&&<p className="connector-count muted small num" key="count">Agents use {slots.used} of {slots.bound} connected tools</p>}
    {(slotOver||budgetOver)&&<section key="limits" aria-label="Connected account limits"><h3>Connected accounts and servers</h3>{slotOver&&slotNotice}{budgetOver&&budgetNotice}</section>}
    {groups.flatMap(([group,title])=>{const members=rows.filter(row=>(row.status.tone==='warn'?'attention':row.group)===group);
      return [...members.some(row=>!row.absent)?[<h3 key={'group-'+group} className="eyebrow connector-group" data-group={group}>{title}</h3>]:[],...members.map(row=>row.node(row.status))];})}
    {snapshot.history.length>0 && <details key="history" className="history"><summary>{snapshot.history.length} earlier connections</summary><ul id="connector-history">{snapshot.history.map((g,i)=><li key={i}>{g.provider}{g.account?` for ${g.account}`:''}: {historyStatus(g)} · {new Date(g.at).toLocaleString()}{g.hint&&<span className="muted small connection-history-hint"> {g.hint}</span>}</li>)}</ul></details>}
  </div>;
}
export function mountConnections(container: HTMLElement, snapshot: Snapshot, csrf: string) {
  const root=createRoot(container);let active=true,version=0;
  let controller:AbortController|null=null, error='';
  const show=()=>{if(active)root.render(<>{error&&<p role="alert">{error} <button type="button" onClick={()=>void refresh()}>Try again</button></p>}<Connections key={version} snapshot={snapshot} csrf={csrf} onConnected={data=>{
    const next=(data as {connections?: Snapshot} | null | undefined)?.connections;
    if(Array.isArray(next?.providers)){controller?.abort();controller=null;snapshot=next;show();}
  }}/></>);};
  const render=()=>{controller?.abort();controller=null;error='';++version;show();};
  const refresh=async()=>{
    if(!active||!snapshot.refresh)return;
    controller?.abort();const request=new AbortController();controller=request;
    try{
      const response=await fetch(snapshot.refresh,{credentials:'same-origin',signal:request.signal,headers:{Accept:'application/json'}});
      if(!response.ok)throw new Error('Connections could not be refreshed.');
      const value=await response.json();
      if(value?.member!==snapshot.member||!Array.isArray(value?.providers))throw new Error('Connections did not match this member. Reload the page.');
      if(active&&!request.signal.aborted){snapshot=value;error='';show();}
    }catch(e){if(active&&!request.signal.aborted){error=(e as Error).message;show();}}
  };
  render();return {reset:render,refresh,clear(){active=false;controller?.abort();root.render(null);}};
}
