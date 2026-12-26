import {createRoot} from 'react-dom/client';
import {type FormEvent, type ReactNode, useEffect, useId, useRef, useState} from 'react';
import {AudienceFieldset, Csrf} from './form-fields';
import {ConnectorRow, type Status} from './connector-row';
// docs/editions.md: an extension adds parts to a connector through the slot `catalog.section` (`data.place`).
import {placed} from './connections';
import {useSlot, extensionText, registeredEntries} from './slots';
import {clearDeferredListenerReady, consumeDeferredEvent, markDeferredListenerReady} from './deferred-events';

type Choice = {value: string; label: string; description: string; offered?: boolean};
type Fields = {label: string; kind: string; origin: string; path: string; addresses: string; ca: string;
  route?: string;
  allow_private: boolean; enabled: boolean; audience: string; teams: string[]; credential_mode: string; operations: string[]};
type Tool = {name: string; tool: string; description: string; fingerprint: string; enabled: boolean;
  suspended: boolean; offerable: boolean; reason: string; effect: string; schema: string; read_only?: boolean;
  changed_to_write?: string; name_hint?: string; name_rule?: NameRule | null};
type NameRule = {argument: string; tool: string; arguments: Record<string, unknown>; find: {line: true} | {field: string[]}};
type Connector = {label: string; kind: string; kind_label: string; source: string; origin: string; path: string;
  route?:string;
  audience: string; credential_mode: string; operations: string[]; tools: Tool[]; discovered: boolean;
  form: Fields; revision: number | null; enabled: boolean | null; registered: string; tested: string; test_text: string;
  test_outcome: string;
  actions: {enable: string | null; discover: string | null; operations: string | null; remove?: string | null}};
export type CatalogSnapshot = {company: string; rows: Connector[]; update: string; test: string; refresh?: string;
  teams: {id: string; name: string}[]; trust_stores: Choice[]; credential_modes: Choice[];
  direct_private_offered: boolean;
  web_search?: WebSearch | null;
  result?: {label: string; ok: boolean; text: string; action?: string} | null;
};
// ADR 0080: the company web search entry. The key is never sent back; only whether one is saved.
export type SearchProviderChoice = {name: string; label: string; available: boolean; has_key?: boolean; keyless?: boolean;
  managed_key?: boolean; manage_tab?: string; manage_tab_label?: string; notice?: string; help?: string; reason?: string};
export type WebSearch = {available: boolean; configured?: boolean; provider: string; provider_label: string; enabled: boolean;
  audience: string | string[]; audience_names: string[]; daily_cap: number; daily_cap_max: number;
  has_key: boolean; keyless?: boolean; managed_key?: boolean; manage_tab?: string; manage_tab_label?: string;
  key_added_at: string | null; control_on: boolean; network_open: boolean; notice: string;
  help?: string; providers?: SearchProviderChoice[]; unavailable?: SearchProviderChoice[];
  actions: {save: string; key: string; remove: string; test: string}};
