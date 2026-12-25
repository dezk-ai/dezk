import {createRoot} from 'react-dom/client';
import {useState} from 'react';
import {AudienceFieldset, Csrf} from './form-fields';
import {JsonCodeEditor} from './code-editor';

type Tool = {name: string; action_class: string};
type Row = {name: string; version: string; description: string; revision: number; enabled: boolean; digest: string;
  scan_verdict: string; acknowledged: boolean; findings: string[]; files: string[]; tools: Tool[]; tools_json: string;
  hooks: string[]; audience: string; audience_value: string; team_ids: string[]; registered: string; enable: string; update: string};
export type PluginSnapshot = {company: string; rows: Row[]; add: string; teams: {id: string; name: string}[]; hooks: string[]; scanner: boolean};

// Plain words for a tool's declared action class; the raw value stays in Technical details.
const ACTION_CLASS: Record<string, string> = {shell: 'runs commands, reviewed', 'guest-local': "inside the agent's computer, not reviewed"};

const TOOLS_PLACEHOLDER = '[\n {"name": "lint_report", "description": "Summarise lint results for a path.",\n  "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": false},\n  "action_class": "guest-local"}\n]';

function Surface({data, row, csrf}: {data: PluginSnapshot; row?: Row; csrf: string}) {
  const id = row ? row.name : 'new';
  return <>
    <Csrf value={csrf}/>
    <label htmlFor={`company-plugin-tools-${id}`}>Tools the plugin registers (JSON)</label>
    <JsonCodeEditor id={`company-plugin-tools-${id}`} name="tools" rows={8} maxLength={65536} defaultValue={row ? row.tools_json : ''} placeholder={TOOLS_PLACEHOLDER} filename="tools.json"/>
    <p className="muted small">Declare every tool with its exact parameter schema. Its <code>action_class</code> decides review: <code>shell</code> tools are reviewed like terminal commands; <code>guest-local</code> tools are not reviewed and must stay inside the agent's computer. A tool the plugin registers but you did not declare unloads the plugin.</p>
    <fieldset><legend>Hooks the plugin registers</legend>
      {data.hooks.map(hook => <label className="check" key={hook}><input type="checkbox" name="hooks" value={hook} defaultChecked={row?.hooks.includes(hook)}/> {hook}</label>)}
    </fieldset>
    <AudienceFieldset legend="Who receives it?" company={data.company} teams={data.teams} audience={row ? row.audience_value : 'everyone'} selected={row?.team_ids}/>
    <label className="check"><input type="checkbox" name="enabled" defaultChecked={row ? row.enabled : true}/> Enabled</label>
  </>;
}

function AddForm({data, csrf}: {data: PluginSnapshot; csrf: string}) {
  return <section className="catalog-editor"><h3>Add a plugin</h3>
    <p className="muted small">A plugin is Python code an agent loads on its cloud computer. It runs with the agent's own permissions and receives no credentials. It is not isolated from your other agents on that computer. The platform scans it and reads its manifest before saving; the scan is a check, not a guarantee.</p>
    {!data.scanner && <p className="muted small">Plugins can't be added because the plugin scanner isn't set up for your company. Ask whoever runs Dezk for your company.</p>}
    <form method="post" action={data.add} encType="multipart/form-data" id="company-plugin-form" autoComplete="off">
      <label htmlFor="company-plugin-archive">Plugin archive (.zip)</label>
      <input id="company-plugin-archive" name="archive" type="file" accept=".zip,application/zip" required disabled={!data.scanner}/>
      <p className="muted small">plugin.yaml and __init__.py at the root, text files only, at most 64 files of 64 KiB and 256 KiB in total.</p>
      <Surface data={data} csrf={csrf}/>
      <label className="check"><input type="checkbox" name="acknowledged"/> I reviewed the scanner's findings, if it reports any</label>
      <div className="catalog-actions"><button type="submit" disabled={!data.scanner}>Scan and save plugin</button></div>
    </form></section>;
}

function PluginCard({row, data, csrf}: {row: Row; data: PluginSnapshot; csrf: string}) {
  const [editing, setEditing] = useState(false);
  return <li className="catalog-card" id={`company-plugin-${row.name}`}>
    <div className="catalog-heading"><h3>{row.name}{row.version ? ` ${row.version}` : ''}</h3><span className="muted small">{row.enabled ? 'Enabled' : 'Disabled'}</span></div>
    <p>{row.description}</p>
    <p className="muted small">Safety scan: {row.scan_verdict}{row.acknowledged ? ', findings acknowledged' : ''}</p>
    {row.findings.length > 0 && <ul className="muted small">{row.findings.map(item => <li key={item}>{item}</li>)}</ul>}
    <p>Tools: {row.tools.length ? row.tools.map(tool => `${tool.name} (${ACTION_CLASS[tool.action_class] || tool.action_class})`).join(', ') : 'none'}</p>
    <p>Hooks: {row.hooks.length ? row.hooks.join(', ') : 'none'}</p>
    <p>Access: {row.audience}</p><p className="muted small">{row.registered}</p>
    <details className="plugin-technical"><summary>Technical details</summary>
      <p className="muted small">Revision {row.revision} · {row.files.length} files · digest <code>{row.digest}</code></p>
      {row.tools.length > 0 && <p className="muted small">Action classes: {row.tools.map(tool => `${tool.name}: ${tool.action_class}`).join(', ')}</p>}
    </details>
    {editing ? <form method="post" action={row.update} autoComplete="off"><Surface data={data} row={row} csrf={csrf}/>
      <div className="catalog-actions"><button type="submit">Save changes</button><button className="secondary" type="button" onClick={() => setEditing(false)}>Cancel</button></div>
    </form> : <div className="catalog-actions">
      <button type="button" className="secondary" onClick={() => setEditing(true)}>Edit {row.name}</button>
      <form method="post" action={row.enable}><Csrf value={csrf}/>
        {row.enabled ? <button type="submit" className="secondary">Disable</button> : <><input type="hidden" name="enabled" value="on"/><button type="submit" className="secondary">Enable</button></>}
      </form></div>}
  </li>;
}

export function CompanyPluginsView({data, csrf}: {data: PluginSnapshot; csrf: string}) {
  return <div className="catalog"><h2>Plugins</h2>
    <ul className="catalog-list">{data.rows.length ? data.rows.map(row => <PluginCard key={row.name} row={row} data={data} csrf={csrf}/>) : <li className="muted">No company plugins yet.</li>}</ul>
    <AddForm data={data} csrf={csrf}/>
  </div>;
}

export function mountCompanyPlugins(container: HTMLElement, data: PluginSnapshot, csrf: string) {
  const root = createRoot(container);
  root.render(<CompanyPluginsView data={data} csrf={csrf}/>);
  return {clear() { root.render(null); }};
}
