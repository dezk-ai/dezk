import {createRoot} from 'react-dom/client';
import {createContext, useContext, useEffect, useId, useLayoutEffect, useRef, useState, type FormEvent, type ReactNode} from 'react';
import {ConnectorRow, type Status} from './connector-row';
import {ModelLogo} from './model-logo';
import {ModelPicker, type Snapshot as ModelsSnapshot} from './models';
import {Badge, badgeText, EFFORT_NAMES as effortNames, rateText} from './model-pill';
import {MODEL_PROVIDERS, providerOf} from './model-templates';
import {Slot, slotText, useSlot} from './slots';
import {clearDeferredListenerReady, consumeDeferredEvent, markDeferredListenerReady} from './deferred-events';
import {loadSetup} from './setup-todos';

type TuningProbe = {id:string; label:string; status:'passed'|'failed'|'skipped'; elapsed_ms:number; detail:string};
type TuningRecommendation = {field:string; label:string; current:string|boolean|number; recommended:string|boolean|number; changed:boolean; reason:string};
type TuningReport = {status:'completed'|'partial'|'failed'|'not-run'; message:string; rounds_run:number; elapsed_ms:number;
  probes:TuningProbe[]; recommendations:TuningRecommendation[]; advisories:string[]; suite_version?:number; config_fingerprint?:string};
type TuningState = {status:'tuned'|'recommendations'|'untuned'|'stale'|'unsupported'; needs_tuning:boolean; summary:string; pending_count:number; suite_version:number};
type PromptResult = {status:'passed'|'failed'|'not-run';response?:string;message?:string;code?:string;connection_error?:string;shortened?:boolean;tuning?:TuningReport};
type ModelRates = {input: number; output: number; cache_read?: number; cache_write?: number};
type Endpoint = {id: string; label: string; registration_label?:string; kind: string; kind_label: string; base_url: string; model: string;
  test_ok?:boolean|null; generation?:PromptResult|null; tuning?:{report:TuningReport; tested:string}|null; tuning_state?:TuningState;
  context_tokens: number; max_output_tokens: number; use_key: boolean; enabled: boolean; revision: number;
  effort?: string; efforts?: string[]; prompt_cache?: boolean; family?: string; families?: [string, string][]; reads_images?: boolean; round_limit?: number; run_seconds?: number; sampling?: Record<string,number>; sampling_offered?: boolean; strict_tool_rules?: boolean; skill_list?: string; compact_at?: number; cache_warmup?: boolean; check_ending?: boolean; x_search?: boolean; x_search_offered?: boolean; correction_limit?: number; rates?: ModelRates | null;
  selectable: boolean; reason: string; selected: boolean; digest: string; test_text: string; tested: string;
  key: null|{id:string;version:number;state:string;named_key?:string;name?:string}; registered: string;
  // An extension may add entries of the endpoint and show them with a model badge (Badge, badgeText).
  actions:{select:string;test:string;tune?:string;apply_tune?:string;enable:string;remove?:string}};
type Credential = null|{id:string;workspace:string;version:number;state:string;registered:string};
// ADR 0199: one named company key; versions rotate inside it.
export type NamedKey = {id:string;name:string;provider:Provider;provider_label:string;default:boolean;deletable?:boolean;managed?:boolean;state:'active'|'retired';
  version:number|null;key_id:string|null;workspace:string|null;registered:string;models:string[];stale_models:string[]};
type Provider = 'anthropic'|'openai'|'openai-api'|'aws-bedrock';
// The OpenAI API origin (workspaces/model_endpoint.py OPENAI_API_BASE). The
// server decides the key by the stored base URL; this only labels the form.
const OPENAI_API_HOST='api.openai.com';
export function isOpenAIAPI(value: string): boolean {
  let url: URL;
  try { url=new URL(value.trim()); } catch { return false; }
  return url.protocol==='https:' && url.hostname===OPENAI_API_HOST && (url.port===''||url.port==='443')
    && !url.username && !url.password && !url.search && !url.hash && ['','/','/v1','/v1/'].includes(url.pathname);
}
/** The API address as an admin types it and as calls use it. The server stores an OpenAI-compatible model's
 * origin and adds /v1 to each call, so showing the origin read as if a saved /v1 had not been kept (owner, 2026-11-13). */
export function apiAddress(kind: string, baseUrl: string): string {
  if (kind !== 'openai' || !baseUrl) return baseUrl;
  try {
    const parsed = new URL(baseUrl);
    if (parsed.pathname && parsed.pathname !== '/') return baseUrl.replace(/\/+$/, '');
  } catch { /* fall through */ }
  return baseUrl.replace(/\/+$/, '') + '/v1';
}
export function keyProvider(kind: string, baseUrl: string): Provider|null {
  if (kind==='anthropic') return 'anthropic';
  if (kind==='bedrock') return 'aws-bedrock';
  if (kind==='openai') return isOpenAIAPI(baseUrl) ? 'openai-api' : 'openai';
  return null;
}
type DiscoveredModel = {id:string; label:string; context_tokens:number|null; max_output_tokens:number|null};
export type ManagedAiSetup = {
  action: string;
  connect_start_action?: string;
  origin: string;
  portal_url: string;
  portal_label?: string;
  portal_tab?: string;
  portal_tab_label?: string;
  key_managed?: boolean;
  has_key: boolean;
  rates?: Record<string, ModelRates>;
  models: {enabled: boolean; model: string; exists?: boolean};
  voice: {mode: 'managed' | 'partial' | 'byok' | 'off'; dictation: boolean; read_aloud: boolean; dictation_managed?: boolean; read_aloud_managed?: boolean};
  web_search: {available: boolean; mode: 'managed' | 'byok' | 'off'; has_key: boolean; provider_label: string};
};
export type SetupSnapshot = {action: string; discover_action?: string; kinds: {value: string; label: string; description: string}[];
  draft?: {values:Record<string,string>;error:string}|null;
  bounds: {context: [number,number]; output: [number,number]; known_output?: Record<string,number>; rounds?: [number,number]; run_seconds?: [number,number]}; task: string;
  keys: Record<Provider,boolean>; can_register_keys: boolean; endpoints: Endpoint[]; provider_urls?: Record<string,string>;
  // null when this deployment offers no Dezk Managed AI.
  managed_ai?: ManagedAiSetup|null;
  model_rates?: Record<string, ModelRates>;
  credentials:Record<Provider,Credential>;model_keys?:NamedKey[];credential_actions:{register:string;disable:string;rebind?:string;rename?:string;default?:string;delete?:string};
  tests_offered:boolean};