type Result = NonNullable<CatalogSnapshot['result']>;
// A connector action posts its form and applies the answer in place: a page
// reload reset the scroll and lost the card that acted (2026-09-23).
type Outcome = {result: Result | null; failure: string};
type Submit = (event: FormEvent<HTMLFormElement>, label: string, action: string) => Promise<Outcome>;
// Ticks or clears every offerable tool of one connector's form; saving is
// still the administrator's explicit Save enabled tools.
function toggleAll(button: HTMLElement, checked: boolean) {
  button.closest('form')?.querySelectorAll<HTMLInputElement>('li:not([hidden]) > .tool-row input[name=operations]:not([disabled])')
    .forEach(box => { box.checked = checked; });
}
// Ticks exactly the shown tools whose current choice is Read and clears the
// rest; the choice comes from each row's own Read or Write select.
function selectReadOnly(button: HTMLElement) {
  button.closest('form')?.querySelectorAll<HTMLLIElement>('li:not([hidden])').forEach(row => {
    const box = row.querySelector<HTMLInputElement>(':scope > .tool-row input[name=operations]:not([disabled])');
    if (box) box.checked = row.querySelector<HTMLSelectElement>(':scope > .tool-row .tool-effect')?.value === 'read';
  });
}
// The Read or Write choice of one tool. Since an internal change a Write tool asks
// the member each time on every route, also on a route of an extension.
function ToolEffect({tool}: {tool: Tool}) {
  const [effect, setEffect] = useState(tool.effect === 'read' ? 'read' : 'write');
  return <select className="tool-effect" name={`effect:${tool.name}`} value={effect} onChange={e => setEffect(e.currentTarget.value)}
    aria-label={`${tool.tool}: read or write`}>
    <option value="read">Read: no approval</option>
    <option value="write">Write: approval required</option></select>;
}
// ADR 0127 amendment of 2026-11-20: an optional rule that shows a readable name for an
// identifier on this Write tool's approval card, from a Read tool of the same server.
const properties = (schema: string) => {
  try { return Object.keys(JSON.parse(schema).properties || {}); } catch { return []; }
};
function NameRuleFields({tool, tools}: {tool: Tool; tools: Tool[]}) {
  const rule = tool.name_rule;
  const place = rule ? Object.keys(rule.arguments).find(key => rule.arguments[key] === '{value}') || '' : '';
  const fixed = rule ? Object.fromEntries(Object.entries(rule.arguments).filter(([key]) => key !== place)) : {};
  const [read, setRead] = useState(rule?.tool || '');
  const readers = tools.filter(other => other.offerable && other.enabled && other.effect === 'read');
  const readTool = readers.find(other => other.name === read);
  return <details className="tool-name-rule" open={!!rule}><summary>Show a name on the approval card</summary>
    <p className="muted small">The card shows the identifier and a name that a Read tool of this server finds for it, with the member’s connection. The name comes from the server and the platform cannot check it. The approved request is sent unchanged.</p>
    <label>Argument with the identifier<select name={`name_argument:${tool.name}`} defaultValue={rule?.argument || ''}>
      <option value="">No name</option>{properties(tool.schema).map(name => <option key={name} value={name}>{name}</option>)}</select></label>
    <label>Read tool<select name={`name_tool:${tool.name}`} value={read} onChange={e => setRead(e.currentTarget.value)}>
      <option value="">Choose a Read tool</option>{readers.map(other => <option key={other.name} value={other.name}>{other.name}</option>)}</select></label>
    <label>Its argument that takes the identifier<select key={read} name={`name_place:${tool.name}`} defaultValue={place}>
      <option value="">Choose</option>{readTool && properties(readTool.schema).map(name => <option key={name} value={name}>{name}</option>)}</select></label>
    <label>Its other arguments (JSON, optional)<input name={`name_fixed:${tool.name}`} defaultValue={Object.keys(fixed).length ? JSON.stringify(fixed) : ''} placeholder='{"limit": 1}' maxLength={2000}/></label>
    <label>Field with the name (optional)<input name={`name_field:${tool.name}`} defaultValue={rule && 'field' in rule.find ? rule.find.field.join('.') : ''} placeholder="name or project.path" maxLength={400}/></label>
    <p className="muted small">Without a field, the card shows the first line of the reply that contains the identifier.</p>
  </details>;
}
function day(value: string) {
  const date = new Date(value + 'T00:00:00');
  return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString(undefined, {year: 'numeric', month: 'long', day: 'numeric'});
}
async function send(form: HTMLFormElement, submitter: HTMLElement | null) {
  const body = new FormData(form, submitter instanceof HTMLButtonElement ? submitter : null);
  const response = await fetch(form.action, {method: 'POST', body, credentials: 'same-origin', headers: {Accept: 'application/json'}});
  if (!response.ok) throw new Error(`the server answered ${response.status}`);
  const answer = await response.json();
  if (!answer || typeof answer !== 'object' || !('catalog' in answer)) throw new Error('the answer was not understood');
  return answer as {result: Result | null; catalog: CatalogSnapshot | null};
}
/** A connection route that an extension adds: the `data` of a `catalog.section` entry with the place `route`. `route` is
 * its stored name. */
export type CatalogRoute = {place: 'route'; route: string; state: string; originHelp: string; privateHelp: string;
  toolsNote: ReactNode; field: (props: {route: string; setRoute: (route: string) => void; data: CatalogSnapshot}) => ReactNode;
  privateOffered: (data: CatalogSnapshot) => boolean};
const isRoute = (part: unknown): part is CatalogRoute => (part as {place?: string} | undefined)?.place === 'route';
/** The connection route of an extension that `route` names; none for the platform network. Words only. */
const routeOf = (route: string | undefined) => route
  ? registeredEntries('catalog.section').map(entry => entry.data).filter(isRoute).find(part => part.route === route) : undefined;
const routeParts = () => useSlot('catalog.section').map(entry => entry.data).filter(isRoute);
const stateLabels = (): Record<string, string> => ({registered: 'Registered', launch: 'Provided by the platform', disabled: 'Disabled', unavailable: 'Not available for your company',
  none: 'Not configured'});
/** The label of a row's source; an extension names its own sources (text catalog.source.SOURCE). */
const sourceLabel = (source: string) => stateLabels()[source] || extensionText('catalog.source.' + source) || source;
/** The status line that an extension's section gives a row; null otherwise. */
const sectionStatus = (row: Connector) => useSlot('catalog.section').map(entry =>
  (entry.data as {status?: (row: Connector) => Status | null} | undefined)?.status?.(row)).find(Boolean) ?? null;
