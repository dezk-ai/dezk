import {useContext,useEffect,useRef,useState} from 'react';
import {SectionFeedbackContext} from './section-feedback';
type Policy={revision:number|null;allowed_models:string[]|null;allowed_origins:string[]|null;can_manage:boolean;choices:{key:string;label:string}[]};

export function ModelAccess({csrf}:{csrf:string}){
 const [policy,setPolicy]=useState<Policy|null>(null),[restrictModels,setRestrictModels]=useState(false),[restrictOrigins,setRestrictOrigins]=useState(false),[models,setModels]=useState<string[]>([]),[origins,setOrigins]=useState(''),[busy,setBusy]=useState(false),[notice,setNotice]=useState(''),[error,setError]=useState('');
 // In a Security section, save feedback shows in the section's sticky header, and the drawn
 // policy is the baseline its unsaved-changes check compares the named fields with.
 const section=useContext(SectionFeedbackContext),form=useRef<HTMLFormElement>(null);
 useEffect(()=>{if(policy&&form.current)section?.baseline(form.current);},[policy]);
 const load=(value:Policy)=>{setPolicy(value);setRestrictModels(value.allowed_models!==null);setRestrictOrigins(value.allowed_origins!==null);setModels(value.allowed_models||value.choices.map(row=>row.key));setOrigins(value.allowed_origins?.join('\n')||'');};
 useEffect(()=>{let live=true;fetch('/company/model-access',{credentials:'same-origin',headers:{Accept:'application/json'}}).then(async response=>{
  if(response.status===404)return;if(!response.ok||response.redirected)throw new Error('Model security restrictions could not be loaded.');
  const value=await response.json();if(live&&Array.isArray(value.choices))load(value);
 }).catch(error=>{if(live)setError(error.message||'Model security restrictions could not be loaded.');});return()=>{live=false;};},[]);
 if(!policy)return error?<p role="alert">{error}</p>:null;
 return <section className="security-card" id="model-access" aria-labelledby="model-access-title"><div className="security-card-head"><h2 id="model-access-title">Model access restrictions</h2>
  <p className="muted small">Company administrators configure models. These security restrictions limit their selections and group assignments.</p></div>
  <form ref={form} onSubmit={async event=>{event.preventDefault();if(busy)return;setBusy(true);setError('');setNotice('');section?.clear();try{
   const response=await fetch('/company/model-access',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRFToken':csrf,Accept:'application/json'},body:JSON.stringify({expected_revision:policy.revision,allowed_models:restrictModels?models:null,allowed_origins:restrictOrigins?origins.split('\n').map(value=>value.trim()).filter(Boolean):null})});
   if(response.redirected||!response.headers.get('Content-Type')?.includes('application/json'))throw new Error('Sign in again, then review these restrictions again.');
   const value=await response.json();if(!response.ok)throw new Error(value.error||'Model restrictions were not saved.');load(value);const saved='Model restrictions saved. Takes effect within a few minutes.';if(section)section.notify('ok',saved);else setNotice(saved);
  }catch(error){const message=error instanceof Error?error.message:'Model restrictions were not saved.';if(section)section.notify('error',message);else setError(message);}finally{setBusy(false);}}}>
   <fieldset disabled={busy||!policy.can_manage}><legend>Company model ceiling</legend>
    <label className="check"><input type="checkbox" name="restrict_models" checked={restrictModels} onChange={event=>setRestrictModels(event.target.checked)}/> Restrict allowed models</label>
    {restrictModels&&<><p className="muted small">Selecting none blocks model use. Group settings cannot add a model outside this list.</p>{policy.choices.map(row=><label className="check" key={row.key}><input type="checkbox" name="model" value={row.key} checked={models.includes(row.key)} onChange={event=>setModels(old=>event.target.checked?[...old,row.key]:old.filter(key=>key!==row.key))}/>{row.label}</label>)}</>}
    <label className="check"><input type="checkbox" name="restrict_origins" checked={restrictOrigins} onChange={event=>setRestrictOrigins(event.target.checked)}/> Restrict registered provider origins</label>
    {restrictOrigins&&<><label>Approved provider origins<textarea name="allowed_origins" rows={3} value={origins} onChange={event=>setOrigins(event.target.value)} placeholder="https://api.openai.com"/></label><p className="muted small">Exact origins, one per line. This limits registered providers.</p></>}
    {policy.can_manage&&<button type="submit" disabled={busy}>{busy?'Saving…':'Save model restrictions'}</button>}
   </fieldset>
  </form>{notice&&<p role="status">{notice}</p>}{error&&<p role="alert">{error}</p>}
 </section>;
}