function normalizeEndpointUrl(value: string): string {
  const trimmed = value.trim();
  if (!trimmed) return '';
  try {
    const parsed = new URL(trimmed);
    const path = parsed.pathname.replace(/\/+$/, '').replace(/\/v1$/, '');
    return `${parsed.protocol.toLowerCase()}//${parsed.host.toLowerCase()}${path}`;
  } catch {
    return '';
  }
}
export type ModelProviderSlotProps = {
  provider: string;
  managedAi?: ManagedAiSetup;
  csrf: string;
  refreshed: number;
  openManage: () => void;
};
const providerNames:Record<Provider,string>={anthropic:'Anthropic API key',openai:'OpenAI-compatible bearer key','openai-api':'OpenAI API key','aws-bedrock':'AWS Bedrock key'};
function formatUsdPerM(micro: number): string {
  const value = micro / 1e6;
  return '$' + (Number.isInteger(value) ? String(value) : value.toFixed(value < 1 && (micro % 10_000) !== 0 ? 3 : 2));
}
function formatRateSummary(rates: ModelRates): string {
  return `${rateText(rates)}${rates.cache_read ? ` · ${formatUsdPerM(rates.cache_read)} cache read` : ''}`;
}
function formatRateOption(rates: ModelRates): string {
  return `${formatUsdPerM(rates.input)} in / ${formatUsdPerM(rates.output)} out per M`;
}
// Menus name the provider, not the wire protocol.
const providerTypes:Record<Provider,string>={anthropic:'Anthropic (Claude)',openai:'Other service or your own server','openai-api':'OpenAI (GPT)','aws-bedrock':'AWS Bedrock (IAM / Access Key)'};
function Registration({data,csrf,editing,draft,initialProviderId,cancel}: {data: SetupSnapshot; csrf: string; editing?: Endpoint;draft?:SetupSnapshot["draft"];initialProviderId?:string;cancel:()=>void}) {
  // GUI sweep: a display name already in use replaces that model, so it asks first.
  const [replacing,setReplacing]=useState('');
  // A confirmation covers one submission of the name it confirmed.
  const confirmed=useRef('');
  const values=draft?.values;
  const errorRef=useRef<HTMLParagraphElement>(null);
  useEffect(()=>{if(draft?.error){errorRef.current?.focus();errorRef.current?.scrollIntoView({block:'nearest'});}},[draft]);
  const offered=new Set(data.kinds.map(item=>item.value));
  const providerUrl=(id:string,fallback:string)=>data.provider_urls?.[id] || fallback;
  // Owner, 2026-11-12: a provider first, then a popular model, which fills the connection.
  const savedKind=values?.kind || editing?.kind || '', savedUrl=values?.base_url ?? (editing ? apiAddress(editing.kind,editing.base_url) : '');
  const savedProvider=savedKind ? providerOf(savedKind,savedUrl,data.provider_urls) : '';
  // The preset sends a person to get a Dezk Managed AI key, so a deployment that does not offer the service hides it.
  const presetOffered=(id:string)=>id!=='dezk-managed-ai'||data.managed_ai!==null||savedProvider===id;
  const providers=MODEL_PROVIDERS.filter(item=>presetOffered(item.id)&&(offered.has(item.kind)||item.servers?.some(server=>offered.has(server.kind))));
  const presetProviderId=initialProviderId && providers.some(item=>item.id===initialProviderId) ? initialProviderId : undefined;
  const [providerId,setProviderId]=useState(savedProvider || presetProviderId || providers[0]?.id || 'own');
  const provider=MODEL_PROVIDERS.find(item=>item.id===providerId) || MODEL_PROVIDERS[MODEL_PROVIDERS.length-1];
  const [kind,setKind]=useState(savedKind || provider.kind);
  const [url,setUrl]=useState(savedKind ? savedUrl : providerUrl(provider.id,provider.url));
  const [model,setModel]=useState(values?.model ?? editing?.model ?? '');
  const [label,setLabel]=useState(values?.label ?? editing?.label ?? '');
  const named=useRef(Boolean(values?.label || editing));
  const [contextTokens,setContextTokens]=useState(values?.context_tokens ?? String(editing?.context_tokens ?? ''));
  const [outputTokens,setOutputTokens]=useState(values?.max_output_tokens ?? String(editing?.max_output_tokens ?? ''));
  const template=provider.models.find(item=>item.id===model);
  const [details,setDetails]=useState(Boolean(editing || draft?.error));
  // A known model's published output limit fills the field until the administrator types in it.
  const typed=useRef(Boolean(values?.max_output_tokens || editing));
  const [suggested,setSuggested]=useState(0);
  const clamp=(value:number,[low,high]:[number,number])=>Math.max(low,Math.min(high,value));
  function suggest(name:string,context:string){
    const id=name.toLowerCase().replaceAll('.','-');
    const known=Object.keys(data.bounds.known_output||{}).filter(key=>id.includes(key)).sort((a,b)=>b.length-a.length)[0];
    if(typed.current||!known)return;
    const room=/^\d+$/.test(context)?Number(context)-1:Infinity;
    const value=Math.max(data.bounds.output[0],Math.min(data.bounds.known_output![known],data.bounds.output[1],room));
    setOutputTokens(String(value));setSuggested(value);
  }
  function chooseProvider(id:string){
    const next=MODEL_PROVIDERS.find(item=>item.id===id)!;
    setProviderId(id);setKind(next.servers?.[0]?.kind ?? next.kind);setUrl(providerUrl(next.id,next.url));
    discoverSeq.current++;setDiscovered(null);setDiscoverNote(null);setDiscoverFilter('');setDiscovering(false);
    chooseModel(next.models[0]?.id ?? '',next);
    if(!next.models.length)setDetails(true);
  }
  function chooseModel(id:string,owner=provider){
    const picked=owner.models.find(item=>item.id===id);
    setModel(id);
    if(!picked){
      if(!named.current)setLabel('');
      setContextTokens('');setOutputTokens('');typed.current=false;setSuggested(0);
      setDetails(true);return;
    }
    if(!named.current)setLabel(picked.label);
    const context=clamp(picked.context,data.bounds.context);
    setContextTokens(String(context));
    const output=Math.min(clamp(picked.output ?? data.bounds.output[1],data.bounds.output),context-1);
    setOutputTokens(String(output));typed.current=false;setSuggested(picked.output?output:0);
  }
  const validLimits=/^\d+$/.test(contextTokens) && /^\d+$/.test(outputTokens)
    && Number(contextTokens)>=data.bounds.context[0] && Number(contextTokens)<=data.bounds.context[1]
    && Number(outputTokens)>=data.bounds.output[0] && Number(outputTokens)<=data.bounds.output[1]
    && Number(outputTokens)<Number(contextTokens);
  const keyed=keyProvider(kind,url);
  const requiredKey=kind==='anthropic' || kind==='bedrock';
  const [keyChoice,setKeyChoice]=useState('');
  const [discovered,setDiscovered]=useState<DiscoveredModel[]|null>(null);
  const [discovering,setDiscovering]=useState(false);
  const [discoverNote,setDiscoverNote]=useState<{text:string;error:boolean}|null>(null);
  const [discoverFilter,setDiscoverFilter]=useState('');
  const discoverSeq=useRef(0);
  useEffect(()=>{
    discoverSeq.current++;
    setDiscovered(null);setDiscoverNote(null);setDiscoverFilter('');setDiscovering(false);
  },[kind,url,keyChoice]);
  const query=discoverFilter.trim().toLowerCase();
  const filteredModels=(discovered||[]).filter(item=>!query||item.id.toLowerCase().includes(query)||item.label.toLowerCase().includes(query));
  async function loadModels(){
    if(!data.discover_action||discovering)return;
    const seq=++discoverSeq.current;
    setDiscovering(true);setDiscoverNote(null);
    const body=new FormData();
    body.set('csrfmiddlewaretoken',csrf);body.set('kind',kind);body.set('base_url',url);
    if(keyChoice && keyChoice!=='new')body.set('model_key',keyChoice);
    try{
      const response=await fetch(data.discover_action,{method:'POST',body,credentials:'same-origin',headers:{Accept:'application/json'}});
      const reply=await response.json();
      if(seq!==discoverSeq.current)return;
      if(reply?.outcome==='ok'&&Array.isArray(reply.models)){
        setDiscovered(reply.models);setDiscoverFilter('');
        setDiscoverNote({text:reply.models.length
          ? `Loaded ${reply.models.length} ${reply.models.length===1?'model':'models'} from the server.`
          : 'The server returned no models.',error:false});
      }else{
        setDiscovered(null);
        setDiscoverNote({text:String(reply?.message||'Could not load models from that server.'),error:reply?.outcome!=='unsupported'});
      }
    }catch{
      if(seq!==discoverSeq.current)return;
      setDiscovered(null);
      setDiscoverNote({text:'Could not load models from that server.',error:true});
    }finally{
      if(seq===discoverSeq.current)setDiscovering(false);
    }
  }
  function pickDiscovered(id:string){
    const picked=discovered?.find(item=>item.id===id);
    if(!picked)return;
    const preset=provider.models.find(item=>item.id===id);
    setModel(picked.id);
    if(!named.current)setLabel(picked.label||preset?.label||picked.id);
    let nextContext=contextTokens;
    const rawContext=picked.context_tokens ?? preset?.context;
    if(rawContext){
      const ctx=clamp(rawContext,data.bounds.context);
      nextContext=String(ctx);setContextTokens(nextContext);
    }
    const rawOutput=picked.max_output_tokens ?? preset?.output;
    if(rawOutput){
      const room=/^\d+$/.test(nextContext)?Number(nextContext)-1:data.bounds.output[1];
      const out=Math.min(clamp(rawOutput,data.bounds.output),room);
      setOutputTokens(String(out));typed.current=false;setSuggested(out);
    }else suggest(picked.id,nextContext);
    setDetails(true);
  }
  const server=provider.servers;
  const extraDiscovered=(discovered||[]).filter(item=>!provider.models.some(preset=>preset.id===item.id));
  const modelSelectValue=template || extraDiscovered.some(item=>item.id===model) ? model : '';
  const isManagedProvider=providerId==='dezk-managed-ai';
  const managedAuto=isManagedProvider && Boolean(data.managed_ai?.key_managed);
  const rateTable=isManagedProvider ? data.managed_ai?.rates : data.model_rates;
  const selectedRate=rateTable && model ? rateTable[model] : undefined;
  useEffect(()=>{if(!savedKind)chooseModel(provider.models[0]?.id ?? '');else if(!provider.models.length)setDetails(true);},[]);
  return <section className="model-add">{!editing && <p className="muted small">Choose a provider and a model. Adding a model keeps the company default and group choices unchanged.</p>}
    {draft?.error && <p ref={errorRef} tabIndex={-1} role="alert" className="model-choice-warning is-failed">Changes were not saved. {draft.error}</p>}
    <form method="post" action={data.action} id="model-endpoint-form" autoComplete="off" onSubmit={event=>{
      if(!validLimits){event.preventDefault();setDetails(true);return;}
      if(editing)return;
      const name=String(new FormData(event.currentTarget).get('label')||'').trim();
      const approved=confirmed.current===name;confirmed.current='';
      if(!approved&&data.endpoints.some(item=>item.label===name || item.registration_label===name)){event.preventDefault();setReplacing(name);}
    }}>
      <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>
      {(values?.endpoint || editing) && <input type="hidden" name="endpoint" value={values?.endpoint || editing!.id}/>}
      <input type="hidden" name="kind" value={kind}/>
      <label htmlFor="model-endpoint-provider">Provider</label>
      <select id="model-endpoint-provider" value={providerId} onChange={event=>chooseProvider(event.target.value)}>
        {providers.map(item=><option key={item.id} value={item.id}>{item.label}</option>)}
      </select><p className="muted small">{managedAuto
        ? 'Uses your company’s Dezk Managed AI credit balance automatically. Pick a model from the list or load models from the server.'
        : provider.help}</p>
      {server ? <><label htmlFor="model-endpoint-server">Server software</label>
        <select id="model-endpoint-server" value={kind} onChange={event=>{setKind(event.target.value);setUrl('');}}>
          {server.filter(item=>offered.has(item.kind)).map(item=><option key={item.kind} value={item.kind}>{item.label}</option>)}
        </select></>
      : provider.models.length>0 && <><label htmlFor="model-endpoint-template">Model</label>
        <select id="model-endpoint-template" value={modelSelectValue} onChange={event=>{const id=event.target.value;if(!id || provider.models.some(item=>item.id===id))chooseModel(id);else pickDiscovered(id);}}>
          {provider.models.map(item=><option key={item.id} value={item.id}>{item.label}{rateTable?.[item.id] ? ` — ${formatRateOption(rateTable[item.id])}` : ''}</option>)}
          {extraDiscovered.length>0 && <optgroup label="Loaded from server">
            {extraDiscovered.map(item=><option key={item.id} value={item.id}>{item.label && item.label!==item.id ? `${item.label} (${item.id})` : item.id}{rateTable?.[item.id] ? ` — ${formatRateOption(rateTable[item.id])}` : ''}</option>)}
          </optgroup>}
          <option value="">Other model…</option>
        </select></>}
      {selectedRate && <p className="muted small model-add-pricing" role="status"><strong>Pricing:</strong> {formatRateSummary(selectedRate)}{isManagedProvider ? ' · Dezk Managed AI' : ' · Estimated rate'}</p>}
      {data.discover_action && data.tests_offered && !editing && <div className="model-discover">
        <button type="button" className="secondary small" disabled={discovering || (kind!=='anthropic' && !url.trim())}
          onClick={()=>void loadModels()}>{discovering ? 'Loading models…' : 'Load models from server'}</button>
        {discoverNote && <p role={discoverNote.error ? 'alert' : 'status'} className={discoverNote.error ? 'model-choice-warning is-failed' : 'muted small'}>{discoverNote.text}</p>}
        {discovered && discovered.length>0 && <>
          <label htmlFor="model-endpoint-discover-filter">Filter loaded models</label>
          <input id="model-endpoint-discover-filter" type="search" value={discoverFilter} onChange={event=>setDiscoverFilter(event.target.value)}
            placeholder={`Search ${discovered.length} models by name or ID…`}/>
          <label htmlFor="model-endpoint-discover-pick">Loaded models ({filteredModels.length})</label>
          <select id="model-endpoint-discover-pick" value={filteredModels.some(item=>item.id===model) ? model : ''}
            onChange={event=>pickDiscovered(event.target.value)}>
            <option value="">Choose a loaded model…</option>
            {filteredModels.map(item=><option key={item.id} value={item.id}>{item.label && item.label!==item.id ? `${item.label} (${item.id})` : item.id}{rateTable?.[item.id] ? ` — ${formatRateOption(rateTable[item.id])}` : ''}</option>)}
          </select>
        </>}
      </div>}
      <label htmlFor="model-endpoint-label">Name shown to members</label><input id="model-endpoint-label" name="label" required maxLength={64}
        placeholder="Team assistant model" value={label} onChange={event=>{named.current=true;setLabel(event.target.value);}}/>
      <details className="model-connection" open={details} onToggle={event=>setDetails((event.target as HTMLDetailsElement).open)}>
        <summary>Connection details{template && !details ? ` · ${model}` : ''}</summary>
        <label htmlFor="model-endpoint-url">API address</label><input id="model-endpoint-url" name="base_url" type="url" required maxLength={253}
          value={url} onChange={event=>setUrl(event.target.value)} placeholder={kind==='openai' ? 'https://models.example.com/v1' : kind==='bedrock' ? 'https://bedrock-runtime.us-east-1.amazonaws.com' : 'https://models.example.com'}/>
        {kind==='openai' && <p className="muted small">An origin or a URL ending in /v1. Plain HTTP is available only for private IP addresses.</p>}
        {kind==='bedrock' && <p className="muted small">Regional AWS Bedrock runtime endpoint (for example, https://bedrock-runtime.us-east-1.amazonaws.com or bedrock-runtime-fips).</p>}
        <label htmlFor="model-endpoint-model">{kind==='llama-server' ? 'Model path' : 'Model ID'}</label>
        <input id="model-endpoint-model" name="model" required maxLength={512} value={model}
          onChange={event=>{setModel(event.target.value);suggest(event.target.value,contextTokens);}}
          placeholder={kind==='ollama' ? 'gemma4:26b' : kind==='openai' ? 'qwen3.8-flash-next' : kind==='bedrock' ? 'us.anthropic.claude-sonnet-4-5-20250929-v1:0' : ''}/>
      </details>
      {/* Owner, 2026-11-12: the limits stay in view; they are not connection details. */}
      <section className="model-limits" aria-labelledby="model-limits-heading">
        <h4 id="model-limits-heading">Token limits</h4>
        <label htmlFor="model-endpoint-context">Context window (tokens)</label><input id="model-endpoint-context" name="context_tokens" type="number" required min={data.bounds.context[0]} max={data.bounds.context[1]} value={contextTokens} onChange={event=>{setContextTokens(event.target.value);suggest(model,event.target.value);}} aria-describedby="model-context-help"/>
        <p id="model-context-help" className="muted small">Space for instructions, conversation history, tool results, and the response. Accepted range: {data.bounds.context[0].toLocaleString('en-US')}–{data.bounds.context[1].toLocaleString('en-US')} tokens.</p>
        <label htmlFor="model-endpoint-output">Maximum response (tokens)</label><input id="model-endpoint-output" name="max_output_tokens" type="number" required min={data.bounds.output[0]} max={Math.min(data.bounds.output[1],Number(contextTokens)-1)} value={outputTokens} onChange={event=>{typed.current=true;setSuggested(0);setOutputTokens(event.target.value);}} aria-describedby="model-output-help"/>
        {suggested>0 && String(suggested)===outputTokens && <p className="muted small" role="status">Suggested from the model’s published output limit. You can change it.</p>}
        <p id="model-output-help" className="muted small">Maximum tokens the model may generate in one step. This must be smaller than the context window. Accepted range: {data.bounds.output[0].toLocaleString('en-US')}–{data.bounds.output[1].toLocaleString('en-US')} tokens.</p>
        {/* The limits are checked as they are typed; no separate button. */}
        {contextTokens!=='' && outputTokens!=='' && <p role={validLimits?'status':'alert'} className={validLimits?'muted small':'model-choice-warning is-failed'}>{validLimits
          ? `Up to ${(Number(contextTokens)-Number(outputTokens)).toLocaleString('en-US')} tokens remain for input before other runtime reservations. Provider capacity is not verified.`
          : 'Enter whole numbers within the ranges above. Maximum response must be smaller than the context window.'}</p>}
        <p className="muted small">These are configured limits, not detected capacities. A template fills them from the model’s published limits; check them against your provider or server.</p>
      </section>
      {keyed && <KeyChoice key={editing ? keyed : `${keyed}:${providerId}`} data={data} provider={keyed} required={requiredKey}
        managedAuto={managedAuto} url={url} providerLabel={provider.label} editing={editing?.kind===kind ? editing : undefined}
        drafted={values?.kind===kind ? values : undefined} onChange={setKeyChoice}/>}
      {editing && editing.kind===kind && <Effort endpoint={editing} drafted={values?.effort}/>}
      {kind==='anthropic' || kind==='bedrock' ? <PromptCache editing={editing?.kind===kind ? editing : undefined} drafted={values?.prompt_cache} kind={kind}/>
        : <p className="muted small" id="model-prompt-cache-note">Prompt caching: OpenAI reuses the unchanged start of each request by itself, and a server you run does so when its software is set to. Dezk keeps that start the same from step to step, so there is nothing to switch here.</p>}
      {editing && editing.kind===kind && !!editing.families?.length && <BehavesLike endpoint={editing} drafted={values?.family}/>}
      {(kind==='openai' || kind==='llama-server' || kind==='bedrock') && <ReadsImages editing={editing?.kind===kind ? editing : undefined} drafted={values?.reads_images}/>}
      {editing && editing.kind===kind && kind!=='ollama' && data.bounds.rounds && data.bounds.run_seconds
        && <TurnLimits endpoint={editing} rounds={data.bounds.rounds} seconds={data.bounds.run_seconds} drafted={values}/>}
      {editing && editing.kind===kind && editing.sampling_offered && <Sampling endpoint={editing} drafted={values}/>}
      {editing && editing.kind===kind && <StrictToolRules endpoint={editing} drafted={values?.strict_tool_rules}/>}
      {editing && editing.kind===kind && <SkillList endpoint={editing} drafted={values?.skill_list}/>}
      {editing && editing.kind===kind && <CompactAt endpoint={editing} drafted={values?.compact_at}/>}
      {editing && editing.kind===kind && editing.sampling_offered && <CacheWarmup endpoint={editing} drafted={values?.cache_warmup}/>}
      {editing && editing.kind===kind && <CheckEnding endpoint={editing} drafted={values?.check_ending}/>}
      {kind==='openai' && ((editing && editing.kind===kind && editing.x_search_offered) || (!editing && /grok/i.test(model))) && <XSearch editing={editing?.kind===kind ? editing : undefined} drafted={values?.x_search}/>}
      {editing && editing.kind===kind && <CorrectionLimit endpoint={editing} drafted={values?.correction_limit}/>}
      <label className="check"><input type="checkbox" name="enabled" defaultChecked={values ? values.enabled==='on' : editing?.enabled ?? true}/> Available for selection</label>
      {!editing && data.tests_offered && <label className="check"><input type="checkbox" name="auto_tune" defaultChecked={values ? values.auto_tune==='on' : true}/> Tune settings automatically (runs up to 8 short prompts, max $1.00, and applies recommended behavior settings)</label>}
      {replacing ? <span className="room-confirm" role="group" aria-label="Confirm replacing a model" onKeyDown={event=>{if(event.key==='Escape'){event.preventDefault();event.stopPropagation();setReplacing('');}}}>
        <span className="small">A model named “{replacing}” is already registered. Adding this replaces its registration; agents using it switch to the new settings on their next turn.</span>
        <button type="button" className="secondary small-button danger" autoFocus onClick={event=>{confirmed.current=replacing;const form=event.currentTarget.form;setReplacing('');form?.requestSubmit();}}>Replace {replacing}</button>
        <button type="button" className="quiet small-button" onClick={()=>setReplacing('')}>Keep the existing model</button></span>
      : <div className="model-form-actions"><button type="submit" disabled={(requiredKey || managedAuto) && !keyChoice}>{editing ? 'Save changes' : 'Add model'}</button>
        <button type="button" className="secondary" onClick={cancel}>Cancel</button></div>}
      <p className="muted small">{editing ? 'The existing revision remains in history.' : 'Using an existing name replaces its registration, after you confirm. Other models are kept.'}</p>
    </form>
  </section>;
}
/** ADR 0199: the model's key: one of the company's keys of the derived type,
 * no key for a server without authentication, or a new key typed here. */
// The levels come from the server; it checks the choice again when it saves and when a turn starts.
function Effort({endpoint,drafted}:{endpoint:Endpoint;drafted?:string}) {
  const levels=endpoint.efforts ?? [];
  if(!levels.length)return <p className="muted small">{endpoint.kind==='anthropic'
    ? 'Effort: model default. Test the connection to list the effort levels this model accepts.'
    : 'Effort: model default. This model has no other effort level on this platform.'}</p>;
  const saved=drafted ?? endpoint.effort ?? '';
  return <><label htmlFor="model-endpoint-effort">Effort</label>
    <select id="model-endpoint-effort" name="effort" defaultValue={levels.includes(saved) ? saved : ''} aria-describedby="model-effort-help">
      <option value="">Model default</option>
      {levels.map(level=><option key={level} value={level}>{effortNames[level] ?? level}</option>)}
    </select>
    <p id="model-effort-help" className="muted small">How much the model thinks before it answers. A higher level can give better answers and costs more tokens and time. Only the levels this model accepts are listed.</p></>;
}

// ADR 0289: the card's read-only caching line. Anthropic and Bedrock have a switch; the OpenAI API caches a
// repeated request start by itself, and a self-hosted server caches as its own configuration says.
function cacheText(endpoint:Endpoint) {
  if(endpoint.kind==='anthropic' || endpoint.kind==='bedrock')return endpoint.prompt_cache===false ? 'off' : 'on';
  return endpoint.kind==='openai' && endpoint.base_url.replace(/\/+$/,'').startsWith('https://api.openai.com') ? 'automatic (OpenAI)' : 'on your server';
}

// ADR 0289: Anthropic and Bedrock cache only what the request marks; other providers cache by themselves.
function PromptCache({editing,drafted,kind='anthropic'}:{editing?:Endpoint;drafted?:string;kind?:string}) {
  const saved=drafted ? drafted : editing?.prompt_cache===false ? 'off' : 'on';
  return <><label htmlFor="model-endpoint-prompt-cache">Prompt caching</label>
    <select id="model-endpoint-prompt-cache" name="prompt_cache" defaultValue={saved} aria-describedby="model-prompt-cache-help">
      <option value="on">On</option><option value="off">Off</option>
    </select>
    <p id="model-prompt-cache-help" className="muted small">Reuses the unchanged start of each request for five minutes, so the later steps of an agent's turn cost less and start sooner. {kind==='bedrock' ? 'AWS Bedrock' : 'Anthropic'} keeps the cached state in memory only and keeps each company's cache separate. Changing this needs no new test.</p></>;
}

// ADR 0289: an Anthropic model always reads images; another model only when it can and the admin says so.
function ReadsImages({editing,drafted}:{editing?:Endpoint;drafted?:string}) {
  const saved=drafted ? drafted : editing?.reads_images ? 'on' : 'off';
  return <><label htmlFor="model-endpoint-images">Reads images</label>
    <select id="model-endpoint-images" name="reads_images" defaultValue={saved} aria-describedby="model-images-help">
      <option value="off">Off</option><option value="on">On</option>
    </select>
    <p id="model-images-help" className="muted small">Turn this on only for a model that accepts images, such as GPT-6 or a vision model on your server. The model then sees the images attached to the message it answers and the images that its image tool reads. Changing this needs no new test.</p></>;
}

// ADR 0289: how many steps and how long one turn with this model may take; empty keeps the tested default.
function TurnLimits({endpoint,rounds,seconds,drafted}:{endpoint:Endpoint;rounds:[number,number];seconds:[number,number];drafted?:Record<string,string>}) {
  const saved=(field:'round_limit'|'run_seconds')=>drafted?.[field] ?? (endpoint[field] ? String(endpoint[field]) : '');
  return <><label htmlFor="model-endpoint-rounds">Step limit</label>
    <input id="model-endpoint-rounds" name="round_limit" type="number" min={rounds[0]} max={rounds[1]} placeholder="Default" defaultValue={saved('round_limit')} aria-describedby="model-turn-limits-help"/>
    <label htmlFor="model-endpoint-run-seconds">Run time (seconds)</label>
    <input id="model-endpoint-run-seconds" name="run_seconds" type="number" min={seconds[0]} max={seconds[1]} placeholder="Default" defaultValue={saved('run_seconds')} aria-describedby="model-turn-limits-help"/>
    <p id="model-turn-limits-help" className="muted small">The most model steps and seconds one agent turn with this model may take, from {rounds[0]} to {rounds[1]} steps and {seconds[0]} to {seconds[1]} seconds. Leave a field empty to keep the default Dezk tested for this model. A change applies from the next turn and needs no new test.</p></>;
}

// ADR 0289: Hermes's tool-use enforcement and execution discipline, per model (owner, 2026-11-15).
function StrictToolRules({endpoint,drafted}:{endpoint:Endpoint;drafted?:string}) {
  const saved=drafted ? drafted : endpoint.strict_tool_rules===false ? 'off' : 'on';
  return <><label htmlFor="model-endpoint-strict-tools">Strict tool rules</label>
    <select id="model-endpoint-strict-tools" name="strict_tool_rules" defaultValue={saved} aria-describedby="model-strict-tools-help">
      <option value="on">On</option><option value="off">Off</option>
    </select>
    <p id="model-strict-tools-help" className="muted small">Extra instructions that make a model use its tools instead of describing what it would do, and check its work before it answers. They add about 6 KB to every request. New thinking Claude and OpenAI Responses models start with them off; keep them on only for models that stop early or skip tools. Changing this needs no new test.</p></>;
}

// ADR 0289: how a model sees the skills it may read.
function SkillList({endpoint,drafted}:{endpoint:Endpoint;drafted?:string}) {
  const saved=drafted ? drafted : endpoint.skill_list==='matches' ? 'matches' : 'described';
  return <><label htmlFor="model-endpoint-skill-list">Skill list</label>
    <select id="model-endpoint-skill-list" name="skill_list" defaultValue={saved} aria-describedby="model-skill-list-help">
      <option value="described">Full list</option><option value="matches">Names plus matches</option>
    </select>
    <p id="model-skill-list-help" className="muted small">Full list shows the model every skill with its description, about 8 KB in every request. Names plus matches shows only the names, and describes the few skills that match each message. A small self-hosted model finds the right skill more often with names plus matches; large models do well with the full list. Changing this needs no new test.</p></>;
}

// ADR 0290: when a long conversation is summarized, as a share of the context window.
function CompactAt({endpoint,drafted}:{endpoint:Endpoint;drafted?:string}) {
  const saved=drafted!==undefined ? drafted : endpoint.compact_at ? String(endpoint.compact_at) : '';
  return <><label htmlFor="model-endpoint-compact-at">Compact at (% of context window)</label>
    <input id="model-endpoint-compact-at" name="compact_at" type="number" min={20} max={95} step={1} defaultValue={saved} placeholder="Default" aria-describedby="model-compact-at-help"/>
    <p id="model-compact-at-help" className="muted small">When a conversation's history reaches this share of the model's context window, its older messages are summarized, and the summary and the newest messages go to the model. From 20 to 95; leave it empty for the Dezk default of 75. Changing this needs no new test.</p></>;
}

// ADR 0289 section 8: a warm-up request that keeps a self-hosted server's prompt cache between turns.
function CacheWarmup({endpoint,drafted}:{endpoint:Endpoint;drafted?:string}) {
  const saved=drafted ? drafted : endpoint.cache_warmup ? 'on' : 'off';
  return <><label htmlFor="model-endpoint-cache-warmup">Cache warm-up</label>
    <select id="model-endpoint-cache-warmup" name="cache_warmup" defaultValue={saved} aria-describedby="model-cache-warmup-help">
      <option value="off">Off</option><option value="on">On</option>
    </select>
    <p id="model-cache-warmup-help" className="muted small">Before each reply, Dezk sends this model one short request that ends at the member's message, so the server can reuse its prompt cache on the next turn instead of processing the whole conversation again. It helps models with sliding-window or hybrid attention on Ollama or llama.cpp, such as Gemma 2–4, gpt-oss, Llama 4, Qwen3-Next and Kimi Linear. Models with full attention, such as DeepSeek V3, Kimi K2 and most Qwen3 models, reuse their cache without it, so leave it off for them. If the server's log shows “forcing full prompt re-processing” on every turn, turn it on. It adds one small request each turn. Changing this needs no new test.</p></>;
}

// Owner, 2026-11-17: a check before a tool turn ends early, for a model that stops between steps.
function CheckEnding({endpoint,drafted}:{endpoint:Endpoint;drafted?:string}) {
  const saved=drafted ? drafted : endpoint.check_ending ? 'on' : 'off';
  return <><label htmlFor="model-endpoint-check-ending">Check before ending</label>
    <select id="model-endpoint-check-ending" name="check_ending" defaultValue={saved} aria-describedby="model-check-ending-help">
      <option value="off">Off</option><option value="on">On</option>
    </select>
    <p id="model-check-ending-help" className="muted small">Some models, such as Qwen 3.8, reply with a progress line between steps and so end the turn before the work is done. With this on, when the agent has used tools and ends with text before half its step limit, Dezk sends the model one short check without tools: is the work finished? Only when the check says that work is still open does Dezk ask the agent to continue, up to the turn's correction limit (default three). A finished reply costs one short check, not an extra step. Leave it off for models that finish on their own. Changing this needs no new test.</p></>;
}

function XSearch({editing,drafted}:{editing?:Endpoint;drafted?:string}) {
  const saved=drafted ? drafted : editing?.x_search ? 'on' : 'off';
  return <><label htmlFor="model-endpoint-x-search">Built-in X search</label>
    <select id="model-endpoint-x-search" name="x_search" defaultValue={saved} aria-describedby="model-x-search-help">
      <option value="off">Off</option><option value="on">On</option>
    </select>
    <p id="model-x-search-help" className="muted small">Lets this Grok model search live posts, threads, and accounts on X through the server-side x_search tool over the Responses API. Use only with xAI (api.x.ai) or a compatible gateway serving Grok over /v1/responses. Changing this switches the wire format and requires a new test.</p></>;
}

// Owner, 2026-11-19: the most times Dezk asks this model to finish its work in one turn.
function CorrectionLimit({endpoint,drafted}:{endpoint:Endpoint;drafted?:string}) {
  const saved=drafted!==undefined ? drafted : endpoint.correction_limit ? String(endpoint.correction_limit) : '';
  return <><label htmlFor="model-endpoint-correction-limit">Maximum corrections per turn</label>
    <input id="model-endpoint-correction-limit" name="correction_limit" type="number" min={1} max={99} step={1} defaultValue={saved} placeholder="No limit" aria-describedby="model-correction-limit-help"/>
    <p id="model-correction-limit-help" className="muted small">When the ending check says work is still open, or the model writes a tool call as plain text, Dezk asks it to continue. Set the most times Dezk asks in one turn; after that Dezk asks for one final answer without tools. From 1 to 99; leave it empty for no extra limit. Changing this needs no new test.</p></>;
}

// ADR 0289: the sampling of a self-hosted model; an empty field keeps the default Dezk tested.
const samplingFields:[string,string,number,number,number][]=[['temperature','Temperature',0,2,0.05],['top_p','Top-p',0,1,0.01],
  ['top_k','Top-k',1,1000,1],['min_p','Min-p',0,1,0.01],['presence_penalty','Presence penalty',-2,2,0.1]];
function Sampling({endpoint,drafted}:{endpoint:Endpoint;drafted?:Record<string,string>}) {
  const saved=(name:string)=>drafted?.[`sampling_${name}`] ?? (endpoint.sampling?.[name]!==undefined ? String(endpoint.sampling[name]) : '');
  return <details className="model-sampling" open={!!Object.keys(endpoint.sampling ?? {}).length || undefined}>
    <summary>Advanced sampling</summary>
    {samplingFields.map(([name,label,min,max,step])=><span key={name}><label htmlFor={`model-endpoint-${name}`}>{label}</label>
      <input id={`model-endpoint-${name}`} name={`sampling_${name}`} type="number" min={min} max={max} step={step} placeholder="Default" defaultValue={saved(name)} aria-describedby="model-sampling-help"/></span>)}
    <p id="model-sampling-help" className="muted small">How your server picks each word of a response. Leave a field empty to keep the default Dezk tested for this model. A lower temperature gives steadier answers. A change applies from the next turn and needs no new test.</p>
  </details>;
}

// ADR 0289: a model name Dezk has no settings for runs with plain defaults unless it behaves like a known one.
function BehavesLike({endpoint,drafted}:{endpoint:Endpoint;drafted?:string}) {
  const choices=endpoint.families ?? [];
  const saved=drafted ?? endpoint.family ?? '';
  return <><label htmlFor="model-endpoint-family">Behaves like</label>
    <select id="model-endpoint-family" name="family" defaultValue={choices.some(([key])=>key===saved) ? saved : ''} aria-describedby="model-family-help">
      <option value="">Default (plain settings)</option>
      {choices.map(([key,label])=><option key={key} value={key}>{label}</option>)}
    </select>
    <p id="model-family-help" className="muted small">Dezk has no settings for this model name. Choose the model it is most like to use that model's tested settings for tools, rounds and instructions. Changing this needs no new test.</p></>;
}

function BedrockCredentialFields({fieldName,idPrefix,resetKey}:{fieldName:'api_key'|'new_key';idPrefix:string;resetKey?:string|number}) {
  const rootRef=useRef<HTMLDivElement>(null);
  const roleRef=useRef<HTMLInputElement>(null);
  const secretRef=useRef<HTMLInputElement>(null);
  const tokenRef=useRef<HTMLInputElement>(null);
  const [accessKeyId,setAccessKeyId]=useState('');
  const [roleArn,setRoleArn]=useState('');
  const [externalId,setExternalId]=useState('');
  const valuesRef=useRef({accessKeyId,roleArn,externalId});
  valuesRef.current={accessKeyId,roleArn,externalId};
  useEffect(()=>{
    valuesRef.current={accessKeyId:'',roleArn:'',externalId:''};
    if(secretRef.current)secretRef.current.value='';
    if(tokenRef.current)tokenRef.current.value='';
    setAccessKeyId('');setRoleArn('');setExternalId('');
  },[resetKey]);
  useEffect(()=>{
    const form=rootRef.current?.closest('form');
    if(!form)return;
    const onFormData=(event:FormDataEvent)=>{
      const {accessKeyId:id,roleArn:role,externalId:ext}=valuesRef.current;
      const secret=(secretRef.current?.value??'').trim();
      const token=(tokenRef.current?.value??'').trim();
      const payload:Record<string,string>={
        mode:'access_key',
        access_key_id:id.trim(),
        secret_access_key:secret,
      };
      if(token)payload.session_token=token;
      if(role.trim())payload.role_arn=role.trim();
      if(ext.trim())payload.external_id=ext.trim();
      event.formData.set(fieldName,JSON.stringify(payload));
    };
    const clearSecrets=()=>{
      if(secretRef.current)secretRef.current.value='';
      if(tokenRef.current)tokenRef.current.value='';
    };
    const clearAll=()=>{
      clearSecrets();
      valuesRef.current={accessKeyId:'',roleArn:'',externalId:''};
      setAccessKeyId('');setRoleArn('');setExternalId('');
    };
    form.addEventListener('formdata',onFormData);
    form.addEventListener('platform:clear-secrets',clearSecrets);
    form.addEventListener('reset',clearAll);
    return()=>{
      form.removeEventListener('formdata',onFormData);
      form.removeEventListener('platform:clear-secrets',clearSecrets);
      form.removeEventListener('reset',clearAll);
    };
  },[fieldName]);
  useEffect(()=>{
    if(!roleRef.current)return;
    roleRef.current.setCustomValidity(externalId.trim()&&!roleArn.trim() ? 'Enter an IAM Role ARN when using an External ID.' : '');
  },[roleArn,externalId]);
  return <div ref={rootRef} className="bedrock-credentials">
    <label htmlFor={`${idPrefix}-access-key-id`}>Access Key ID</label>
    <input id={`${idPrefix}-access-key-id`} type="text" required minLength={16} maxLength={128} autoComplete="off" spellCheck={false}
      placeholder="AKIA..." value={accessKeyId} onChange={event=>setAccessKeyId(event.target.value)}/>
    <label htmlFor={`${idPrefix}-secret-access-key`}>Secret Access Key</label>
    <input ref={secretRef} id={`${idPrefix}-secret-access-key`} type="password" required minLength={1} maxLength={1024} autoComplete="new-password" spellCheck={false}/>
    <label htmlFor={`${idPrefix}-session-token`}>Session Token (optional)</label>
    <input ref={tokenRef} id={`${idPrefix}-session-token`} type="password" maxLength={4096} autoComplete="new-password" spellCheck={false}
      placeholder="For temporary STS credentials"/>
    <label htmlFor={`${idPrefix}-role-arn`}>IAM Role ARN (optional)</label>
    <input ref={roleRef} id={`${idPrefix}-role-arn`} type="text" required={Boolean(externalId.trim())} minLength={externalId.trim()?20:undefined} maxLength={2048} autoComplete="off" spellCheck={false}
      placeholder="arn:aws:iam::123456789012:role/BedrockAccess" value={roleArn} onChange={event=>setRoleArn(event.target.value)}/>
    <label htmlFor={`${idPrefix}-external-id`}>External ID (optional)</label>
    <input id={`${idPrefix}-external-id`} type="text" minLength={externalId.trim()?2:undefined} maxLength={1224} autoComplete="off" spellCheck={false}
      placeholder="Optional STS AssumeRole external ID" value={externalId} onChange={event=>setExternalId(event.target.value)}/>
  </div>;
}

function KeyChoice({data,provider,required,managedAuto=false,url,providerLabel,editing,drafted,onChange}: {data:SetupSnapshot;provider:Provider;required:boolean;
  managedAuto?:boolean;url?:string;providerLabel?:string;editing?:Endpoint;drafted?:Record<string,string>;onChange:(value:string)=>void}) {
  const keys=(data.model_keys||[]).filter(key=>key.provider===provider);
  const usable=keys.filter(key=>key.state==='active');
  const bound=editing?.key?.named_key;
  const targetUrl=normalizeEndpointUrl(url||'');
  const matchedEndpointKey=targetUrl ? data.endpoints.find(ep=>keyProvider(ep.kind,ep.base_url)===provider
    && normalizeEndpointUrl(ep.base_url)===targetUrl && usable.some(key=>key.id===ep.key?.named_key))?.key?.named_key : undefined;
  const normalizedLabel=(providerLabel||'').trim().toLowerCase();
  const matchedNameKey=normalizedLabel ? usable.find(key=>key.name.trim().toLowerCase()===normalizedLabel)?.id : undefined;
  const managedActiveKey=usable.find(key=>key.managed)?.id ?? matchedNameKey ?? matchedEndpointKey ?? '';
  const boundIsManaged=Boolean(bound && (usable.some(key=>key.id===bound && key.managed) || bound===managedActiveKey));
  const managedChoice=boundIsManaged ? (bound ?? '') : managedActiveKey;
  const autoChoice=matchedEndpointKey ?? matchedNameKey ?? usable.find(key=>key.default)?.id ?? usable[0]?.id ?? (required && data.can_register_keys ? 'new' : '');
  const initial=drafted?.model_key!==undefined ? drafted.model_key : editing ? (bound ?? '') : autoChoice;
  const [choice,setChoice]=useState(initial);
  const userPicked=useRef(false);
  useEffect(()=>{
    if(editing || drafted?.model_key!==undefined || userPicked.current)return;
    setChoice(autoChoice);
  },[autoChoice,editing,drafted?.model_key]);
  const effectiveChoice=managedAuto ? managedChoice : choice;
  useEffect(()=>onChange(effectiveChoice),[effectiveChoice]);
  if(managedAuto){
    return <section className="model-auth" id="model-endpoint-managed-auth"><h4>Authentication</h4>
      {managedChoice && <input type="hidden" name="model_key" value={managedChoice}/>}
      <p className="muted small">{managedChoice
        ? 'Authenticated automatically with your company’s Dezk Managed AI credit balance. No separate API key is needed.'
        : 'Set up Dezk Managed AI first to add hosted models without an API key.'}</p>
    </section>;
  }
  const retiredBound=keys.find(key=>key.id===bound && key.state!=='active');
  return <section className="model-auth"><h4>Authentication</h4>
    <label htmlFor="model-endpoint-key">{providerTypes[provider]} key</label>
    <select id="model-endpoint-key" name="model_key" value={choice} onChange={event=>{userPicked.current=true;setChoice(event.target.value);}}>
      {!required && <option value="">No key (server without authentication)</option>}
      {required && !usable.length && !data.can_register_keys && <option value="">No key available</option>}
      {usable.map(key=><option key={key.id} value={key.id}>{key.name}{key.default?' (default)':''}</option>)}
      {retiredBound && <option value={retiredBound.id}>{retiredBound.name} (retired)</option>}
      {data.can_register_keys && <option value="new">Add a new key…</option>}
    </select>
    {choice==='new' ? <div className="model-new-key">
      <label htmlFor="model-endpoint-new-key-name">Key name</label>
      <input id="model-endpoint-new-key-name" name="new_key_name" required maxLength={64} defaultValue={drafted?.new_key_name||''} placeholder={provider==='openai' ? 'Team vLLM' : provider==='aws-bedrock' ? 'Bedrock production' : 'Production'}/>
      {provider==='aws-bedrock' ? <BedrockCredentialFields fieldName="new_key" idPrefix="model-endpoint-new-key" resetKey={provider}/>
        : <><label htmlFor="model-endpoint-new-key">{provider==='openai' ? 'Bearer key' : 'API key'}</label>
          <input id="model-endpoint-new-key" name="new_key" type="password" required minLength={provider==='anthropic'?20:1} maxLength={4096} autoComplete="new-password" spellCheck={false}/></>}
      <p className="muted small">{slotText('model.key-storage', 'The key is kept on the host, outside members\' computers, when you save. It is never shown again.')}</p></div>
    : <p className="muted small">{choice ? 'Each model uses its own choice of company key. Rotating a key changes only the models that use it. Saving connection changes uses the key’s current version.' : required ? `Add ${provider==='aws-bedrock'?'an AWS Bedrock':'an Anthropic'} key to use this model.` : 'Requests go to the server without an Authorization header.'}</p>}
    {retiredBound && choice===retiredBound.id && <p className="model-choice-warning">This key is retired. A name-only change keeps it. To change the connection, rotate the key or choose another.</p>}
    {!data.can_register_keys && <p className="muted small">Saving API keys isn't set up for your company. Ask whoever runs Dezk for your company.</p>}
  </section>;
}
/** ADR 0199: form to register a new named company key (inline inside a provider card or from the toolbar). */
function AddKeyRow({data,csrf,list,initialProvider='openai',open=false,cancel}: {data:SetupSnapshot;csrf:string;list:string;initialProvider?:Provider;open?:boolean;cancel?:()=>void}) {
  const keys=(data.model_keys||[]).filter(key=>!(data.managed_ai?.key_managed && key.managed));
  const [addProvider,setAddProvider]=useState<Provider>(initialProvider);
  useEffect(()=>{setAddProvider(initialProvider);},[initialProvider]);
  return <ConnectorRow id="model-key-add-section" list={list} name="Add a key" glyph="+" open={open} status={{text:keys.length?'Keep one key for each server or provider account':'No company keys yet',tone:'off'}}>
      <BoxNotice box="model-key-add-section"/>
      <p className="muted small">Each model uses one of these keys. A company can keep several keys of each type, for example one for each private server or provider account. Rotating or retiring a key changes only the models that use it. The default key of a type is preselected for new models and serves platform routes that have no model key. Secrets are never displayed or stored in browser state.</p>
      <form method="post" action={data.credential_actions.register} id="model-key-add-form" autoComplete="off" onReset={()=>setAddProvider(initialProvider)}>
        <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>
        <label htmlFor="model-key-add-type">Key type</label><select id="model-key-add-type" name="provider" value={addProvider} onChange={event=>setAddProvider(event.target.value as Provider)}>
          {(['anthropic','openai-api','openai','aws-bedrock'] as Provider[]).map(provider=><option key={provider} value={provider}>{providerTypes[provider]}</option>)}</select>
        <label htmlFor="model-key-add-name">Key name</label><input id="model-key-add-name" name="name" required maxLength={64} placeholder={addProvider==='aws-bedrock' ? 'Bedrock production' : 'Team vLLM'}/>
        {addProvider==='aws-bedrock' ? <BedrockCredentialFields fieldName="api_key" idPrefix="model-key-add" resetKey={addProvider}/>
          : <><label htmlFor="model-key-add-secret">Secret</label><input id="model-key-add-secret" name="api_key" type="password" required maxLength={4096} autoComplete="new-password" spellCheck={false}/></>}
        <div className="model-card-actions">
          <button type="submit">Add key</button>
          {cancel&&<button type="button" className="secondary" onClick={cancel}>Cancel</button>}
        </div>
      </form></ConnectorRow>;
}
const keyStatus=(named:NamedKey):Status=>{
  const facts=[named.provider_label,...named.default?['default']:[],named.state==='active'?`version ${named.version}`:'retired'].join(' · ');
  return named.stale_models.length>0?{text:`${facts} · ${named.stale_models.length===1?'1 model needs':`${named.stale_models.length} models need`} the new version`,tone:'warn'}
    :{text:facts,tone:named.state==='active'?'ok':'off'};
};
function NamedKeyRow({named,data,csrf,list,reopen}: {named:NamedKey;data:SetupSnapshot;csrf:string;list:string;reopen:string}) {
  const [rotating,setRotating]=useState(false);
  const [renaming,setRenaming]=useState(false);
  const [deleting,setDeleting]=useState(false);
  useEffect(()=>{setRotating(false);setRenaming(false);setDeleting(false);},[named.version,named.name,named.state]);
  const id=`model-key-${named.id}`;
  return <ConnectorRow id={id} list={list} name={named.name} glyph={named.name.trim().charAt(0).toUpperCase()} label={named.name} status={keyStatus(named)} open={named.stale_models.length>0||reopen===id}>
    <BoxNotice box={id}/>
    <dl className="model-facts"><div><dt>Type</dt><dd>{named.provider_label}</dd></div>
      <div><dt>Status</dt><dd>{named.state==='active'?`Active, version ${named.version}`:'Retired'}</dd></div>
      {named.key_id&&<div><dt>Key label</dt><dd>{named.key_id}</dd></div>}
      {named.registered&&<div><dt>Registered</dt><dd>{named.registered}</dd></div>}
      <div><dt>Used by</dt><dd>{named.models.length?named.models.join(', '):'No models'}</dd></div></dl>
    {named.stale_models.length>0 && data.credential_actions.rebind && named.state==='active' &&
      <form method="post" action={data.credential_actions.rebind} className="model-key-rebind"><input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>
        <input type="hidden" name="model_key" value={named.id}/>
        <p className="model-choice-warning">{named.stale_models.join(', ')} still {named.stale_models.length===1?'uses':'use'} an earlier version and {named.stale_models.length===1?'is':'are'} unavailable.</p>
        <button type="submit">Save {named.stale_models.length===1?'this model':`these ${named.stale_models.length} models`} with the new version</button></form>}
    <div className="model-card-actions">
      <button type="button" className="secondary" aria-expanded={rotating} onClick={()=>setRotating(value=>!value)}>Rotate key</button>
      {data.credential_actions.rename&&<button type="button" className="secondary" aria-expanded={renaming} onClick={()=>setRenaming(value=>!value)}>Rename</button>}
      {!named.default&&named.state==='active'&&data.credential_actions.default&&<form method="post" action={data.credential_actions.default}>
        <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/><input type="hidden" name="model_key" value={named.id}/>
        <button className="secondary" type="submit" aria-label={`Make ${named.name} the default ${named.provider_label} key`}>Make default</button></form>}
      {named.state==='active'&&<form method="post" action={data.credential_actions.disable}><input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>
        <input type="hidden" name="model_key" value={named.id}/><button className="secondary danger" type="submit" aria-label={`Retire ${named.name}`}>Retire key</button></form>}
      {/* Delete for a key that no model uses and that is not the default; the row keeps its history. */}
      {named.deletable&&data.credential_actions.delete&&!deleting&&<button type="button" className="secondary danger"
        aria-label={`Delete ${named.name}`} onClick={()=>setDeleting(true)}>Delete key</button>}
    </div>
    {deleting&&data.credential_actions.delete&&<form method="post" action={data.credential_actions.delete} className="room-confirm"
      role="group" aria-label={`Confirm deleting ${named.name}`}>
      <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/><input type="hidden" name="model_key" value={named.id}/>
      <span className="small">Delete {named.name}? Its secret is retired and it leaves the key list. Its name can be used again. Past model history still shows it as a deleted key.</span>
      <button type="submit" className="secondary small-button danger">Delete {named.name}</button>
      <button type="button" className="quiet small-button" onClick={()=>setDeleting(false)}>Keep the key</button></form>}
    {!named.deletable&&data.credential_actions.delete&&<p className="muted small">{named.default
      ? 'To delete this key, make another key the default first.'
      : `To delete this key, choose another key for ${named.models.join(', ')} first.`}</p>}
    {renaming && data.credential_actions.rename && <form method="post" action={data.credential_actions.rename} aria-label={`Rename ${named.name}`}>
      <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/><input type="hidden" name="model_key" value={named.id}/>
      <label htmlFor={`model-key-${named.id}-name`}>New name for {named.name}</label>
      <input id={`model-key-${named.id}-name`} name="name" required maxLength={64} defaultValue={named.name}/>
      <p className="muted small">A name change does not change the key or the models that use it.</p>
      <button type="submit">Save name</button></form>}
    {rotating && <form method="post" action={data.credential_actions.register} autoComplete="off" aria-label={`Rotate ${named.name}`}>
      <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/><input type="hidden" name="model_key" value={named.id}/>
      {named.provider==='aws-bedrock'
        ? <BedrockCredentialFields fieldName="api_key" idPrefix={`model-key-${named.id}`} resetKey={named.version ?? 0}/>
        : <><label htmlFor={`model-key-${named.id}-secret`}>New secret for {named.name}</label>
          <input id={`model-key-${named.id}-secret`} name="api_key" type="password" required minLength={named.provider==='anthropic'?20:1} maxLength={4096} autoComplete="new-password" spellCheck={false}/></>}
      <p className="muted small">The new version is stored first; then the previous version is retired. Models on the previous version stay unavailable until you save them with the new version.</p>
      <button type="submit">Save new version</button></form>}
  </ConnectorRow>;
}

/* GUI sweep: the badge says what the body says; "Enabled" over a retired key read as usable. */
export function endpointState(endpoint: Pick<Endpoint,'selected'|'enabled'|'selectable'>) {
  return endpoint.selected ? 'Company default' : !endpoint.enabled ? 'Disabled' : !endpoint.selectable ? 'Unavailable' : 'Enabled';
}
function tuningStatusLabel(endpoint: Endpoint): string {
  const state = endpoint.tuning_state;
  if (!state || state.status === 'unsupported') return '';
  if (state.status === 'tuned') return 'Tuned';
  if (state.status === 'stale') return 'Needs re-tuning';
  if (state.status === 'recommendations') {
    return state.pending_count === 1 ? '1 tuning suggestion' : `${state.pending_count} tuning suggestions`;
  }
  return 'Not tuned';
}
const endpointStatus=(endpoint:Endpoint):Status=>{
  const state=endpointState(endpoint),failed=endpoint.enabled&&endpoint.test_ok===false;
  const tuneLabel=tuningStatusLabel(endpoint);
  return {text:[state,badgeText(endpoint, 'label'),tuneLabel,...failed?['last test failed']:[]].filter(Boolean).join(' · '),
    tone:failed||state==='Unavailable'?'warn':state==='Disabled'?'off':'ok'};
};
function formatTunedValue(field: string, value: string | boolean | number): string {
  if (typeof value === 'boolean') return value ? 'On' : 'Off';
  if (field === 'max_output_tokens' && typeof value === 'number') return `${value.toLocaleString('en-US')} tokens`;
  if (field === 'skill_list') return value === 'matches' ? 'Names plus matches' : 'Full list';
  if (field === 'effort') return value ? (effortNames[value] ?? String(value)) : 'Model default';
  return String(value);
}
function formatTunedAction(item: TuningRecommendation): string {
  if (typeof item.recommended === 'boolean') {
    return `${item.recommended ? 'Turn on' : 'Turn off'} ${item.label}`;
  }
  return `Set ${item.label} to ${formatTunedValue(item.field, item.recommended)}`;
}
function wireTunedValue(value: string | boolean | number): string {
  return typeof value === 'boolean' ? (value ? 'on' : 'off') : String(value);
}
function TuningPanel({endpoint, report, tested, csrf, applying, onApplyStart}: {
  endpoint: Endpoint; report: TuningReport; tested?: string; csrf: string; applying: boolean; onApplyStart: () => void;
}) {
  const stale = endpoint.tuning_state?.status === 'stale';
  const actionable = stale ? [] : report.recommendations.filter(item => item.changed);
  const [checked, setChecked] = useState<Record<string, boolean>>(() =>
    Object.fromEntries(actionable.map(item => [item.field, true])));
  useEffect(() => {
    setChecked(Object.fromEntries((stale ? [] : report.recommendations.filter(item => item.changed)).map(item => [item.field, true])));
  }, [report, endpoint.revision, stale]);
  const selectedCount = actionable.filter(item => checked[item.field]).length;
  const ok = !stale && (report.status === 'completed' || report.status === 'partial');
  return <div className={ok ? 'model-test-passed' : 'model-test-error'} role={ok ? 'status' : 'alert'}>
    <strong>Model tuning: {stale ? 'Needs re-tuning' : report.status === 'completed' ? 'Completed' : report.status === 'partial' ? 'Partial' : report.status === 'failed' ? 'Failed' : 'Not run'}</strong>
    {tested && <span className="muted small"> · {tested}</span>}
    {stale && <p>{endpoint.tuning_state?.summary} Run Tune settings again before applying changes.</p>}
    <p>{report.message}{report.rounds_run > 0 && ` (${report.rounds_run} probe round${report.rounds_run === 1 ? '' : 's'}, ${(report.elapsed_ms / 1000).toFixed(1)} s)`}</p>
    {report.probes.length > 0 && <ul className="muted small">
      {report.probes.map(probe => <li key={probe.id}><strong>{probe.status === 'passed' ? 'Pass' : probe.status === 'skipped' ? 'Skipped' : 'Check'}:</strong> {probe.label} — {probe.detail}</li>)}
    </ul>}
    {report.advisories.length > 0 && <ul className="small">
      {report.advisories.map((note, idx) => <li key={idx}><strong>Note:</strong> {note}</li>)}
    </ul>}
    {actionable.length > 0 && endpoint.actions.apply_tune && <form method="post" action={endpoint.actions.apply_tune}
      onSubmit={event => { if (applying || selectedCount === 0) event.preventDefault(); else onApplyStart(); }}>
      <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>
      <input type="hidden" name="endpoint" value={endpoint.id}/>
      <input type="hidden" name="revision" value={String(endpoint.revision)}/>
      <div className="small model-tune-list">
        <strong>Recommended changes to apply</strong>
        {actionable.map(item => <div key={item.field}>
          <input type="hidden" name={`tune_${item.field}`} value={wireTunedValue(item.recommended)}/>
          <label className="check model-tune-item">
            <input type="checkbox" name="apply_fields" value={item.field} checked={!!checked[item.field]}
              onChange={e => setChecked(prev => ({...prev, [item.field]: e.target.checked}))}/>
            <span className="model-tune-text">
              <strong>{formatTunedAction(item)}</strong> <span className="muted">(currently {formatTunedValue(item.field, item.current)})</span>
              <span className="model-tune-detail">{item.reason}</span>
            </span>
          </label>
        </div>)}
      </div>
      <button className="small" type="submit" disabled={applying || selectedCount === 0}>
        {selectedCount === 1 ? 'Apply selected change' : 'Apply selected changes'}
      </button>
    </form>}
  </div>;
}
function EndpointCard({endpoint,data,csrf,onEdit,editing=false,editSeq=0,editDraft=null,cancelEdit,refreshed,busy=false}: {
  endpoint:Endpoint; data:SetupSnapshot; csrf:string; onEdit:(id:string)=>void;
  editing?:boolean; editSeq?:number; editDraft?:SetupSnapshot['draft']|null; cancelEdit:()=>void;
  refreshed:number; busy?:boolean;
}) {
  const [removing,setRemoving]=useState(false);
  const [testing,setTesting]=useState<''|'connection'|'model'|'tune'|'apply'>('');
  useEffect(()=>setTesting(''),[refreshed]);
  const provider=keyProvider(endpoint.kind,endpoint.base_url);
  const locked=!!testing||busy;
  return <article className="model-endpoint" id={`model-endpoint-${endpoint.id}`}><BoxNotice box={'model-box-endpoint-'+endpoint.id}/>
    {editing
      ? <div className="model-edit-inline">
          <div className="model-edit-head">
            <p className="muted small">Editing {endpoint.label}. Saving keeps the previous settings in history.</p>
            <button type="button" className="secondary small-button" onClick={cancelEdit}>Cancel edit</button>
          </div>
          <Registration key={`edit-${endpoint.id}-${editSeq}`} data={data} csrf={csrf} editing={endpoint} draft={editDraft} cancel={cancelEdit}/>
        </div>
      : <><p className="model-card-id">{endpoint.model}</p>
    <p className="muted small">{endpoint.kind_label}</p>
    <p className="small model-card-limits">Context window: {endpoint.context_tokens.toLocaleString('en-US')} tokens · Maximum response: {endpoint.max_output_tokens.toLocaleString('en-US')} tokens{endpoint.effort ? ` · Effort: ${effortNames[endpoint.effort] ?? endpoint.effort}` : ''}{` · Prompt caching: ${cacheText(endpoint)}`}{endpoint.reads_images && endpoint.kind!=='anthropic' ? ' · Reads images' : ''}{endpoint.round_limit ? ` · Step limit: ${endpoint.round_limit}` : ''}{endpoint.run_seconds ? ` · Run time: ${endpoint.run_seconds} s` : ''}{Object.keys(endpoint.sampling ?? {}).length ? ' · Custom sampling' : ''}{endpoint.strict_tool_rules===false ? ' · Strict tool rules: off' : ''}{endpoint.skill_list==='matches' ? ' · Skill list: names plus matches' : ''}{endpoint.compact_at ? ` · Compact at ${endpoint.compact_at}%` : ''}{endpoint.cache_warmup ? ' · Cache warm-up' : ''}{endpoint.check_ending ? ' · Check before ending' : ''}{endpoint.x_search ? ' · Built-in X search' : ''}{endpoint.correction_limit ? ` · Corrections: at most ${endpoint.correction_limit}` : ''}{endpoint.family ? ` · Behaves like ${endpoint.families?.find(([key])=>key===endpoint.family)?.[1] ?? endpoint.family}` : ''}</p>
    {endpoint.rates && <p className="small model-card-pricing"><strong>Pricing:</strong> {formatRateSummary(endpoint.rates)}</p>}
    <p className="muted small">{endpoint.key && provider ? `Uses company key ${endpoint.key.name ?? providerNames[provider]} · version ${endpoint.key.version} · ${endpoint.key.state}.` : 'No company API key is attached to this model.'}</p>
    <Badge model={endpoint} place="line"/>{endpoint.reason&&<p className="model-choice-warning">{endpoint.reason}</p>}
    <div className="model-card-actions"><button type="button" className="secondary" aria-label={`Edit ${endpoint.label}`} onClick={()=>onEdit(endpoint.id)}>Edit</button>
      {endpoint.selected ? <span className="muted small model-in-use">Default for agents that inherit it</span>
        : endpoint.selectable && <form method="post" action={endpoint.actions.select}><input type="hidden" name="csrfmiddlewaretoken" value={csrf}/><input type="hidden" name="transport" value="endpoint"/><input type="hidden" name="local_model" value=""/><input type="hidden" name="endpoint" value={endpoint.id}/><button type="submit">Set as company default</button></form>}
    </div>
    <details><summary>Connection details</summary><dl className="model-facts"><div><dt>Revision</dt><dd>{endpoint.revision}</dd></div><div><dt>API address</dt><dd><code>{apiAddress(endpoint.kind,endpoint.base_url)}</code></dd></div><div><dt>Model</dt><dd><code>{endpoint.model}</code>{endpoint.digest&&` · digest ${endpoint.digest}`}</dd></div>{endpoint.key&&<div><dt>Key</dt><dd>{endpoint.key.id} · version {endpoint.key.version} · {endpoint.key.state}</dd></div>}<div><dt>Registered</dt><dd>{endpoint.registered}</dd></div></dl></details>
    {endpoint.actions.remove && <div className="model-card-actions">{removing
      ? <form method="post" action={endpoint.actions.remove} aria-label={`Remove ${endpoint.label}`}>
          <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>
          <p>Remove {endpoint.label} from the catalog? Company, group and review defaults that use it become unavailable. Agents with a saved choice of this model follow their permitted default. History and company API keys are kept.</p>
          <button type="submit" className="danger">Remove model</button>
          <button type="button" className="secondary" onClick={()=>setRemoving(false)}>Keep model</button>
        </form>
      : <button type="button" className="secondary danger" onClick={()=>setRemoving(true)}>Remove</button>}</div>}
    <section className="model-test-result" aria-label={`Test results for ${endpoint.label}`} aria-busy={locked}>
      {testing&&<p role="status">{testing==='tune'?'Running model tuning probes (up to 8 short prompts)…':testing==='apply'?'Applying recommended settings…':testing==='model'?'Testing connectivity and a short model response…':'Testing connectivity…'}</p>}
      <p className={endpoint.test_ok===false?'field-error':'muted small'} role={endpoint.test_ok===false?'alert':undefined}>
        <strong>Connectivity:</strong> {endpoint.generation?.connection_error||endpoint.test_text}{endpoint.tested&&` · ${endpoint.tested}`}
      </p>
      {endpoint.tuning_state && endpoint.tuning_state.status !== 'unsupported' && <p className="muted small">
        <strong>Tuning:</strong> {tuningStatusLabel(endpoint)} — {endpoint.tuning_state.summary}{endpoint.tuning?.tested ? ` · ${endpoint.tuning.tested}` : ''}
      </p>}
      {endpoint.generation && !endpoint.generation.tuning && <div className={endpoint.generation.status==='passed'?'model-test-passed':'model-test-error'}
        role={endpoint.generation.status==='passed'?'status':'alert'}>
        <strong>Test prompt: {endpoint.generation.status==='passed'?'Passed':endpoint.generation.status==='failed'?'Failed':'Not run'}</strong>
        <p>Prompt: <code>Reply with the single word OK.</code></p>
        {endpoint.generation.message&&<p>{endpoint.generation.message}</p>}
        {endpoint.generation.code&&<p>Support code: <code>{endpoint.generation.code}</code></p>}
        {endpoint.generation.response&&<><p>Model response:</p><pre>{endpoint.generation.response}</pre></>}
        {endpoint.generation.shortened&&<p>The displayed response was shortened.</p>}
      </div>}
      {(endpoint.tuning?.report ?? endpoint.generation?.tuning) && <TuningPanel
        endpoint={endpoint} report={(endpoint.tuning?.report ?? endpoint.generation?.tuning)!}
        tested={endpoint.tuning?.tested ?? endpoint.tested} csrf={csrf}
        applying={testing==='apply'} onApplyStart={()=>setTesting('apply')}/>}
    </section>
    <div className="model-card-tests">
      <form method="post" action={endpoint.actions.test} onSubmit={event=>{if(locked)event.preventDefault();else setTesting('model');}}>
        <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/><input type="hidden" name="endpoint" value={endpoint.id}/>
        <input type="hidden" name="prompt" value="1"/><button className="small" type="submit" disabled={!data.tests_offered||!endpoint.enabled||locked}>Test model</button>
      </form>
      {endpoint.actions.tune&&<form method="post" action={endpoint.actions.tune} onSubmit={event=>{if(locked)event.preventDefault();else setTesting('tune');}}>
        <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/><input type="hidden" name="endpoint" value={endpoint.id}/>
        <button className="secondary small" type="submit" disabled={!data.tests_offered||!endpoint.enabled||locked}>Tune settings</button>
      </form>}
      <form method="post" action={endpoint.actions.test} onSubmit={event=>{if(locked)event.preventDefault();else setTesting('connection');}}><input type="hidden" name="csrfmiddlewaretoken" value={csrf}/><input type="hidden" name="endpoint" value={endpoint.id}/><button className="secondary small" type="submit" disabled={!data.tests_offered||locked}>Test connection</button></form>
      <form className="model-card-toggle" method="post" action={endpoint.actions.enable}><input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>{!endpoint.enabled&&<input type="hidden" name="enabled" value="on"/>}<button className="secondary small" type="submit" disabled={locked}>{endpoint.enabled?'Disable':'Enable'}</button></form>
    </div>
    <p className="muted small">Test model sends “Reply with the single word OK.” after connecting, with up to 1,024 response tokens. Tune settings runs up to 8 short synthetic probes (capped at $1.00) to recommend tool, ending-check, skill-list, effort, and image-support settings without changing anything until you apply them. Checks may use provider credits. Neither verifies full context or response capacity.</p>
    </>}
  </article>;
}

// A form posts in place; its result shows in the box it came from, not after a reload.
const BoxNoticeContext=createContext<{text:string;box:string;error:boolean}|null>(null);
function BoxNotice({box}:{box:string}){
  const notice=useContext(BoxNoticeContext);
  return notice&&notice.box===box&&notice.text?<p className={notice.error?'model-choice-warning is-failed':'security-message ok'} role={notice.error?'alert':'status'}>{notice.text}</p>:null;
}
const REOPEN='platform:model-box';
/** A model or key form posts and the page reloads. The box it came from opens again, so its result shows. */
function remember(event:FormEvent<HTMLDivElement>){
  const row=(event.target as Element).closest('.connector');
  if(row?.id.startsWith('model-box-endpoint-')||(row?.id.startsWith('model-key-')&&row.id!=='model-key-add-section'))sessionStorage.setItem(REOPEN,row.id);
}
function reopened(){const id=sessionStorage.getItem(REOPEN)||'';sessionStorage.removeItem(REOPEN);return id;}
function openBox(id:string){
  const box=document.getElementById(id),details=box?.querySelector('details');
  if(details)details.open=true;
  box?.scrollIntoView({block:'nearest'});
}
const GROUP=(title:string)=><h3 className="eyebrow connector-group">{title}</h3>;

function managedAiStatus(managedAi: ManagedAiSetup): Status {
  const parts: string[] = [];
  if (managedAi.models.enabled) parts.push('Models');
  if (managedAi.voice.mode === 'managed' || managedAi.voice.mode === 'partial') parts.push('Voice');
  if (managedAi.web_search.mode === 'managed') parts.push('Web search');
  if (parts.length) return {text: `Connected · ${parts.join(', ')}`, tone: 'ok'};
  if (managedAi.has_key) return {text: managedAi.key_managed ? 'Ready' : 'Key saved · choose services below', tone: 'warn'};
  return {text: managedAi.key_managed ? 'Hosted models, voice, and web search' : 'One API key for models, voice, and web search', tone: 'off'};
}

function openManagedAiTab(tab: string) {
  const tabButton = document.querySelector<HTMLElement>(`[data-tab="settings-${tab}-tab"]`);
  window.dispatchEvent(new CustomEvent('platform:managed-ai-setup', {detail: {tab}}));
  tabButton?.click();
  tabButton?.focus();
}

function ManagedAiBox({managedAi, csrf, refreshed}: {managedAi: ManagedAiSetup; csrf: string; refreshed: number}) {
  const modelPreset = MODEL_PROVIDERS.find(item => item.id === 'dezk-managed-ai');
  const presetModels = modelPreset?.models ?? [{id: managedAi.models.model, label: managedAi.models.model}];
  const dictationManaged = Boolean(managedAi.voice.dictation_managed ?? (managedAi.voice.mode === 'managed'));
  const readAloudManaged = Boolean(managedAi.voice.read_aloud_managed ?? (managedAi.voice.mode === 'managed'));
  const [enableModels, setEnableModels] = useState(() => managedAi.models.enabled || !managedAi.has_key);
  const [model, setModel] = useState(() => managedAi.models.model);
  const [enableDictation, setEnableDictation] = useState(() => (
    dictationManaged || (!managedAi.has_key && !managedAi.voice.dictation)
  ));
  const [enableReadAloud, setEnableReadAloud] = useState(() => (
    readAloudManaged || (!managedAi.has_key && !managedAi.voice.read_aloud)
  ));
  const [enableSearch, setEnableSearch] = useState(() => (
    managedAi.web_search.mode === 'managed' || (!managedAi.has_key && managedAi.web_search.mode === 'off')
  ));
  const [hasDraftKey, setHasDraftKey] = useState(false);
  const notice = useContext(BoxNoticeContext);
  const refused = Boolean(notice?.error && notice.box === 'model-box-managed-ai');

  useEffect(() => {
    setHasDraftKey(false);
    // A save that did not connect every service keeps the choices, so the next try does not skip one.
    if (refused) return;
    setEnableModels(managedAi.models.enabled || !managedAi.has_key);
    setModel(managedAi.models.model);
    setEnableDictation(dictationManaged || (!managedAi.has_key && !managedAi.voice.dictation));
    setEnableReadAloud(readAloudManaged || (!managedAi.has_key && !managedAi.voice.read_aloud));
    setEnableSearch(managedAi.web_search.mode === 'managed' || (!managedAi.has_key && managedAi.web_search.mode === 'off'));
  }, [refreshed, managedAi.has_key, managedAi.models.enabled, managedAi.models.model, managedAi.voice.dictation, managedAi.voice.read_aloud, dictationManaged, readAloudManaged, managedAi.web_search.mode]);

  const modelChoices = presetModels.some(item => item.id === model)
    ? presetModels
    : [{id: model, label: model}, ...presetModels];
  const needsKey = !managedAi.has_key && (enableModels || enableDictation || enableReadAloud || enableSearch);
  const portalExternal = managedAi.portal_url.startsWith('http');
  const oneClickAvailable = Boolean(managedAi.connect_start_action && portalExternal);
  const modelsActive = managedAi.models.enabled;
  // A saved managed model changes in the model list, so the connection then sends no model and the server keeps it.
  const choosesFirstModel = enableModels && !(managedAi.models.exists ?? managedAi.models.enabled);
  const searchActive = managedAi.web_search.mode === 'managed';
  const capabilityPills = <div className="managed-ai-capability-pills" aria-label="Managed service status">
    <span className="managed-ai-capability-pill" data-active={modelsActive ? 'true' : 'false'}>Models</span>
    <span className="managed-ai-capability-pill" data-active={dictationManaged ? 'true' : 'false'}>Dictation</span>
    <span className="managed-ai-capability-pill" data-active={readAloudManaged ? 'true' : 'false'}>Read aloud</span>
    {(managedAi.web_search.available || searchActive) && <span className="managed-ai-capability-pill" data-active={searchActive ? 'true' : 'false'}>Web search</span>}
  </div>;

  const setupTab = managedAi.portal_tab || '';
  if (managedAi.key_managed && (managedAi.has_key || (setupTab && setupTab !== 'models'))) {
    const actionLabel = managedAi.has_key
      ? (managedAi.portal_tab_label || 'Manage')
      : 'Set up Dezk Managed AI';
    return <div id="model-box-managed-ai" className="managed-ai-account-panel">
      <BoxNotice box="model-box-managed-ai"/>
      <div className="managed-ai-account-bar">
        <div className="managed-ai-account-summary">
          {capabilityPills}
          <span className="muted small">{managedAi.origin}</span>
        </div>
        {setupTab && <div className="managed-ai-account-actions">
          <button type="button" className={managedAi.has_key ? 'secondary small-button' : 'small-button'}
            onClick={() => openManagedAiTab(setupTab)}>{actionLabel}</button>
        </div>}
      </div>
      <p className="muted small">{managedAi.has_key
        ? `Models, voice, and web search share your company's Dezk Managed AI connection (${managedAi.origin}) automatically. No API key is needed here.`
        : 'Enable hosted models, voice, and web search from one Dezk Managed AI account with no separate provider keys.'}</p>
    </div>;
  }

  const serviceChoiceInputs = <>
    {enableModels && <input type="hidden" name="enable_models" value="on"/>}
    {choosesFirstModel && <input type="hidden" name="model" value={model}/>}
    <input type="hidden" name="voice_controls" value="split"/>
    {enableDictation && <input type="hidden" name="enable_dictation" value="on"/>}
    {enableReadAloud && <input type="hidden" name="enable_read_aloud" value="on"/>}
    {managedAi.web_search.available && enableSearch && <input type="hidden" name="enable_search" value="on"/>}
  </>;

  const serviceControls = <>
    <label className="check"><input type="checkbox" name="enable_models" checked={enableModels}
      onChange={event => setEnableModels(event.target.checked)}/> Use for Models</label>
    {choosesFirstModel && <>
      <label htmlFor="managed-ai-model">First model to add</label>
      <select id="managed-ai-model" name="model" value={model} onChange={event => setModel(event.target.value)}>
        {modelChoices.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
      </select>
    </>}
    <input type="hidden" name="voice_controls" value="split"/>
    <label className="check"><input type="checkbox" name="enable_dictation" checked={enableDictation}
      onChange={event => setEnableDictation(event.target.checked)}/> Use for Voice dictation</label>
    {managedAi.voice.dictation && !dictationManaged && !enableDictation && <p className="muted small">Existing voice dictation is active and will be preserved unless you check this box.</p>}
    <label className="check"><input type="checkbox" name="enable_read_aloud" checked={enableReadAloud}
      onChange={event => setEnableReadAloud(event.target.checked)}/> Use for Voice read-aloud</label>
    {managedAi.voice.read_aloud && !readAloudManaged && !enableReadAloud && <p className="muted small">Existing voice read-aloud is active and will be preserved unless you check this box.</p>}
    {managedAi.web_search.available && <>
      <label className="check"><input type="checkbox" name="enable_search" checked={enableSearch}
        onChange={event => setEnableSearch(event.target.checked)}/> Use for Web search</label>
      {managedAi.web_search.mode === 'byok' && !enableSearch && <p className="muted small">
        {managedAi.web_search.provider_label || 'Another'} web search is active and will be preserved unless you check this box.</p>}
      {enableSearch && !managedAi.web_search.has_key && !hasDraftKey && managedAi.has_key && <p className="muted small">
        {oneClickAvailable
          ? 'Web search keys are stored separately: reconnect with console.dezk.ai or paste your key below to enable Web search with it.'
          : 'Web search keys are stored separately: paste your key below to enable Web search with it.'}</p>}
    </>}
  </>;

  return <div id="model-box-managed-ai" className="managed-ai-account-panel">
    <BoxNotice box="model-box-managed-ai"/>
    <div className="managed-ai-account-bar">
      <div className="managed-ai-account-summary">
        {capabilityPills}
        <span className="muted small">{managedAi.origin}</span>
      </div>
      <div className="managed-ai-account-actions">
        {managedAi.portal_tab && <button type="button" className="secondary small-button"
          onClick={() => openManagedAiTab(managedAi.portal_tab!)}>{managedAi.portal_tab_label || 'Open setup'}</button>}
        {oneClickAvailable && <form method="post" action={managedAi.connect_start_action}>
          <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>
          {serviceChoiceInputs}
          <button type="submit" className={managedAi.has_key ? 'secondary small-button' : undefined}>
            {managedAi.has_key ? 'Reconnect with console.dezk.ai' : 'Connect with console.dezk.ai'}</button>
        </form>}
        {portalExternal ? <a className="setup-go" href={managedAi.portal_url} target="_blank" rel="noopener noreferrer">
          Manage credits on console.dezk.ai ↗</a>
          : managedAi.portal_url && <a className="setup-go" href={managedAi.portal_url}>
            {managedAi.portal_label || 'Get a key'} ↗</a>}
      </div>
    </div>
    <details className="managed-ai-settings-disclosure">
      <summary>Services &amp; manual API key</summary>
      <div className="managed-ai-settings-body">
        <p className="muted small">Connect once with a Dezk Managed AI API key ({managedAi.origin}) to enable managed models, voice, and web search together.</p>
        <form method="post" action={managedAi.action} autoComplete="off"
          onSubmit={event => {
            const form = event.currentTarget;
            const resetDraft = () => setHasDraftKey(false);
            form.addEventListener('platform:clear-secrets', resetDraft, {once: true});
          }}>
          <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>
          {serviceControls}
          <div className="model-credentials">
            <label htmlFor="managed-ai-api-key">Dezk Managed AI API key</label>
            <input id="managed-ai-api-key" name="api_key" type="password" autoComplete="new-password" spellCheck={false} maxLength={512}
              placeholder={managedAi.has_key ? 'Saved (paste to replace or rotate)' : 'dezk_gw_…'}
              onChange={event => setHasDraftKey(event.currentTarget.value.trim().length > 0)}/>
            <p className="muted small">{managedAi.has_key
              ? 'A Dezk Managed AI key is saved. Leave blank to keep it while updating services above.'
              : 'Paste a Dezk Managed AI API key (starting with dezk_gw_).'}</p>
            <div className="model-form-actions">
              <button type="submit" disabled={needsKey && !hasDraftKey}>
                {managedAi.has_key ? 'Update Dezk Managed AI' : 'Connect Dezk Managed AI'}</button>
            </div>
          </div>
        </form>
      </div>
    </details>
  </div>;
}

/* The Models tab, as one list of boxes in the form of Connections. One box stays open, and a closed box
 * keeps its forms mounted, so a partly entered model or key stays. Each form still posts to its own server action. */
export function ModelsPage({models:initialModels,setup:initialSetup,saved,savedStatus,csrf}:{models:ModelsSnapshot;setup?:SetupSnapshot;saved:ReactNode;savedStatus:Status;csrf:string}){
  const list=useId();
  const [models,setModels]=useState(initialModels);
  const [setup,setSetup]=useState(initialSetup);
  const [currentStatus,setCurrentStatus]=useState(savedStatus);
  const [externalRefresh,setExternalRefresh]=useState(0);
  const [notice,setNotice]=useState<{text:string;box:string;error:boolean}|null>(null);
  const [refreshed,setRefreshed]=useState(0);
  const [reopen]=useState(reopened);
  const [autoTuningId,setAutoTuningId]=useState('');
  const [bulkAutoApply,setBulkAutoApply]=useState(true);
  const [bulkProgress,setBulkProgress]=useState<{index:number;total:number;label:string}|null>(null);
  const [bulkNotice,setBulkNotice]=useState<{text:string;error:boolean}|null>(null);
  const bulkStopRef=useRef(false);
  useEffect(()=>()=>{bulkStopRef.current=true;},[]);
  const untunedEndpoints=(setup?.endpoints??[]).filter(item=>item.enabled&&item.test_ok!==false&&item.tuning_state?.needs_tuning&&item.actions.tune);
  const untunedFailedEndpoints=(setup?.endpoints??[]).filter(item=>item.enabled&&item.test_ok===false&&item.tuning_state?.needs_tuning&&item.actions.tune);
  async function runTuneCall(endpoint:Endpoint,autoApply:boolean,currentEndpoints:Endpoint[]){
    if(!endpoint.actions.tune)return{next:undefined as SetupSnapshot|undefined,text:'',failed:true,targetId:endpoint.id};
    const tuneBody=new FormData();
    tuneBody.append('csrfmiddlewaretoken',csrf);
    tuneBody.append('endpoint',endpoint.id);
    if(autoApply)tuneBody.append('auto_apply','1');
    const beforeIds=new Set(currentEndpoints.map(item=>item.id));
    const posted=await fetch(endpoint.actions.tune,{method:'POST',body:tuneBody,credentials:'same-origin',redirect:'manual'});
    if(posted.type!=='opaqueredirect'&&!posted.ok)throw new Error(String(posted.status));
    const fresh=await (await fetch('/api/bootstrap',{credentials:'same-origin',headers:{Accept:'application/json'}})).json();
    const next:SetupSnapshot|undefined=fresh?.snapshots?.model_setup;
    if(fresh?.snapshots?.models)setModels(fresh.snapshots.models);
    if(next)setSetup(next);
    const text=String(fresh?.notices?.settings||'');
    const revised=next?.endpoints.find(item=>!beforeIds.has(item.id)&&(endpoint.registration_label?item.registration_label===endpoint.registration_label:item.label===endpoint.label));
    const target=revised??next?.endpoints.find(item=>item.id===endpoint.id)??endpoint;
    const reportStatus=target.tuning?.report?.status;
    const failed=/not saved|refused|failed|could not|couldn't|isn't|not available|unavailable|did not run/i.test(text)
      ||reportStatus==='failed'||reportStatus==='not-run';
    return{next,text,failed,targetId:target.id};
  }
  async function runBulkTune(){
    if(!setup||bulkProgress||autoTuningId||!untunedEndpoints.length)return;
    bulkStopRef.current=false;
    setBulkNotice(null);
    const queue=[...untunedEndpoints];
    let currentEndpoints=setup.endpoints;
    let done=0,appliedCount=0,failedCount=0;
    try{
      for(let i=0;i<queue.length;i++){
        if(bulkStopRef.current)break;
        const item=queue[i];
        setBulkProgress({index:i+1,total:queue.length,label:item.label});
        try{
          const res=await runTuneCall(item,bulkAutoApply,currentEndpoints);
          if(res.next)currentEndpoints=res.next.endpoints;
          done+=1;
          if(res.failed)failedCount+=1;
          else if(/Applied \d+ recommended/i.test(res.text))appliedCount+=1;
        }catch{
          done+=1;
          failedCount+=1;
        }
      }
      const stopped=bulkStopRef.current&&done<queue.length;
      const parts=[`Tuned ${done} ${done===1?'model':'models'}`];
      if(appliedCount)parts.push(`${appliedCount} updated`);
      if(failedCount)parts.push(`${failedCount} had errors`);
      const prefix=stopped?`Stopped after ${done} of ${queue.length} models. `:'';
      setBulkNotice({text:`${prefix}${parts.join(' · ')}.`,error:failedCount>0});
    }finally{
      setBulkProgress(null);
      setRefreshed(value=>value+1);
    }
  }
  // The box of a saved model opens after the render that adds it. An animation frame could run first,
  // find no box, and leave the new model closed with its notice hidden.
  const openAfterRender=useRef('');
  useLayoutEffect(()=>{if(openAfterRender.current){openBox(openAfterRender.current);openAfterRender.current='';}});
  const initialEditEndpoint=setup?.draft?.values.endpoint ? setup.endpoints.find(item=>item.id===setup.draft?.values.endpoint) : undefined;
  const [addState,setAddState]=useState<{open:boolean;seq:number;providerId?:string;draft:SetupSnapshot['draft']|null}>({
    open:Boolean((setup?.task==='add'||setup?.draft)&&!initialEditEndpoint),
    seq:0,
    providerId:undefined,
    draft:initialEditEndpoint ? null : (setup?.draft ?? null),
  });
  const [editState,setEditState]=useState<{id:string;seq:number;draft:SetupSnapshot['draft']|null}|null>(
    initialEditEndpoint ? {id:initialEditEndpoint.id,seq:0,draft:setup?.draft ?? null} : null,
  );
  const [keyAddState,setKeyAddState]=useState<{open:boolean;seq:number;groupId:string;provider:Provider}>({
    open:false,
    seq:0,
    groupId:'',
    provider:'openai',
  });
  const openAdd=(providerId?:string)=>{
    if(editState)setEditState(null);
    if(addState.open&&!providerId&&!addState.providerId&&!editState){
      openBox('model-box-add');
      return;
    }
    openAfterRender.current='model-box-add';
    setAddState(value=>({open:true,seq:value.seq+1,providerId,draft:null}));
  };
  const openAddKey=(groupId='',provider:Provider='openai')=>{
    if(keyAddState.open&&keyAddState.groupId===groupId&&keyAddState.provider===provider){
      openBox('model-key-add-section');
      return;
    }
    openAfterRender.current='model-key-add-section';
    setKeyAddState(value=>({open:true,seq:value.seq+1,groupId,provider}));
  };
  const edit=(id:string)=>{
    setAddState(value=>value.open?{...value,open:false,draft:null}:value);
    setEditState(value=>({id,seq:(value?.seq??0)+1,draft:null}));
    openBox('model-box-endpoint-'+id);
  };
  const cancelAdd=()=>{
    setAddState(value=>({open:false,seq:value.seq+1,providerId:undefined,draft:null}));
  };
  const cancelAddKey=()=>{
    setKeyAddState(value=>({open:false,seq:value.seq+1,groupId:'',provider:'openai'}));
  };
  const cancelEdit=()=>{
    const targetId=editState?.id;
    setEditState(null);
    if(targetId)openAfterRender.current='model-box-endpoint-'+targetId;
  };
  const providerSlotEntries=useSlot('model.provider');
  const applyBootstrapSnapshots=(fresh:{snapshots?:{models?:ModelsSnapshot;model_setup?:SetupSnapshot};shell?:{model_selection_available?:boolean;models_current_label?:string}})=>{
    if(fresh?.snapshots?.models)setModels(fresh.snapshots.models);
    if(fresh?.snapshots?.model_setup)setSetup(fresh.snapshots.model_setup);
    if(fresh?.shell){
      const unavailable=fresh.shell.model_selection_available===false;
      const chosen=Boolean(fresh.snapshots?.models?.selected);
      setCurrentStatus({text:fresh.shell.models_current_label||'No model selected',tone:unavailable||!chosen?'warn':'ok'});
    }
  };
  useEffect(()=>{
    let cancelled=false;
    const follow=()=>requestAnimationFrame(()=>document.getElementById('model-keys-section')?.scrollIntoView({block:'start'}));
    window.addEventListener('platform:model-keys',follow);
    markDeferredListenerReady('platform:model-keys');
    if((setup?.task==='keys'&&!reopen)||consumeDeferredEvent('platform:model-keys').fired)follow();
    const followManagedAi=(event?:Event,bufferedDetail?:unknown)=>{
      const detail=(event as CustomEvent<{tab?:string}>|undefined)?.detail
        ?? (bufferedDetail as {tab?:string}|undefined);
      if(detail?.tab&&detail.tab!=='models')return;
      requestAnimationFrame(()=>openBox('model-box-managed-ai'));
    };
    window.addEventListener('platform:managed-ai-setup',followManagedAi);
    markDeferredListenerReady('platform:managed-ai-setup');
    const managedAiDeferred=consumeDeferredEvent('platform:managed-ai-setup');
    if(managedAiDeferred.fired)followManagedAi(undefined,managedAiDeferred.detail);
    const reloadModels=()=>void fetch('/api/bootstrap',{credentials:'same-origin',cache:'no-store',headers:{Accept:'application/json'}})
      .then(response=>response.ok?response.json():null)
      .then(fresh=>{
        if(cancelled||!fresh?.snapshots)return;
        applyBootstrapSnapshots(fresh);
        setExternalRefresh(value=>value+1);
        setRefreshed(value=>value+1);
      })
      .catch(()=>{});
    window.addEventListener('platform:models-changed',reloadModels);
    markDeferredListenerReady('platform:models-changed');
    if(consumeDeferredEvent('platform:models-changed').fired)reloadModels();
    return()=>{
      cancelled=true;
      window.removeEventListener('platform:model-keys',follow);
      clearDeferredListenerReady('platform:model-keys');
      window.removeEventListener('platform:managed-ai-setup',followManagedAi);
      clearDeferredListenerReady('platform:managed-ai-setup');
      window.removeEventListener('platform:models-changed',reloadModels);
      clearDeferredListenerReady('platform:models-changed');
    };
  },[]);
  // Owner, 2026-11-12: a model or key form posts in place. The server keeps its notice, its draft
  // and its task for the next page read as before; the page reads them from the bootstrap at once,
  // so an error shows in the open form and a test result in its card. The default picker still reloads.
  async function inPlace(event:FormEvent<HTMLDivElement>){
    const target=event.target as HTMLFormElement;
    if(event.defaultPrevented||!setup||!(target instanceof HTMLFormElement))return;
    const actions=new Set([setup.action,setup.managed_ai?.action||'',...Object.values(setup.credential_actions),
      ...setup.endpoints.flatMap(item=>[item.actions.test,item.actions.tune||'',item.actions.apply_tune||'',item.actions.enable,item.actions.remove||''])].filter(Boolean)
      .map(path=>new URL(path,location.href).pathname));
    const targetPath=new URL(target.action,location.href).pathname;
    if(!actions.has(targetPath))return;
    event.preventDefault();
    sessionStorage.removeItem(REOPEN);
    const box=target.closest('.connector, #model-box-managed-ai')?.id||'';
    const body=new FormData(target,(event.nativeEvent as SubmitEvent).submitter ?? undefined);
    const saveActionPath=new URL(setup.action,location.href).pathname;
    const isEndpointForm=targetPath===saveActionPath;
    const editingEndpointId=isEndpointForm?String(body.get('endpoint')||'').trim():'';
    const wantsAutoTune=box==='model-box-add'&&!editingEndpointId&&body.get('auto_tune')==='on';
    if(wantsAutoTune)body.delete('auto_tune');
    target.querySelectorAll<HTMLInputElement>('input[type=password]').forEach(input=>{input.value='';});
    target.dispatchEvent(new Event('platform:clear-secrets'));
    const before=new Set(setup.endpoints.map(item=>item.id)),beforeKeys=new Set((setup.model_keys||[]).map(item=>item.id));
    try{
      // The key form reads its own result from the answer: the session notice could reach another tab first.
      const register=targetPath===new URL(setup.credential_actions.register,location.href).pathname;
      const managedAiPath=setup.managed_ai?.action ? new URL(setup.managed_ai.action,location.href).pathname : '';
      const isManagedAi=Boolean(managedAiPath)&&targetPath===managedAiPath;
      const posted=await fetch(target.action,{method:'POST',body,credentials:'same-origin',redirect:'manual',
        ...((register||isManagedAi)?{headers:{Accept:'application/json'}}:{})});
      if(posted.type!=='opaqueredirect'&&!posted.ok)throw new Error(String(posted.status));
      const answer:{ok?:boolean;notice?:string;saved_key?:string|null}|null=(register||isManagedAi)&&posted.type!=='opaqueredirect'
        &&(posted.headers.get('Content-Type')||'').includes('application/json')?await posted.json():null;
      const fresh=await (await fetch('/api/bootstrap',{credentials:'same-origin',headers:{Accept:'application/json'}})).json();
      const next:SetupSnapshot|undefined=fresh?.snapshots?.model_setup;
      applyBootstrapSnapshots(fresh);
      if(isManagedAi)void loadSetup();
      const text=String((answer?answer.notice:fresh?.notices?.settings)||'');
      // Only the model form takes a draft: another form's answer (such as a refused key) keeps its own message.
      if(next?.draft&&isEndpointForm){
        // The open form shows the error with the values it sent; a typed secret is not kept.
        const restoredDraft=wantsAutoTune?{...next.draft,values:{...next.draft.values,auto_tune:'on'}}:next.draft;
        if(editingEndpointId){
          setEditState(value=>({id:editingEndpointId,seq:(value?.seq??0)+1,draft:restoredDraft}));
          setNotice(null);
          openAfterRender.current='model-box-endpoint-'+editingEndpointId;
        }else{
          setAddState(value=>({open:true,seq:value.seq+1,providerId:value.providerId,draft:restoredDraft}));
          setNotice(null);
          openAfterRender.current='model-box-add';
        }
      }else{
        const failed=/not saved|refused|failed|could not|couldn't|isn't|not available|nothing was stored|already has that name/i.test(text);
        // Owner, 2026-11-12: a saved model closes the form and opens its own box, which says so.
        // Owner, 2026-11-13: saving an edit makes a new revision with a new ID, so the saved model
        // is the one that was not there before; the form then reset to a new Anthropic model as if the save failed.
        const saved=isEndpointForm&&!failed
          ?next?.endpoints.find(item=>!before.has(item.id))??(editingEndpointId?next?.endpoints.find(item=>item.id===editingEndpointId):undefined):undefined;
        // A key is saved when the answer to this post names it: neither the notice text nor another administrator's
        // new key decides it, so a refusal keeps the form open with its message, and a key named "failed" is saved.
        const savedId=String(answer?.saved_key||'');
        const savedKey=box==='model-key-add-section'&&savedId
          ?next?.model_keys?.find(item=>item.id===savedId&&!beforeKeys.has(item.id)):undefined;
        const boxEndpoint=box.startsWith('model-box-endpoint-')
          ?setup.endpoints.find(item=>'model-box-endpoint-'+item.id===box):undefined;
        const revised=!isEndpointForm&&boxEndpoint&&!failed
          ?next?.endpoints.find(item=>!before.has(item.id)&&item.registration_label===boxEndpoint.registration_label):undefined;
        if(isEndpointForm&&!failed){
          if(editingEndpointId)setEditState(null);
          else setAddState(value=>({open:!saved,seq:value.seq+1,providerId:undefined,draft:null}));
        }
        if(savedKey){
          target.reset();
          setKeyAddState(value=>({open:false,seq:value.seq+1,groupId:'',provider:'openai'}));
        }
        if(saved){
          const shouldAutoTune=!editingEndpointId&&wantsAutoTune&&saved.enabled&&!!saved.actions.tune&&!!next?.tests_offered&&saved.tuning_state?.status!=='unsupported';
          if(shouldAutoTune){
            setAutoTuningId(saved.id);
            setNotice({text:`Model ${saved.label} added. Running automatic tuning probes (up to 8 short prompts)…`,box:'model-box-endpoint-'+saved.id,error:false});
            openAfterRender.current='model-box-endpoint-'+saved.id;
            try{
              const tuneRes=await runTuneCall(saved,true,next?.endpoints??[]);
              setNotice({text:tuneRes.text||`Model ${saved.label} added and tuned.`,box:'model-box-endpoint-'+tuneRes.targetId,error:tuneRes.failed});
              openAfterRender.current='model-box-endpoint-'+tuneRes.targetId;
            }catch{
              setNotice({text:`Model ${saved.label} was added, but automatic tuning could not be confirmed. Reload or run Tune settings.`,box:'model-box-endpoint-'+saved.id,error:true});
            }finally{
              setAutoTuningId('');
            }
          }else{
            setNotice({text:`Model ${saved.label} ${editingEndpointId?'saved':'added'}.`,box:'model-box-endpoint-'+saved.id,error:false});
            openAfterRender.current='model-box-endpoint-'+saved.id;
          }
        }else if(revised){
          setNotice({text,box:'model-box-endpoint-'+revised.id,error:false});
          openAfterRender.current='model-box-endpoint-'+revised.id;
        }else if(savedKey){
          setNotice({text:text||`Key ${savedKey.name} added.`,box:'model-key-'+savedKey.id,error:false});
          openAfterRender.current='model-key-'+savedKey.id;
        }else if(box==='model-key-add-section'){
          setNotice({text:text||'The key was not saved. Check the form and try again.',box,error:true});
        }else if(isManagedAi){
          const managedAiError=answer?!answer.ok:failed;
          setNotice({text:text||'Dezk Managed AI could not be connected.',box:'model-box-managed-ai',error:managedAiError});
          openAfterRender.current='model-box-managed-ai';
          if(!managedAiError){
            window.dispatchEvent(new Event('platform:connector-changed'));
            window.dispatchEvent(new Event('platform:voice-changed'));
          }
        }else setNotice({text,box,error:failed});
      }
    }catch{
      setNotice({text:'The change could not be confirmed. Reload the page to see the current state.',box,error:true});
    }finally{
      setRefreshed(value=>value+1);
    }
  }
  const providerGroups=(()=>{
    if(!setup)return [];
    type Group={id:string;label:string;addProviderId:string;keyProviderType:Provider;glyph:ReactNode;endpoints:Endpoint[];keys:NamedKey[]};
    const nonManagedKeys=(setup.model_keys||[]).filter(key=>!(setup.managed_ai?.key_managed&&key.managed));
    const byId=new Map<string,Group>();
    const ensure=(id:string,label:string,addProviderId:string,keyProviderType:Provider,glyph:ReactNode)=>{
      let group=byId.get(id);
      if(!group){group={id,label,addProviderId,keyProviderType,glyph,endpoints:[],keys:[]};byId.set(id,group);}
      return group;
    };
    const canonicalIds:Record<string,{id:string;label:string;addProviderId:string;keyProviderType:Provider;glyph:ReactNode}>={
      'dezk-managed-ai':{id:'dezk-managed-ai',label:'Dezk Managed AI',addProviderId:'dezk-managed-ai',keyProviderType:'openai',glyph:'D'},
      anthropic:{id:'anthropic',label:'Anthropic (Claude)',addProviderId:'anthropic',keyProviderType:'anthropic',glyph:<ModelLogo kind="anthropic"/>},
      openai:{id:'openai',label:'OpenAI (GPT)',addProviderId:'openai',keyProviderType:'openai-api',glyph:<ModelLogo kind="openai" baseUrl="https://api.openai.com"/>},
      'bedrock-converse':{id:'aws-bedrock',label:'AWS Bedrock',addProviderId:'bedrock-converse',keyProviderType:'aws-bedrock',glyph:'B'},
      bedrock:{id:'aws-bedrock',label:'AWS Bedrock',addProviderId:'bedrock-converse',keyProviderType:'aws-bedrock',glyph:'B'},
    };
    if((setup.can_register_keys&&setup.managed_ai)||setup.endpoints.some(ep=>providerOf(ep.kind,apiAddress(ep.kind,ep.base_url),setup.provider_urls)==='dezk-managed-ai'||ep.key?.name==='Dezk Managed AI')){
      const c=canonicalIds['dezk-managed-ai'];
      ensure(c.id,c.label,c.addProviderId,c.keyProviderType,c.glyph);
    }
    const keyGroupIds=new Map<string,Set<string>>();
    for(const ep of setup.endpoints){
      const rawPid=(ep.key?.name==='Dezk Managed AI')?'dezk-managed-ai':providerOf(ep.kind,apiAddress(ep.kind,ep.base_url),setup.provider_urls);
      const canon=canonicalIds[rawPid];
      let target:Group;
      if(canon){
        target=ensure(canon.id,canon.label,canon.addProviderId,canon.keyProviderType,canon.glyph);
      }else if(rawPid==='own'){
        target=ensure('own','Self-hosted & other servers','own','openai','S');
      }else{
        const tmpl=MODEL_PROVIDERS.find(p=>p.id===rawPid);
        const label=tmpl?.label||rawPid;
        const glyph=<ModelLogo kind={ep.kind} model={ep.model} baseUrl={ep.base_url}/>;
        target=ensure(rawPid,label,rawPid,'openai',hasModelLogoFallback(ep)?glyph:label.charAt(0).toUpperCase());
      }
      target.endpoints.push(ep);
      if(ep.key?.id&&target.id!=='dezk-managed-ai'){
        const groups=keyGroupIds.get(ep.key.id)??new Set<string>();
        groups.add(target.id);
        keyGroupIds.set(ep.key.id,groups);
      }
    }
    for(const key of nonManagedKeys){
      if(key.provider==='anthropic'){const c=canonicalIds.anthropic;ensure(c.id,c.label,c.addProviderId,c.keyProviderType,c.glyph).keys.push(key);}
      else if(key.provider==='openai-api'){const c=canonicalIds.openai;ensure(c.id,c.label,c.addProviderId,c.keyProviderType,c.glyph).keys.push(key);}
      else if(key.provider==='aws-bedrock'){const c=canonicalIds['bedrock-converse'];ensure(c.id,c.label,c.addProviderId,c.keyProviderType,c.glyph).keys.push(key);}
      else{
        const linked=keyGroupIds.get(key.id);
        const linkedId=linked&&linked.size===1?[...linked][0]:'';
        const linkedGroup=linkedId?byId.get(linkedId):undefined;
        if(linkedGroup)linkedGroup.keys.push(key);
        else ensure('own','Self-hosted & other servers','own','openai','S').keys.push(key);
      }
    }
    const order=['dezk-managed-ai','anthropic','openai','aws-bedrock'];
    return Array.from(byId.values()).sort((a,b)=>{
      const ia=order.indexOf(a.id),ib=order.indexOf(b.id);
      if(a.id==='own'&&b.id!=='own')return 1;
      if(b.id==='own'&&a.id!=='own')return -1;
      if(ia!==-1&&ib!==-1)return ia-ib;
      if(ia!==-1)return -1;
      if(ib!==-1)return 1;
      return a.label.localeCompare(b.label);
    });
  })();
  const managedGroups=providerGroups.filter(group=>group.id==='dezk-managed-ai');
  const otherGroups=providerGroups.filter(group=>group.id!=='dezk-managed-ai');
  const renderProviderCard=(group:typeof providerGroups[number])=>{
    const isManaged=group.id==='dezk-managed-ai';
    const enabledCount=group.endpoints.filter(ep=>ep.enabled).length;
    const keysPart=group.keys.length?` · ${group.keys.length} ${group.keys.length===1?'key':'keys'}`:'';
    const groupStatus:Status=isManaged&&setup?.managed_ai
      ?managedAiStatus(setup.managed_ai)
      :group.endpoints.length>0
        ?{text:`${enabledCount} enabled · ${group.endpoints.length} ${group.endpoints.length===1?'model':'models'}${keysPart}`,tone:enabledCount>0?'ok':'off'}
        :{text:`${group.keys.length} ${group.keys.length===1?'key':'keys'} saved · 0 models`,tone:'warn'};
    // key_managed hides "+ Add model" only before Dezk Managed AI has a saved key.
    const showManagedAdd=!isManaged||!setup?.managed_ai?.key_managed||!!setup.managed_ai?.has_key;
    const showInlineKeyForm=!isManaged&&Boolean(setup?.can_register_keys)&&keyAddState.open&&keyAddState.groupId===group.id;
    return <section key={group.id} className="model-provider-card" data-provider={group.id} aria-label={group.label}>
      <header className="model-provider-head">
        <div className="model-provider-title">
          <span className="connector-tile" aria-hidden={typeof group.glyph==='string'||undefined}>{group.glyph}</span>
          <div>
            <div className="model-provider-name-row">
              <h4>{group.label}</h4>
              {isManaged&&<span className="managed-ai-service-badge">Managed service</span>}
            </div>
            <span className="connector-status" data-tone={groupStatus.tone}><span className="connector-mark" aria-hidden="true"></span>{groupStatus.text}</span>
          </div>
        </div>
        <div className="model-provider-actions">
          {isManaged&&setup?.managed_ai?.portal_tab&&<button type="button" className="secondary small-button"
            onClick={()=>openManagedAiTab(setup.managed_ai!.portal_tab!)}>{setup.managed_ai.has_key?(setup.managed_ai.portal_tab_label||'Manage'):'Set up Dezk Managed AI'}</button>}
          {showManagedAdd&&<button type="button" className="secondary small-button" onClick={()=>openAdd(group.addProviderId)}>+ Add model</button>}
          {!isManaged&&setup?.can_register_keys&&<button type="button" className="secondary small-button"
            aria-expanded={showInlineKeyForm} onClick={()=>openAddKey(group.id,group.keyProviderType)}>+ Add key</button>}
        </div>
      </header>
      {isManaged&&setup?.can_register_keys&&setup.managed_ai&&<div className="model-provider-meta">
        {providerSlotEntries.length>0
          ?<div id="model-box-managed-ai" className="model-provider-slot">
              <BoxNotice box="model-box-managed-ai"/>
              <Slot name="model.provider" props={{provider:'dezk-managed-ai',managedAi:setup.managed_ai,csrf,refreshed,openManage:()=>openManagedAiTab(setup.managed_ai?.portal_tab||'')}}/>
            </div>
          :<ManagedAiBox managedAi={setup.managed_ai} csrf={csrf} refreshed={refreshed}/>}
      </div>}
      {group.endpoints.length>0&&<>
        {isManaged&&<p className="model-provider-subhead">Models</p>}
        <div className="model-provider-endpoints">
          {group.endpoints.map(endpoint=><ConnectorRow key={endpoint.id} id={'model-box-endpoint-'+endpoint.id} list={list} name={endpoint.label} label={endpoint.label}
            glyph={<ModelLogo kind={endpoint.kind} model={endpoint.model} baseUrl={endpoint.base_url}/>} status={endpointStatus(endpoint)} open={editState?.id===endpoint.id||reopen==='model-box-endpoint-'+endpoint.id}>
            <EndpointCard endpoint={endpoint} data={setup!} csrf={csrf} onEdit={edit}
              editing={editState?.id===endpoint.id} editSeq={editState?.id===endpoint.id?editState.seq:0}
              editDraft={editState?.id===endpoint.id?editState.draft:null} cancelEdit={cancelEdit}
              refreshed={refreshed} busy={!!bulkProgress||autoTuningId===endpoint.id}/></ConnectorRow>)}
        </div>
      </>}
      {!isManaged&&<div className="model-provider-keys-section">
        {showInlineKeyForm&&<AddKeyRow key={`new-key-${keyAddState.seq}-${keyAddState.provider}`} data={setup!} csrf={csrf} list={list} initialProvider={keyAddState.provider} open cancel={cancelAddKey}/>}
        {group.keys.length>0&&<><p className="model-provider-subhead">Keys</p>
          {group.keys.map(key=><NamedKeyRow key={key.id} named={key} data={setup!} csrf={csrf} list={list} reopen={reopen}/>)}</>}
        {group.keys.length===0&&!showInlineKeyForm&&<p className="muted small model-provider-nokey">{setup?.can_register_keys?'No company key saved for this provider yet.':'Saving API keys isn\'t set up for your company. Ask whoever runs Dezk for your company.'}</p>}
      </div>}
    </section>;
  };
  function hasModelLogoFallback(ep:Endpoint){
    return ep.kind==='anthropic'||/deepseek|qwen|gemini|gemma|llama|mistral|mixtral|claude|gpt[-_.]/i.test(ep.model);
  }
  return <BoxNoticeContext.Provider value={notice}><div className="connector-list model-boxes" onSubmitCapture={remember} onSubmit={event=>void inPlace(event)}>
    {GROUP('Company default')}
    <ConnectorRow id="model-box-default" list={list} name="Company default" glyph="★" label="Company default" status={currentStatus} open={currentStatus.tone!=='ok'}>
      {saved}<ModelPicker key={externalRefresh} snapshot={models} csrf={csrf}/></ConnectorRow>
    {setup&&<>{GROUP('Models')}
      <div className="model-page-toolbar">
        <p className="muted small">Connect a provider or add models for your company. Each provider keeps its models and company keys together.</p>
        <div className="model-page-toolbar-actions">
          {setup.can_register_keys&&<button type="button" className="secondary small-button" aria-expanded={keyAddState.open&&!keyAddState.groupId} onClick={()=>openAddKey()}>+ Add a key</button>}
          <button type="button" className="model-add-primary" aria-expanded={addState.open} onClick={()=>openAdd()}>+ Add a model</button>
        </div>
      </div>
      {setup.tests_offered && (untunedEndpoints.length > 0 || untunedFailedEndpoints.length > 0 || bulkProgress || bulkNotice) && <div className="model-bulk-tune" role="region" aria-label="Untuned models">
        {bulkProgress ? <div className="model-bulk-tune-row">
          <p role="status" className="small">Tuning {bulkProgress.index} of {bulkProgress.total}: {bulkProgress.label} (up to 8 short prompts each)…</p>
          <button type="button" className="secondary small" onClick={()=>{bulkStopRef.current=true;}}>Stop</button>
        </div> : untunedEndpoints.length > 0 && <div className="model-bulk-tune-row">
          <div className="model-bulk-tune-copy">
            <p className="small"><strong>{untunedEndpoints.length === 1 ? '1 enabled model needs tuning' : `${untunedEndpoints.length} enabled models need tuning`}</strong>: {untunedEndpoints.map(item => item.label).join(', ')} <span className="muted">(skips already-tuned models; up to 8 short prompts and $1.00 max per model).</span></p>
            <label className="check small"><input type="checkbox" checked={bulkAutoApply} onChange={e=>setBulkAutoApply(e.target.checked)}/> Apply recommended settings automatically <span className="muted">(tool rules, reasoning effort, response limits, and image support; uncheck to review first)</span></label>
          </div>
          <button type="button" className="small" disabled={!!autoTuningId} onClick={()=>void runBulkTune()}>
            {untunedEndpoints.length === 1 ? 'Tune untuned model' : `Tune ${untunedEndpoints.length} untuned models`}
          </button>
        </div>}
        {!bulkProgress && untunedFailedEndpoints.length > 0 && <p className="muted small">
          {untunedFailedEndpoints.length === 1 ? '1 untuned model failed its last test and is skipped' : `${untunedFailedEndpoints.length} untuned models failed their last test and are skipped`}: {untunedFailedEndpoints.map(item => item.label).join(', ')} — fix connectivity first.
        </p>}
        {bulkNotice && !bulkProgress && <p className={bulkNotice.error?'model-choice-warning is-failed':'security-message ok'} role={bulkNotice.error?'alert':'status'}>{bulkNotice.text}</p>}
      </div>}
      {addState.open&&<ConnectorRow id="model-box-add" list={list} name="Add a model" glyph="+" open={!editState}
        status={{text:setup.endpoints.length?'Connect a provider or a model server':'No models added yet',tone:'off'}}>
        <BoxNotice box="model-box-add"/>
        <Registration key={`new-${addState.seq}-${addState.providerId||''}`} data={setup} csrf={csrf} draft={addState.draft} initialProviderId={addState.providerId} cancel={cancelAdd}/>
      </ConnectorRow>}
      {managedGroups.map(renderProviderCard)}
      <div id="model-keys-section" className="model-provider-groups">
        {setup.can_register_keys&&keyAddState.open&&!keyAddState.groupId&&<AddKeyRow key={`new-key-${keyAddState.seq}-${keyAddState.provider}`} data={setup} csrf={csrf} list={list} initialProvider={keyAddState.provider} open cancel={cancelAddKey}/>}
        {otherGroups.map(renderProviderCard)}
        {!setup.can_register_keys&&otherGroups.length===0&&<p className="muted">Saving API keys isn't set up for your company. Ask whoever runs Dezk for your company.</p>}
      </div></>}
  </div></BoxNoticeContext.Provider>;
}
export function mountModelsPage(container:HTMLElement,page:{models:ModelsSnapshot;setup?:SetupSnapshot;saved:ReactNode;savedStatus:Status},csrf:string){
  const root=createRoot(container);root.render(<ModelsPage {...page} csrf={csrf}/>);
  return{clear(){root.unmount();}};
}