function Editor({initial, editing, data, csrf, close, submit, busy, focusAccess=false}: {focusAccess?:boolean;initial: Fields; editing: boolean; data: CatalogSnapshot; csrf: string; close: () => void; submit: Submit; busy: boolean}) {
  const [error, setError] = useState('');
  const [route, setRoute] = useState(initial.route || 'direct_host');
  const [privateServer, setPrivateServer] = useState(initial.allow_private);
  const routed = routeOf(route);
  const parts = routeParts();
  const privateOffered = routed ? parts.some(part => part.route === route && part.privateOffered(data)) : data.direct_private_offered;
  const root = useRef<HTMLFormElement>(null);
  const access = useRef<HTMLDivElement>(null);
  const routeField = parts.map(part => part.field({route, setRoute, data})).find(Boolean);
  const save = async (event: FormEvent<HTMLFormElement>) => {
    const label = String(new FormData(event.currentTarget).get('label') || initial.label);
    const outcome = await submit(event, label, 'save');
    // Extension hook: private-network setup listens for platform:connector-saved to refresh setup status.
    if (outcome.result?.ok) {window.dispatchEvent(new Event('platform:connector-saved'));close();}
    else setError(outcome.result?.text || outcome.failure);
  };
  useEffect(() => {
    if(focusAccess){access.current?.scrollIntoView({block:'center'});
      access.current?.querySelector<HTMLInputElement>('input[name=audience]:checked')?.focus({preventScroll:true});}
    else{root.current?.scrollIntoView({block:'nearest'});root.current?.querySelector<HTMLInputElement>('input:not([type=hidden])')?.focus();}
  }, []);
  return <section className="catalog-editor"><h3>{editing ? `Edit ${initial.label}` : 'Add an MCP server'}</h3>
    <p className="muted small">Save the server first, then discover and enable its tools. Members connect their own accounts in Connections.</p>
    <form ref={root} method="post" action={data.update} id="connector-form" autoComplete="off" onSubmit={save}>
      <Csrf value={csrf}/><input type="hidden" name="kind" value={initial.kind}/><input type="hidden" name="operations_listed" value="1"/>
      <label htmlFor="connector-label">Label</label><input id="connector-label" name="label" defaultValue={initial.label} required maxLength={32} pattern="[a-z][a-z0-9_-]{0,31}" readOnly={editing}/>
      <p className="muted small">Used in tool names. Up to 32 lowercase letters, digits, hyphens or underscores.</p>
      {routeField || <input type="hidden" name="route" value={initial.route||'direct_host'}/>}
      <label htmlFor="connector-origin">Server origin</label><input id="connector-origin" name="origin" type="url" required maxLength={253} defaultValue={initial.origin} placeholder="https://mcp.example.com" aria-describedby="connector-origin-help"/>
      <p id="connector-origin-help" className="muted small">{routed?.originHelp
        || (initial.kind === 'mcp' && privateOffered
          ? 'Enter an HTTPS scheme and host, with an optional port. For a server on a private address, you can use HTTP if you select the private address option and pin its addresses below.'
          : 'Enter an HTTPS scheme and host, with an optional port.')} Set the endpoint path below.</p>
      {initial.kind === 'mcp' && <><label htmlFor="connector-path">Endpoint path</label><input id="connector-path" name="path" maxLength={253} defaultValue={initial.path} placeholder="/mcp" aria-describedby="connector-path-help"/>
        <p id="connector-path-help" className="muted small">The path the server documents for MCP, such as /mcp or /api/mcp. A blank path means /mcp.</p>
        <label htmlFor="connector-credential-mode">Authentication</label><select id="connector-credential-mode" name="credential_mode" defaultValue={initial.credential_mode}>
          {data.credential_modes.map(mode => <option key={mode.value} value={mode.value} disabled={!mode.offered}>{mode.label}{!mode.offered ? ' — unavailable' : ''}</option>)}
        </select><p className="muted small">Per-user credentials stay with each member’s connection. Choose no credential only for a server that does not require one.</p></>}
      <div ref={access} className="connector-access">
        <AudienceFieldset legend={`Server access for ${initial.label||'this server'}`} company={data.company} teams={data.teams} audience={initial.audience} selected={initial.teams} teamsId="connector-teams"/>
        <p className="muted small">Choose Selected groups to show the available groups.</p>
      </div>
      <details><summary>Advanced connection settings</summary>
        <label htmlFor="connector-addresses">Pinned addresses (comma-separated)</label><input id="connector-addresses" name="addresses" maxLength={640} defaultValue={initial.addresses}/>
        <label htmlFor="connector-ca">Trust store</label><select id="connector-ca" name="ca" defaultValue={initial.ca}>{data.trust_stores.map(store => <option key={store.value} value={store.value}>{store.label} — {store.description}</option>)}</select>
        {initial.kind === 'mcp' && (privateOffered || initial.allow_private ? <>
          <label className="check"><input type="checkbox" name="allow_private" checked={privateServer} onChange={event => setPrivateServer(event.currentTarget.checked)}/> Server on a private company address</label>
          <p className="muted small">{privateOffered
            ? <>Pin the server's private addresses above and select this option to use them. Loopback and link-local addresses cannot be used.{routed ? routed.privateHelp : ' You can use HTTP for this private server. With HTTP, credentials and results travel unencrypted on that network. Otherwise, use a public HTTPS origin.'}</>
            : 'Use a public HTTPS origin. Servers on private addresses are not available on this deployment for the selected connection path. Uncheck this option and clear pinned private addresses to switch to a public HTTPS origin.'}</p>
        </> : <>
          <input type="hidden" name="allow_private" value=""/>
          <p className="muted small">Use a public HTTPS origin. Servers on private addresses are not available on this deployment for the selected connection path.</p>
        </>)}
      </details>
      <label className="check"><input type="checkbox" name="enabled" defaultChecked={initial.enabled}/> Enabled</label>
      {error && <p className="catalog-result is-failed" role="alert">{error}</p>}
      <div className="catalog-actions"><button type="submit" disabled={busy}>{busy ? 'Saving…' : 'Save connector'}</button><button className="secondary" type="button" onClick={close}>Cancel editing</button></div>
    </form></section>;
}
// One status line for a closed row. A row that needs the administrator says so first.
export function connectorStatus(row: Connector): Status {
  const routed = routeOf(row.route);
  const state = routed ? (row.enabled ? routed.state : 'Disabled') : sourceLabel(row.source);
  if (row.source === 'unavailable') return {text: state, tone: 'warn'};
  // A disabled connector offers no tool, so its reviews can wait.
  if (!row.enabled) return {text: [state, row.audience === 'everyone' ? 'Everyone' : row.audience].join(' · '), tone: 'off'};
  const signIn = sectionStatus(row);
  if (signIn) return signIn;
  if (row.tools.some(tool => tool.suspended)) return {text: 'A tool schema changed · review tools', tone: 'warn'};
  if (row.tools.some(tool => tool.changed_to_write && tool.enabled)) return {text: 'Tools changed to Write · review them', tone: 'warn'};
  const tools = row.kind === 'mcp' && row.actions.discover ? `${row.operations.length} of ${row.tools.length} tools` : '';
  const access = row.audience === 'everyone' ? 'Everyone' : row.audience;
  return {text: [state, access, tools].filter(Boolean).join(' · '), tone: row.enabled ? 'ok' : 'off'};
}
function ConnectorCard({row, list, open, data, csrf, edit, submit, busy, complete}: {row: Connector; list: string; open: boolean; data: CatalogSnapshot; csrf: string; edit: () => void; submit: Submit; busy: string;complete:(answer:{catalog?:CatalogSnapshot})=>void}) {
  // The last action's result belongs to this card. A page loaded after a
  // plain form post (no script at submit) scrolls to it once.
  const result = data.result && data.result.label === row.label ? data.result : null;
  useEffect(() => {if (result) document.getElementById(`connector-endpoint-${row.label}`)?.scrollIntoView({block: 'center'});}, []);
  const act = (action: string) => (event: FormEvent<HTMLFormElement>) => {void submit(event, row.label, action);};
  const [removing, setRemoving] = useState(false);
  const [filter, setFilter] = useState('');
  // The enabled tools the approval change made Write, to review together.
  const changed = row.tools.filter(tool => tool.changed_to_write && tool.enabled);
  const [reviewing, setReviewing] = useState(false);
  const tools = useRef<HTMLDetailsElement>(null);
  const shown = (tool: Tool) => (!reviewing || !!tool.changed_to_write && tool.enabled)
    && (!filter.trim() || `${tool.tool} ${tool.description}`.toLowerCase().includes(filter.trim().toLowerCase()));
  const since = changed.map(tool => tool.changed_to_write!).sort()[0];
  return <ConnectorRow id={`connector-endpoint-${row.label}`} list={list} name={row.label} label={row.label} glyph={row.label.charAt(0).toUpperCase()}
    status={connectorStatus(row)} open={open || !!result} lazy>
    <p className="muted small">{row.kind_label}</p><p className="catalog-origin">{row.origin ? row.origin + row.path : 'No server configured'}</p>
    <p>Access: {row.audience === 'everyone' ? 'Everyone' : row.audience}</p><p className="muted small">{row.credential_mode}</p>
    {row.source === 'unavailable' && <p role="status">These saved connection settings can't be used for your company. Ask whoever runs Dezk for your company.</p>}
    <div className="catalog-actions"><button type="button" className="secondary" onClick={edit}>Edit {row.label}</button>
      {row.actions.remove && !removing && <button type="button" className="secondary danger" onClick={() => setRemoving(true)}>Remove {row.label}</button>}
      {row.actions.enable && <form method="post" action={row.actions.enable} onSubmit={act('enable')}><Csrf value={csrf}/>{!row.enabled && <input type="hidden" name="enabled" value="on"/>}<button type="submit" className="secondary" disabled={!!busy} aria-busy={busy === 'enable'}>{busy === 'enable' ? 'Saving…' : row.enabled ? 'Disable' : 'Enable'}</button></form>}
    </div>
    {row.actions.remove && removing && <section className="group-remove-confirm" role="region" aria-labelledby={`connector-remove-title-${row.label}`}>
      <h4 id={`connector-remove-title-${row.label}`}>Remove {row.label}?</h4>
      <p>No agent is offered its tools, and every member's stored token for it is revoked. Its history is kept, and the label can be registered again.</p>
      <div className="catalog-actions"><form method="post" action={row.actions.remove} onSubmit={act('remove')}><Csrf value={csrf}/><button type="submit" className="danger" disabled={!!busy} aria-busy={busy === 'remove'}>{busy === 'remove' ? 'Removing…' : 'Confirm removal'}</button></form>
        <button type="button" className="secondary" autoFocus onClick={() => setRemoving(false)}>Cancel</button></div>
    </section>}
    {/* A test's result is the card's Last test line, updated in place. */}
    {result && result.action !== 'test' && <p className={`catalog-result ${result.ok ? 'is-ok' : 'is-failed'}`} role="status">{result.text}</p>}
    {routeOf(row.route) ? placed('catalog.section', 'test', {row, csrf, complete, busy})
      : <section className="catalog-connection" aria-label={`${row.label} connection`}>
      <div className={`catalog-test ${row.test_outcome ? (row.test_outcome === 'reachable' ? 'is-ok' : 'is-failed') : ''}`} role="status">
        <p>Last test: {row.test_text}</p>{row.tested && <p className="muted small">{row.tested}</p>}</div>
      <div className="catalog-actions">
        <form method="post" action={data.test} onSubmit={act('test')}><Csrf value={csrf}/><input type="hidden" name="label" value={row.label}/><button type="submit" disabled={!!busy || ['none','disabled'].includes(row.source)} aria-busy={busy === 'test'}>{busy === 'test' ? 'Testing…' : 'Test connection'}</button></form>
        {row.kind === 'mcp' && row.actions.discover && <form method="post" action={row.actions.discover} id={`connector-discover-${row.label}`} className="connector-discover" autoComplete="off" onSubmit={act('discover')}><Csrf value={csrf}/>
          <button type="submit" disabled={!!busy || row.source !== 'registered'} aria-busy={busy === 'discover'}>{busy === 'discover' ? 'Discovering tools…' : row.discovered ? 'Discover tools again' : 'Discover tools'}</button>
        </form>}
      </div>
      {/* The token belongs to the discovery form above; it sits on its own line. */}
      {row.kind === 'mcp' && row.actions.discover && <details className="connector-discover-token"><summary>Server needs a token to list its tools</summary>
        <label htmlFor={`discover-token-${row.label}`}>Token for this discovery only</label>
        <input id={`discover-token-${row.label}`} form={`connector-discover-${row.label}`} type="password" name="token" autoComplete="new-password" maxLength={4096}/>
        <p className="muted small">Used once. This does not connect a member’s account.</p>
      </details>}
    </section>}
    {placed('catalog.section', 'sign-in', {csrf, busy, act, row})}
    {changed.length > 0 && row.actions.operations && <div className="tool-review-notice" role="note">
      <p><strong>{changed.length === 1 ? '1 tool' : `${changed.length} tools`} changed to Write on {day(since)}</strong> because the server doesn’t say {changed.length === 1 ? 'it only reads' : 'they only read'}.
        {' Each use now needs a member’s approval.'}
        {' '}Review them and choose Read for the ones that only read, then save the list.</p>
      <button type="button" className="secondary" onClick={() => { setReviewing(true); if (tools.current) tools.current.open = true; }}>
        Review {changed.length === 1 ? 'this tool' : `these ${changed.length} tools`}</button>
    </div>}
    {row.kind === 'mcp' && row.actions.discover && <details ref={tools} className="catalog-tools" open={row.discovered && !row.operations.length}><summary>Tools · {row.operations.length} of {row.tools.length} enabled{row.tools.some(tool => tool.suspended) ? ' · attention needed' : ''}</summary>
      {row.discovered && row.actions.operations ? <form key={row.revision ?? 0} method="post" action={row.actions.operations} className="connector-operations-form" onSubmit={act('operations')}><Csrf value={csrf}/>
        {/* The save names the revision it shows, so it cannot undo a newer one. */}
        {row.revision !== null && <input type="hidden" name="revision" value={row.revision}/>}
        <input type="hidden" name="name_rules" value="1"/>
        <p className="muted small tool-effect-help">For each tool, choose Read or Write. Read: agents use the tool without asking. Write: each use needs a member’s approval. The member approves the exact request, or a saved approval they made earlier covers it. The platform cannot check what a tool does, so a tool marked Read that changes data would change it without asking. Mark a tool Read only if you trust it only reads. Discovery turns on each new tool. Each new tool starts as Write, even when the server calls it read-only or its name looks read-only. A tool turned on before this rule keeps the class saved for it then, so check the tools marked Read. Turn off the tools agents must not use. Saving the list records your choice for every tool turned on.</p>
        {routeOf(row.route)?.toolsNote}
        {reviewing && <p className="tool-review-filter" role="status">Showing the {changed.length === 1 ? 'tool' : `${changed.length} tools`} changed to Write. <button type="button" className="link" onClick={() => setReviewing(false)}>Show all tools</button></p>}
        <div className="catalog-actions catalog-tool-toolbar">
          <input type="search" aria-label={`Filter ${row.label} tools`} placeholder="Filter tools" value={filter} onChange={e => setFilter(e.currentTarget.value)}/>
          <button type="button" className="secondary" onClick={e => toggleAll(e.currentTarget, true)}>{filter.trim() ? 'Select shown' : 'Select all'}</button>
          <button type="button" className="secondary" onClick={e => selectReadOnly(e.currentTarget)}>{filter.trim() ? 'Select Read tools shown' : 'Select Read tools only'}</button>
          <button type="button" className="secondary" onClick={e => toggleAll(e.currentTarget, false)}>{filter.trim() ? 'Clear shown' : 'Clear'}</button>
          <button type="submit" disabled={!!busy} aria-busy={busy === 'operations'}>{busy === 'operations' ? 'Saving…' : 'Save enabled tools'}</button>
        </div>
        <ul id={`connector-tools-${row.label}`} className="catalog-tool-list">{row.tools.map(tool => <li key={tool.name} hidden={!shown(tool)}>
          <div className="tool-row"><label className="check"><input type="checkbox" name="operations" value={tool.name} defaultChecked={tool.enabled} disabled={!tool.offerable}/> {tool.tool}</label>
            <span className={'tool-access ' + (tool.read_only ? 'read-only' : 'may-write')}>{tool.read_only ? 'Server says read-only (not checked)' : 'Server does not say read-only'}</span>
            {tool.offerable && <ToolEffect tool={tool}/>}
            {tool.offerable && tool.name_hint && <span className="muted small tool-name-hint">{tool.name_hint}</span>}
            {tool.changed_to_write && tool.enabled && <span className="tool-access changed-to-write">Changed to Write on {day(tool.changed_to_write)}</span>}
            {!tool.offerable && <span className="tool-access unofferable">Not offerable</span>}</div>
          {tool.suspended && <p className="tool-suspended">Suspended: schema changed. Review and re-enable this tool to offer it again.</p>}
          {tool.offerable && tool.enabled && tool.effect === 'write' && <NameRuleFields tool={tool} tools={row.tools}/>}
          <details className="tool-details"><summary>Details</summary>
            {!tool.offerable && <p className="tool-unofferable">Not offerable: {tool.reason}</p>}
            <p className="muted small">{tool.description.slice(0, 200) || 'No description'}</p>
            <details><summary>Tool schema · {tool.fingerprint}</summary><pre>{tool.schema}</pre></details>
          </details>
        </li>)}</ul></form>
        : <p className="muted small">Not discovered yet. Use Discover tools above, then enable the ones agents may use.</p>}
      </details>}
    <details><summary>Details</summary>
      {row.revision !== null && <p className="muted small">Revision {row.revision} · {row.enabled ? 'enabled' : 'disabled'} · {row.registered}</p>}
      {row.form.addresses && <p className="muted small">Pinned to {row.form.addresses}</p>}
    </details>
  </ConnectorRow>;
}
export function WebSearchCard({web, list, open, data, csrf, submit, busy}: {web: WebSearch; list: string; open: boolean; data: CatalogSnapshot; csrf: string; submit: Submit; busy: string}) {
  const act = (action: string) => (event: FormEvent<HTMLFormElement>) => {void submit(event, 'web-search', action);};
  const providers = web.providers ?? [];
  const [provider, setProvider] = useState(web.provider);
  const [enabled, setEnabled] = useState(web.configured === false || web.enabled);
  const keyField = useRef<HTMLInputElement>(null);
  const [hasDraftKey, setHasDraftKey] = useState(false);
  const clearKey = () => {if (keyField.current) keyField.current.value = ''; setHasDraftKey(false);};
  const chosen = providers.find(item => item.name === provider);
  const label = chosen?.label ?? web.provider_label;
  const notice = chosen?.notice ?? web.notice;
  const help = chosen?.help ?? web.help ?? '';
  // SearXNG is the install's operator instance and takes no key.
  const keyless = chosen ? chosen.keyless === true : web.keyless === true;
  const managedKey = !keyless && (chosen ? chosen.managed_key === true : web.managed_key === true);
  const manageTab = chosen?.manage_tab ?? web.manage_tab ?? '';
  const manageTabLabel = chosen?.manage_tab_label ?? web.manage_tab_label ?? 'Manage';
  const hasKey = keyless || (chosen ? chosen.has_key === true : web.has_key);
  const openManagedSetup = () => {
    if (!manageTab) return;
    const tabButton = document.querySelector<HTMLElement>(`[data-tab="settings-${manageTab}-tab"]`);
    window.dispatchEvent(new CustomEvent('platform:managed-ai-setup', {detail: {tab: manageTab}}));
    tabButton?.click();
    tabButton?.focus();
  };
  const save = async (event: FormEvent<HTMLFormElement>) => {
    const outcome = await submit(event, 'web-search', 'save');
    if (outcome.result?.ok) clearKey();
  };
  const [removing, setRemoving] = useState(false);
  const remove = async (event: FormEvent<HTMLFormElement>) => {
    const outcome = await submit(event, 'web-search', 'remove');
    if (outcome.result?.ok) {
      if (provider === web.provider) setEnabled(false);
      clearKey(); setRemoving(false);
    }
  };
  const result = data.result?.label === 'web-search' ? data.result : null;
  const everyone = web.audience === 'everyone';
  const state = web.configured === false ? hasKey ? 'Needs setup' : 'Needs a valid key' : web.enabled ? `On · ${web.provider_label}` : 'Off';
  const tone = web.configured === false ? 'warn' : web.enabled ? 'ok' : 'off';
  return <ConnectorRow id="web-search-card" list={list} name="Web search" label="Web search" glyph="W" status={{text: state, tone}} open={open || !!result} lazy>
    <p className="muted small">{label}. Agents search the web and get short results with links. They read a page before they rely on it.</p>
    <p>Access: {everyone ? 'Everyone' : web.audience_names.join(', ')}</p>
    <p className="muted small" id="web-search-notice">{notice}</p>
    {!web.control_on && <p role="status">Agents can search only when “Agents can search the web” is on in Security.</p>}
    {web.control_on && !web.network_open && <p role="status">Agents can’t search while the network default rule blocks all sites. Change it in Network.</p>}
    {result && <p className={`catalog-result ${result.ok ? 'is-ok' : 'is-failed'}`} role="status">{result.text}</p>}
    <form method="post" action={enabled && hasDraftKey && !keyless && !managedKey ? web.actions.key : web.actions.save} className="web-search-key web-search-settings" autoComplete="off" onSubmit={event => {void save(event);}}><Csrf value={csrf}/>
      <fieldset disabled={!!busy} style={{border: 0, margin: 0, padding: 0, minWidth: 0}}>
        <label className="check"><input type="checkbox" name="enabled" checked={enabled} onChange={event => setEnabled(event.currentTarget.checked)}/> Web search on</label>
        {providers.length > 0 ? <><label htmlFor="web-search-provider">Search provider</label>
          <select id="web-search-provider" name="provider" value={provider} onChange={event => {clearKey(); setProvider(event.currentTarget.value);}}>
            {providers.map(item => <option key={item.name} value={item.name}>{item.label}</option>)}
          </select></> : <input type="hidden" name="provider" value={provider}/>}
        {managedKey
          ? <div className="managed-ai-inline-status" id="web-search-managed-status">
              <p className="muted small">{hasKey
                ? 'Connected automatically through Dezk Managed AI. No separate search API key is needed.'
                : 'Dezk Managed AI is not set up yet.'}</p>
              {manageTab && <button type="button" className="secondary small" onClick={openManagedSetup}>
                {hasKey ? manageTabLabel : 'Set up Dezk Managed AI'}</button>}
            </div>
          : !keyless && <><label htmlFor="web-search-api-key">{label} API key</label>
        <input id="web-search-api-key" ref={keyField} name={enabled && hasDraftKey ? 'api_key' : undefined} type="password" autoComplete="new-password" maxLength={512}
          onChange={event => setHasDraftKey(event.currentTarget.value.length > 0)} disabled={!enabled} required={enabled && !hasKey} aria-describedby="web-search-key-help"/>
        <p id="web-search-key-help" className="muted small">{!enabled ? 'Select On before you add or test a key.' : hasKey ? 'A key is saved. It is never shown. Leave this empty to keep it, or paste a replacement.' : 'Add a valid key, then test and save to turn web search on. The key is never shown again.'}</p></>}
        {help && <p id="web-search-setup" className="muted small">{help}</p>}
        <AudienceFieldset legend="Who can use it?" company={data.company} teams={data.teams} audience={everyone ? 'everyone' : 'teams'} selected={everyone ? [] : web.audience as string[]} teamsId="web-search-teams"/>
        <label htmlFor="web-search-daily-cap">Most searches a day for the whole company</label>
        <input id="web-search-daily-cap" name="daily_cap" type="number" min={1} max={web.daily_cap_max} step={1} required defaultValue={web.daily_cap}/>
        <p className="muted small" id="web-search-validation-help">{keyless || managedKey ? "Test runs one search from today's searches. An On save uses one. Your choices apply only after a successful save." : "Test saved key runs one search and, where the provider reads pages, reads one page: up to two requests from today's searches and your provider quota. An On save uses one. Your choices apply only after a successful save."}</p>
        <div className="catalog-actions"><button type="submit" disabled={managedKey && enabled && !hasKey} aria-busy={busy === 'save'}>{busy === 'save' ? enabled ? 'Testing…' : 'Saving…' : enabled ? 'Test and save web search' : 'Save web search'}</button>
          {hasKey && web.actions.test && <button type="submit" form="web-search-key-test-form" className="secondary" disabled={!enabled} aria-busy={busy === 'test'}>{busy === 'test' ? 'Testing…' : keyless ? 'Test the instance' : 'Test saved key'}</button>}
          {hasKey && !keyless && !managedKey && !removing && <button type="button" className="secondary danger" onClick={() => setRemoving(true)}>Remove key</button>}</div>
      </fieldset>
    </form>
    {hasKey && web.actions.test && <form id="web-search-key-test-form" method="post" action={web.actions.test} onSubmit={act('test')} hidden><Csrf value={csrf}/>
      <input type="hidden" name="provider" value={provider}/><input type="hidden" name="enabled" value="on"/>
    </form>}
    {hasKey && !keyless && removing && <section className="group-remove-confirm" role="region" aria-labelledby="web-search-remove-title">
      <h4 id="web-search-remove-title">Remove the {label} key?</h4>
      <p>Agents can no longer search with {label}, and web search is turned off when this is the selected provider.</p>
      <div className="catalog-actions"><form method="post" action={web.actions.remove} onSubmit={event => {void remove(event);}}><Csrf value={csrf}/>
        <input type="hidden" name="provider" value={provider}/>
        <button type="submit" className="danger" disabled={!!busy} aria-busy={busy === 'remove'}>{busy === 'remove' ? 'Removing…' : 'Confirm removal'}</button></form>
        <button type="button" className="secondary" disabled={!!busy} autoFocus onClick={() => setRemoving(false)}>Cancel</button></div>
    </section>}
    {(web.unavailable ?? []).length > 0 && <ul aria-label="Unavailable search providers">{(web.unavailable ?? []).map(item =>
      <li key={item.name}>{item.label} is not available. {item.reason}</li>)}</ul>}
  </ConnectorRow>;
}
export function Catalog({initial, csrf}: {initial: CatalogSnapshot; csrf: string}) {
  const [data, setData] = useState(initial);
  const [reloadVersion, setReloadVersion] = useState(0);
  const [busy, setBusy] = useState<{label: string; action: string} | null>(null);
  // A tool marked Read from an approval card changes the catalog outside this page.
  useEffect(() => {
    const url = data.refresh;
    if (!url) return;
    const reload = () => void fetch(url, {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(response => response.ok ? response.json() : null)
      .then(next => {
        if (next && Array.isArray(next.rows)) {
          setData(next);
          setReloadVersion(version => version + 1);
        }
      })
      .catch(() => {});
    window.addEventListener('platform:connector-changed', reload);
    markDeferredListenerReady('platform:connector-changed');
    if (consumeDeferredEvent('platform:connector-changed').fired) reload();
    return () => {
      window.removeEventListener('platform:connector-changed', reload);
      clearDeferredListenerReady('platform:connector-changed');
    };
  }, [data.refresh]);
  const [query, setQuery] = useState('');
  useEffect(()=>{
    const open=()=>{const values=new URLSearchParams(location.hash.slice(1));
      const label=values.get('edit_connector');if(!label)return;
      const row=data.rows.find(row=>row.label===label);if(!row)return;
      setQuery('');setEditing(row.label);setEditor({initial:row.form,editing:true,key:Date.now(),focusAccess:true});
      values.delete('edit_connector');history.replaceState(history.state,'','#'+values.toString());};
    open();window.addEventListener('hashchange',open);return()=>window.removeEventListener('hashchange',open);
  },[data.rows]);
  const [editor, setEditor] = useState<{initial: Fields; editing: boolean; key: number;focusAccess?:boolean} | null>(null);
  // The row that was edited opens again when its editor closes.
  const [editing, setEditing] = useState('');
  const submit: Submit = async (event, label, action) => {
    event.preventDefault();
    const form = event.currentTarget, submitter = (event.nativeEvent as SubmitEvent).submitter;
    if (busy) return {result: null, failure: 'Another connector action is still running.'};
    setBusy({label, action});
    try {
      const answer = await send(form, submitter);
      // A refused save is shown in its editor, not on the card as well.
      const shown = action === 'save' && label !== 'web-search' && !answer.result?.ok ? null : answer.result;
      if (answer.catalog) setData({...answer.catalog, result: shown});
      return {result: answer.result, failure: answer.result ? '' : 'The server returned no result.'};
    } catch (error) {
      const failure = `The request did not complete (${(error as Error).message}). Nothing may have changed; reload the page to check.`;
      if (action !== 'save' || label === 'web-search') setData(current => ({...current, result: {label, ok: false, action: '', text: failure}}));
      return {result: null, failure};
    } finally {
      setBusy(null);
    }
  };
  const add = () => setEditor({editing: false, key: Date.now(), initial: {label: '', kind: 'mcp', origin: '', path: '/mcp', addresses: '', ca: data.trust_stores[0]?.value || 'system', allow_private: false, enabled: true, audience: 'everyone', teams: [], credential_mode: 'none', operations: []}});
  const rows = data.rows.filter(row => [row.label,row.kind_label,row.origin,row.audience].join(' ').toLowerCase().includes(query.trim().toLowerCase()));
  const list = useId();
  // As in Connections: a row that needs the administrator moves to the top group, and a list of one row opens it.
  const attention = rows.filter(row => connectorStatus(row).tone === 'warn'), servers = rows.filter(row => connectorStatus(row).tone !== 'warn');
  const only = rows.length + (data.web_search ? 1 : 0) === 1;
  const card = (row: Connector) => editor?.editing && editor.initial.label === row.label
    // Editing replaces the row where it stands, not a second copy above the list.
    ? <section className="connector connection-provider catalog-editing" id={`connector-endpoint-${row.label}`} key={row.label}><div className="connector-body"><Editor key={editor.key} focusAccess={editor.focusAccess} initial={editor.initial} editing data={data} csrf={csrf} close={() => setEditor(null)} submit={submit} busy={busy?.action === 'save'}/></div></section>
    : <ConnectorCard key={row.label} row={row} list={list} open={only || editing === row.label} data={data} csrf={csrf} edit={() => {setEditing(row.label); setEditor({initial: row.form, editing: true, key: Date.now()});}} submit={submit} busy={busy?.label === row.label ? busy.action : ''} complete={answer=>{if(answer.catalog)setData(answer.catalog);}}/>;
  const group = (key: string, title: string, members: Connector[]) => members.length ? [<h3 key={'group-' + key} className="eyebrow connector-group" data-group={key}>{title}</h3>, ...members.map(card)] : [];
  return <div className="connector-catalog"><p className="muted">Choose the services your company’s agents can use and which groups can access them.</p>
    <details className="admin-help"><summary>Company connectors and personal connections</summary><ul>
      <li>A connector here makes a service available. Access decides who may use it: everyone, or chosen groups.</li>
      <li>Each member then connects their own account in Connections. An agent acts only with that member’s own connection.</li>
      <li>Credentials stay with the member’s connection. They are kept outside the agent’s workspace and are never shared with other members.</li>
    </ul></details>
    <button type="button" onClick={add}>Add MCP server</button>
    {editor && !editor.editing && <Editor key={editor.key} initial={editor.initial} editing={false} data={data} csrf={csrf} close={() => setEditor(null)} submit={submit} busy={busy?.action === 'save'}/>}
    <label htmlFor="catalog-search">Find connectors</label><input id="catalog-search" type="search" value={query} onChange={e => setQuery(e.target.value)} placeholder="Name, server or group"/>
    <div id="connector-rows" className="connector-list">
      {group('attention', 'Needs attention', attention)}
      {data.web_search && [<h3 key="group-search" className="eyebrow connector-group" data-group="search">Web search</h3>,
        <WebSearchCard key={`web-search-${reloadVersion}`} web={data.web_search} list={list} open={only} data={data} csrf={csrf} submit={submit} busy={busy?.label === 'web-search' ? busy.action : ''}/>]}
      {group('servers', 'Tool servers', servers)}
    </div>
    {!rows.length && <p>No connectors match.</p>}
  </div>;
}
export function mountConnectorCatalog(root: HTMLElement, data: CatalogSnapshot, csrf: string) {
  const view = createRoot(root); view.render(<Catalog initial={data} csrf={csrf}/>);
  return {clear() {view.render(null);}};
}
