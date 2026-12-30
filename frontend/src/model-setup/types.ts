/* Leaf types and pure helpers for model setup. Zero internal imports to keep a strict DAG. */

export type TuningProbe = {id:string; label:string; status:'passed'|'failed'|'skipped'; elapsed_ms:number; detail:string};
export type TuningRecommendation = {field:string; label:string; current:string|boolean|number; recommended:string|boolean|number; changed:boolean; reason:string};
export type TuningReport = {status:'completed'|'partial'|'failed'|'not-run'; message:string; rounds_run:number; elapsed_ms:number;
  probes:TuningProbe[]; recommendations:TuningRecommendation[]; advisories:string[]; suite_version?:number; config_fingerprint?:string};
export type TuningState = {status:'tuned'|'recommendations'|'untuned'|'stale'|'unsupported'; needs_tuning:boolean; summary:string; pending_count:number; suite_version:number};
export type PromptResult = {status:'passed'|'failed'|'not-run';response?:string;message?:string;code?:string;connection_error?:string;shortened?:boolean;tuning?:TuningReport};
export type ModelRates = {input: number; output: number; cache_read?: number; cache_write?: number};
export type ModelLifecycle = 'active' | 'legacy' | 'retiring' | 'retired';
export type ModelUsage = {company_default: boolean; group_defaults: string[]; agent_picks: number; routine_count: number};
export type ManagedAiCatalogEntry = {id: string; label: string; featured?: boolean; context_tokens?: number | null;
  max_output_tokens?: number | null; lifecycle?: ModelLifecycle; retires_on?: string; replacement?: string; replacement_label?: string};
export type Endpoint = {id: string; label: string; registration_label?:string; kind: string; kind_label: string; base_url: string; model: string;
  test_ok?:boolean|null; generation?:PromptResult|null; tuning?:{report:TuningReport; tested:string}|null; tuning_state?:TuningState;
  context_tokens: number; max_output_tokens: number; use_key: boolean; enabled: boolean; revision: number;
  lifecycle?: ModelLifecycle; retires_on?: string; replacement?: string; replacement_label?: string; usage?: ModelUsage;
  effort?: string; efforts?: string[]; prompt_cache?: boolean; family?: string; families?: [string, string][]; family_default?: string; reads_images?: boolean; round_limit?: number; run_seconds?: number; sampling?: Record<string,number>; sampling_offered?: boolean; strict_tool_rules?: boolean; skill_list?: string; compact_at?: number; cache_warmup?: boolean; check_ending?: boolean; x_search?: boolean; x_search_offered?: boolean; correction_limit?: number; rates?: ModelRates | null;
  selectable: boolean; reason: string; selected: boolean; digest: string; test_text: string; tested: string;
  key: null|{id:string;version:number;state:string;named_key?:string;name?:string}; registered: string;
  // An extension may add entries of the endpoint and show them with a model badge (Badge, badgeText).
  actions:{select:string;test:string;tune?:string;apply_tune?:string;enable:string;remove?:string}};
export type Credential = null|{id:string;workspace:string;version:number;state:string;registered:string};
// ADR 0199: one named company key; versions rotate inside it.
export type NamedKey = {id:string;name:string;provider:Provider;provider_label:string;default:boolean;deletable?:boolean;managed?:boolean;state:'active'|'retired';
  version:number|null;key_id:string|null;workspace:string|null;registered:string;models:string[];stale_models:string[]};
export type Provider = 'anthropic'|'openai'|'openai-api'|'aws-bedrock';
export type DiscoveredModel = {id:string; label:string; context_tokens:number|null; max_output_tokens:number|null;
  lifecycle?:ModelLifecycle; retires_on?:string; replacement?:string};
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
  catalog?: ManagedAiCatalogEntry[];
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
export type ModelProviderSlotProps = {
  provider: string;
  managedAi?: ManagedAiSetup;
  csrf: string;
  refreshed: number;
  openManage: () => void;
};
export type BoxNoticeValue = {text:string;box:string;error:boolean};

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

export function formatLifecycleDate(iso?: string): string {
  if (!iso || !/^\d{4}-\d{2}-\d{2}$/.test(iso)) return iso || '';
  const [y, m, d] = iso.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString('en-US', {month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC'});
}

/* GUI sweep: the badge says what the body says; "Enabled" over a retired key read as usable. */
export function endpointState(endpoint: Pick<Endpoint,'selected'|'enabled'|'selectable'|'lifecycle'|'retires_on'>) {
  if (endpoint.lifecycle === 'retired') return 'Retired';
  if (endpoint.lifecycle === 'retiring' && endpoint.enabled) {
    return endpoint.retires_on ? `Retiring ${formatLifecycleDate(endpoint.retires_on)}` : 'Retiring';
  }
  return endpoint.selected ? 'Company default' : !endpoint.enabled ? 'Disabled' : !endpoint.selectable ? 'Unavailable' : 'Enabled';
}
