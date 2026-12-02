import {useContext, useEffect, useRef, useState, type ReactNode} from 'react';
import {ReasonAction} from './reason-action';
import {SectionFeedbackContext} from './section-feedback';
import {slotText, useSlot, extensionText} from './slots';
import type {SecurityCards} from './security';

type Value = boolean | string | null;
type Document = {schema: number; name: string; description: string; version: number; settings: Record<string, Value>};
// docs/editions.md 2c: the parts of an extension read their own fields of the controls data with their own type.
export type SecurityPreview = {token: string; name: string; version: number;
  changes: {key: string; label: string; before: Value; after: Value}[]};
export type ControlsData = {available: boolean; revision: number | null; values: Record<string, Value>;
  fields: {key: string; label: string; value: Value}[];
  runtime: {status: string; note: string; in_force: string}};
export type ReadOnlyConnector = {label: string; revision: number; attested: boolean};
const display = (value: Value) => value === null ? 'Not configured' : value === true ? 'On' : value === false ? 'Off'
  : ({allowed: 'Normal approval rules', approval: 'Approve each write', off: 'Off', none: 'Block all outbound access',
      'team-only': 'Allow group destinations only', 'defaults-plus-team': 'Company and group destinations', 'allow-all': 'Allow all destinations'}[value] || value);

/** ADR 0163: the ordinary company controls of the Security page, their review and their runtime status. An offered
 * `security.card` entry may give parts of the card (`controlsCard`, `controls`). */
export function CompanyControls({data, connectors, preview, clearPreview, loading, form, shown = () => true, runtime, connectorAction}: {
  data: ControlsData; connectors: ReadOnlyConnector[]; preview: SecurityPreview | null; clearPreview: () => void;
  loading: boolean; shown?: (key: string, values: Record<string, Value>) => boolean; runtime?: ReactNode;
  connectorAction?: (item: ReadOnlyConnector) => ReactNode;
  form: (action: string, children: ReactNode, className?: string) => ReactNode;
}) {
  const card = useSlot('security.card').map(entry => (entry.data as SecurityCards).controlsCard).find(Boolean);
  const root = useRef<HTMLElement>(null);
  const feedback = useContext(SectionFeedbackContext);
  useEffect(() => {
    const form = root.current?.querySelector<HTMLFormElement>('#security-controls form');
    if (form) feedback?.baseline(form);
  }, [data.revision, feedback]);
  const previewRegion = useRef<HTMLElement>(null);
  useEffect(() => {if (preview) previewRegion.current?.scrollIntoView({block: 'start'});}, [preview?.token]);
  const [values, setValues] = useState<Record<string, Value>>(() => Object.fromEntries(data.fields.map(field => [field.key, field.value])));
  const normal: Document = {schema: 1, name: 'Company security settings', description: 'Reviewed changes to ordinary company controls.', version: 1, settings: values};
  return <section ref={root} className="security-card" id="regulated-profile">
    <div className="security-card-head"><h2>{card ? card.title : 'Company security settings'}</h2>
      <p className="muted">{card ? card.intro
        : 'Set each company control. Review the changes, then save them with a reason.'}</p></div>
    {card?.top({data, loading, form, clearPreview, display})}
    {preview && <section ref={previewRegion} className="notice" aria-label="Review security changes">
      <h3>{preview.name} · version {preview.version}</h3>
      <p>{slotText('controls.preview-note', 'Review these changes before you save them. Nothing has changed yet.')}</p>
      {preview.changes.length ? <table className="security-profile-table"><thead><tr><th>Setting</th><th>Current</th><th>After applying</th></tr></thead>
        <tbody>{preview.changes.map(item => <tr key={item.key}><th scope="row">{item.label}</th><td>{display(item.before)}</td><td>{display(item.after)}</td></tr>)}</tbody></table>
        : <p>{slotText('controls.no-changes', 'No settings need to change.')}</p>}
      {/* An extension's text entry `controls.off.KEY` says what turning off its control KEY does; an open control has none. */}
      {preview.changes.filter(item => item.after === false && extensionText(`controls.off.${item.key}`)).map(item =>
        <p key={item.key}>{extensionText(`controls.off.${item.key}`)}</p>)}
      {form('security-profile-apply', <><input type="hidden" name="token" value={preview.token}/>
        <ReasonAction id="security-profile-reason" multiline><button disabled={loading}>{card ? card.apply(preview) : 'Save reviewed settings'}</button></ReasonAction></>)}
    </section>}
    <details id="security-controls" open={!card}><summary>Company security settings</summary>
      <p className="muted">{card ? card.note : 'These are ordinary controls. Allowing a feature here still requires its company, group, and member permissions.'}</p>
      {form('security-settings-preview', <><input type="hidden" name="profile" value={JSON.stringify(normal)}/>
        <fieldset className="regulated-options"><legend>Company controls</legend>{data.fields.filter(field => shown(field.key, values)).map(field => field.key === 'connector_writes'
          ? <label className="field" key={field.key}>{field.label}<select name={field.key} value={String(values[field.key])} onChange={event => {
            setValues({...values, [field.key]: event.target.value}); clearPreview();
          }}><option value="allowed">Normal approval rules</option><option value="approval">Approve each write</option><option value="off">Off</option></select></label>
          : <label className="check" key={field.key}><input type="checkbox" name={field.key} checked={values[field.key] === true}
              onChange={event => {setValues({...values, [field.key]: event.target.checked}); clearPreview();}}/>{field.label}</label>)}</fieldset>
        <p className="muted small">Network default rule: {display(data.values.network_mode)}. <a href="/#drawer=settings&tab=network">Edit network access policy</a>.</p>
        <button className="secondary" disabled={loading}>Review settings changes</button></>)}
    </details>
    <section aria-label="Security runtime status"><h3>Runtime status</h3><p className="muted">{data.runtime.note}</p>
      <p className="muted">Already running work keeps its existing restrictions until it ends. A settings match is not a compliance certification.</p>
      {runtime}
    </section>
    {!!connectors.length && <section><h3>MCP read-only confirmations</h3><p className="muted">When required by your settings, a security administrator must confirm the tools marked Read for each connector revision. This records a statement; it does not inspect tool behavior.</p>
      <ul>{connectors.map(item => <li key={item.label}>{item.label} · revision {item.revision}{' '}
        {item.attested ? <span className="pill ok">Confirmed read-only</span> : form('mcp-read-only-attest', <>
          <input type="hidden" name="label" value={item.label}/><input type="hidden" name="revision" value={item.revision}/>
          <button className="secondary" disabled={loading}>Confirm read-only</button></>)}
        {connectorAction?.(item)}</li>)}</ul>
    </section>}
  </section>;
}
