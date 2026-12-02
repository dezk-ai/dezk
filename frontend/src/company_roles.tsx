import {useState} from 'react';
import {Csrf} from './form-fields';
// docs/editions.md (amendment of 2026-11-26): an extension's roles add text to the role editors (`text` entries).
import {slotText, useSlot} from './slots';

/** docs/editions.md: the data of a `role.help` entry: the help of the extension's roles, as [label, help], and the roles of its
 * own that no role editor assigns. */
export type RoleHelpEntry = {help: [string, string][]; unassigned?: string[]};
export const roleHelpEntries = () => useSlot('role.help').map(entry => entry.data as RoleHelpEntry);
/** The roles of the offered extensions that no role editor assigns. */
export const unassignedRoles = () => roleHelpEntries().flatMap(entry => entry.unassigned ?? []);
const assignable = ([value]: [string, string]) => !['company_owner', 'role_set', ...unassignedRoles()].includes(value);

export function RoleSetEditor({id,name,roles,revision,catalog,action,csrf,capabilities}:{id:string;name:string;roles:string[];revision:number;catalog:[string,string][];action:string;csrf:string;capabilities?:Record<string,string[]>}) {
  const [selected,setSelected]=useState([...roles].sort());const [review,setReview]=useState(false);
  const label=(value:string)=>catalog.find(([id])=>id===value)?.[1]||value;
  const changed=JSON.stringify(selected)!==JSON.stringify([...roles].sort());
  return <form method="post" action={action} className="people-role" onSubmit={event=>{if(!review){event.preventDefault();setReview(true);}}}>
    <Csrf value={csrf}/><input type="hidden" name="membership" value={id}/><input type="hidden" name="expected_role_revision" value={revision}/><input type="hidden" name="roles" value={JSON.stringify(selected)}/>
    <fieldset><legend>Roles of {name}</legend>{catalog.filter(assignable).map(([value,label])=><label className="check" key={value}>
      <input type="checkbox" aria-label={`${label} for ${name}`} checked={selected.includes(value)} onChange={event=>{setReview(false);setSelected(old=>(event.target.checked?[...old,value]:old.filter(role=>role!==value)).sort());}}/>{label}</label>)}</fieldset>
    <p className="muted small">{slotText('roles.combine-help','Roles combine.')}</p>
    {!review?<button type="button" className="secondary" disabled={!changed||!selected.length} onClick={()=>setReview(true)}>Review role changes</button>:<section aria-label={`Review roles for ${name}`}>
      <p>Added: {selected.filter(role=>!roles.includes(role)).map(label).join(', ')||'None'}</p><p>Removed: {roles.filter(role=>!selected.includes(role)).map(label).join(', ')||'None'}</p>
      <p>Resulting roles: {selected.map(label).join(', ')}</p><p className="muted small">{slotText('roles.review-help','Access combines these roles. Changes take effect within a few minutes.')}</p>
      {capabilities&&<p>Can manage: {[...new Set(selected.flatMap(role=>capabilities[role]||[]))].sort().join('; ')||'Own permitted workspace only'}</p>}
      <div className="company-role-controls"><button type="submit">Save roles</button><button type="button" className="secondary" onClick={()=>setReview(false)}>Back to editing</button></div>
    </section>}
  </form>;
}

export function OwnershipEditor({id,name,roles,revision,lastOwner,active,action,csrf}:{id:string;name:string;roles:string[];revision:number;lastOwner:boolean;active:boolean;action:string;csrf:string}) {
  const owner=roles.includes('company_owner');const [review,setReview]=useState(false);
  return <section aria-label={`Ownership of ${name}`}><h5>Company ownership</h5>
    <p className="muted small">{slotText('roles.owners-help','Owners control this company’s administration. Ownership does not grant access to other companies.')}</p>
    {owner&&lastOwner&&<p>Add another active company owner before removing this owner.</p>}
    {!review?<button type="button" className="secondary" disabled={owner?lastOwner:!active} onClick={()=>setReview(true)}>{owner?'Remove owner':'Add owner'}</button>:<form method="post" action={action}>
      <Csrf value={csrf}/><input type="hidden" name="membership" value={id}/><input type="hidden" name="expected_role_revision" value={revision}/><input type="hidden" name="enabled" value={String(!owner)}/>
      <p>{owner?'Remove Company owner from':'Add Company owner to'} {name}? {slotText('people.owner-retained', 'Other roles are retained.')}</p>
      {owner&&roles.length===1&&<p className="muted small">Removing your only role gives this account Member access.</p>}
      <label className="check"><input type="checkbox" name="acknowledged" value="true" required/> I confirm this ownership change</label>
      <div className="company-role-controls"><button type="submit">Confirm {owner?'removal':'owner assignment'}</button><button type="button" className="secondary" onClick={()=>setReview(false)}>Cancel</button></div>
    </form>}
  </section>;
}

export function InvitationRoles({catalog}:{catalog:[string,string][]}) {
  const [roles,setRoles]=useState(['member']);
  return <fieldset><legend>Invitation roles</legend><input type="hidden" name="roles" value={JSON.stringify(roles)}/>
    {catalog.filter(assignable).map(([value,label])=><label className="check" key={value}>
      <input type="checkbox" aria-label={`Invitation role ${label}`} checked={roles.includes(value)} onChange={event=>setRoles(old=>(event.target.checked?[...old,value]:old.filter(role=>role!==value)).sort())}/>{label}</label>)}
    {!roles.length&&<p role="alert">Choose at least one invitation role.</p>}
    <button type="submit" disabled={!roles.length}>Create invitation</button>
  </fieldset>;
}
