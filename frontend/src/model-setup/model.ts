/* Pure useReducer state machines for model setup.
 * Imports only ./types and ../model-templates so the module graph stays a strict DAG. */
import {MODEL_PROVIDERS, providerOf, type ModelTemplate} from '../model-templates';
import {
  apiAddress,
  type BoxNoticeValue,
  type DiscoveredModel,
  type Endpoint,
  type ManagedAiCatalogEntry,
  type ManagedAiSetup,
  type Provider,
  type SetupSnapshot,
} from './types';

export function isSelectableNewModel(entry?: {lifecycle?: string}): boolean {
  return !entry?.lifecycle || entry.lifecycle === 'active';
}

export function managedCatalogTemplates(catalog?: ManagedAiCatalogEntry[]): ModelTemplate[] {
  if (!catalog?.length) return [];
  return catalog
    .filter(isSelectableNewModel)
    .map(item => ({
      id: item.id,
      label: item.label || item.id,
      ...(typeof item.context_tokens === 'number' && item.context_tokens > 0 ? {context: item.context_tokens} : {}),
      ...(item.max_output_tokens ? {output: item.max_output_tokens} : {}),
    }));
}

export function providerTemplates(provider: (typeof MODEL_PROVIDERS)[number], data: Pick<SetupSnapshot, 'managed_ai'>): ModelTemplate[] {
  if (provider.id === 'dezk-managed-ai') return managedCatalogTemplates(data.managed_ai?.catalog);
  return provider.models;
}

// ── 1. Registration form reducer ────────────────────────────────────────────

export type DiscoveryState =
  | {kind: 'idle'; seq: number}
  | {kind: 'loading'; seq: number; models: DiscoveredModel[] | null; filter: string}
  | {kind: 'loaded'; seq: number; models: DiscoveredModel[]; filter: string; note: {text: string; error: boolean}}
  | {kind: 'failed'; seq: number; note: {text: string; error: boolean}};

export type ReplaceConfirmState =
  | {kind: 'idle'}
  | {kind: 'confirming'; name: string};

export type RegistrationState = {
  providerId: string;
  kind: string;
  url: string;
  model: string;
  label: string;
  labelTouched: boolean;
  contextTokens: string;
  outputTokens: string;
  outputTouched: boolean;
  suggested: number;
  details: boolean;
  keyChoice: string;
  discovery: DiscoveryState;
  replaceConfirm: ReplaceConfirmState;
};

export type RegistrationAction =
  | {type: 'CHOOSE_PROVIDER'; id: string; providerUrls?: Record<string, string>; bounds: SetupSnapshot['bounds']; managedCatalog?: ManagedAiCatalogEntry[]}
  | {type: 'SET_SERVER_KIND'; kind: string}
  | {type: 'SET_URL'; url: string}
  | {type: 'SET_MODEL'; model: string; bounds: SetupSnapshot['bounds']}
  | {type: 'CHOOSE_MODEL'; id: string; bounds: SetupSnapshot['bounds']; managedCatalog?: ManagedAiCatalogEntry[]}
  | {type: 'PICK_DISCOVERED'; id: string; bounds: SetupSnapshot['bounds']; managedCatalog?: ManagedAiCatalogEntry[]}
  | {type: 'SET_LABEL'; label: string}
  | {type: 'SET_CONTEXT'; contextTokens: string; bounds: SetupSnapshot['bounds']}
  | {type: 'SET_OUTPUT'; outputTokens: string}
  | {type: 'SET_DETAILS'; open: boolean}
  | {type: 'SET_KEY_CHOICE'; keyChoice: string}
  | {type: 'DISCOVERY_START'; seq: number}
  | {type: 'DISCOVERY_LOADED'; seq: number; models: DiscoveredModel[]; note: {text: string; error: boolean}}
  | {type: 'DISCOVERY_FAILED'; seq: number; note: {text: string; error: boolean}}
  | {type: 'DISCOVERY_FILTER'; filter: string}
  | {type: 'REPLACE_ASK'; name: string}
  | {type: 'REPLACE_CLEAR'};

const clamp = (value: number, [low, high]: [number, number]) => Math.max(low, Math.min(high, value));

function computeSuggestion(
  name: string,
  context: string,
  bounds: SetupSnapshot['bounds'],
  outputTouched: boolean,
): {outputTokens?: string; suggested?: number} {
  const id = name.toLowerCase().replaceAll('.', '-');
  const known = Object.keys(bounds.known_output || {})
    .filter(key => id.includes(key))
    .sort((a, b) => b.length - a.length)[0];
  if (outputTouched || !known) return {};
  const room = /^\d+$/.test(context) ? Number(context) - 1 : Infinity;
  const value = Math.max(bounds.output[0], Math.min(bounds.known_output![known], bounds.output[1], room));
  return {outputTokens: String(value), suggested: value};
}

function applyTemplateModel(
  state: RegistrationState,
  modelId: string,
  models: ModelTemplate[],
  bounds: SetupSnapshot['bounds'],
): RegistrationState {
  const picked = models.find(item => item.id === modelId);
  if (!picked) {
    return {
      ...state,
      model: modelId,
      label: state.labelTouched ? state.label : '',
      contextTokens: '',
      outputTokens: '',
      outputTouched: false,
      suggested: 0,
      details: true,
    };
  }
  if (!picked.context) {
    const output = picked.output ? clamp(picked.output, bounds.output) : 0;
    return {
      ...state,
      model: modelId,
      label: state.labelTouched ? state.label : picked.label,
      contextTokens: '',
      outputTokens: output ? String(output) : '',
      outputTouched: false,
      suggested: output,
      details: true,
    };
  }
  const context = clamp(picked.context, bounds.context);
  const output = Math.min(clamp(picked.output ?? bounds.output[1], bounds.output), context - 1);
  return {
    ...state,
    model: modelId,
    label: state.labelTouched ? state.label : picked.label,
    contextTokens: String(context),
    outputTokens: String(output),
    outputTouched: false,
    suggested: picked.output ? output : 0,
  };
}

const providerUrl = (id: string, fallback: string, urls?: Record<string, string>) => urls?.[id] || fallback;

export function createInitialRegistrationState(opts: {
  data: SetupSnapshot;
  editing?: Endpoint;
  draft?: SetupSnapshot['draft'];
  initialProviderId?: string;
  initialModelId?: string;
}): RegistrationState {
  const {data, editing, draft, initialProviderId, initialModelId} = opts;
  const values = draft?.values;
  const offered = new Set(data.kinds.map(item => item.value));
  const savedKind = values?.kind || editing?.kind || '';
  const savedUrl = values?.base_url ?? (editing ? apiAddress(editing.kind, editing.base_url) : '');
  const savedProvider = savedKind ? providerOf(savedKind, savedUrl, data.provider_urls) : '';
  const presetOffered = (id: string) => id !== 'dezk-managed-ai' || data.managed_ai !== null || savedProvider === id;
  const providers = MODEL_PROVIDERS.filter(item => presetOffered(item.id)
    && (offered.has(item.kind) || item.servers?.some(server => offered.has(server.kind))));
  const presetProviderId = initialProviderId && providers.some(item => item.id === initialProviderId) ? initialProviderId : undefined;
  const providerId = savedProvider || presetProviderId || providers[0]?.id || 'own';
  const provider = MODEL_PROVIDERS.find(item => item.id === providerId) || MODEL_PROVIDERS[MODEL_PROVIDERS.length - 1];
  const models = providerTemplates(provider, data);
  const base: RegistrationState = {
    providerId,
    kind: savedKind || provider.kind,
    url: savedKind ? savedUrl : providerUrl(provider.id, provider.url, data.provider_urls),
    model: values?.model ?? editing?.model ?? '',
    label: values?.label ?? editing?.label ?? '',
    labelTouched: Boolean(values?.label || editing),
    contextTokens: values?.context_tokens ?? String(editing?.context_tokens ?? ''),
    outputTokens: values?.max_output_tokens ?? String(editing?.max_output_tokens ?? ''),
    outputTouched: Boolean(values?.max_output_tokens || editing),
    suggested: 0,
    details: Boolean(editing || draft?.error || (savedKind && !models.length)),
    keyChoice: '',
    discovery: {kind: 'idle', seq: 0},
    replaceConfirm: {kind: 'idle'},
  };
  if (!savedKind) {
    const startId = initialModelId && models.some(item => item.id === initialModelId)
      ? initialModelId
      : (initialModelId || models[0]?.id || '');
    return applyTemplateModel(base, startId, models, data.bounds);
  }
  return base;
}

export function registrationReducer(state: RegistrationState, action: RegistrationAction): RegistrationState {
  switch (action.type) {
    case 'CHOOSE_PROVIDER': {
      const next = MODEL_PROVIDERS.find(item => item.id === action.id);
      if (!next) return state;
      const models = providerTemplates(next, {managed_ai: action.managedCatalog ? {catalog: action.managedCatalog} as ManagedAiSetup : null});
      const base: RegistrationState = {
        ...state,
        providerId: action.id,
        kind: next.servers?.[0]?.kind ?? next.kind,
        url: providerUrl(next.id, next.url, action.providerUrls),
        discovery: {kind: 'idle', seq: state.discovery.seq + 1},
        details: !models.length ? true : state.details,
      };
      return applyTemplateModel(base, models[0]?.id ?? '', models, action.bounds);
    }
    case 'SET_SERVER_KIND':
      if (state.kind === action.kind && state.url === '') return state;
      return {
        ...state,
        kind: action.kind,
        url: '',
        discovery: {kind: 'idle', seq: state.discovery.seq + 1},
      };
    case 'SET_URL':
      if (state.url === action.url) return state;
      return {
        ...state,
        url: action.url,
        discovery: {kind: 'idle', seq: state.discovery.seq + 1},
      };
    case 'SET_MODEL': {
      const suggestion = computeSuggestion(action.model, state.contextTokens, action.bounds, state.outputTouched);
      return {
        ...state,
        model: action.model,
        ...(suggestion.outputTokens !== undefined ? {outputTokens: suggestion.outputTokens, suggested: suggestion.suggested!} : {}),
      };
    }
    case 'CHOOSE_MODEL': {
      const provider = MODEL_PROVIDERS.find(item => item.id === state.providerId) || MODEL_PROVIDERS[MODEL_PROVIDERS.length - 1];
      const models = providerTemplates(provider, {managed_ai: action.managedCatalog ? {catalog: action.managedCatalog} as ManagedAiSetup : null});
      return applyTemplateModel(state, action.id, models, action.bounds);
    }
    case 'PICK_DISCOVERED': {
      if (state.discovery.kind !== 'loaded') return state;
      const picked = state.discovery.models.find(item => item.id === action.id);
      if (!picked || !isSelectableNewModel(picked)) return state;
      const provider = MODEL_PROVIDERS.find(item => item.id === state.providerId) || MODEL_PROVIDERS[MODEL_PROVIDERS.length - 1];
      const models = providerTemplates(provider, {managed_ai: action.managedCatalog ? {catalog: action.managedCatalog} as ManagedAiSetup : null});
      const preset = models.find(item => item.id === action.id);
      let contextTokens = state.contextTokens;
      const rawContext = picked.context_tokens ?? preset?.context;
      if (rawContext) {
        contextTokens = String(clamp(rawContext, action.bounds.context));
      }
      const rawOutput = picked.max_output_tokens ?? preset?.output;
      let outputTokens = state.outputTokens;
      let outputTouched = state.outputTouched;
      let suggested = state.suggested;
      if (rawOutput) {
        const room = /^\d+$/.test(contextTokens) ? Number(contextTokens) - 1 : action.bounds.output[1];
        const out = Math.min(clamp(rawOutput, action.bounds.output), room);
        outputTokens = String(out);
        outputTouched = false;
        suggested = out;
      } else {
        const suggestion = computeSuggestion(picked.id, contextTokens, action.bounds, state.outputTouched);
        if (suggestion.outputTokens !== undefined) {
          outputTokens = suggestion.outputTokens;
          suggested = suggestion.suggested!;
        }
      }
      return {
        ...state,
        model: picked.id,
        label: state.labelTouched ? state.label : (picked.label || preset?.label || picked.id),
        contextTokens,
        outputTokens,
        outputTouched,
        suggested,
        details: true,
      };
    }
    case 'SET_LABEL':
      return {...state, label: action.label, labelTouched: true};
    case 'SET_CONTEXT': {
      const suggestion = computeSuggestion(state.model, action.contextTokens, action.bounds, state.outputTouched);
      return {
        ...state,
        contextTokens: action.contextTokens,
        ...(suggestion.outputTokens !== undefined ? {outputTokens: suggestion.outputTokens, suggested: suggestion.suggested!} : {}),
      };
    }
    case 'SET_OUTPUT':
      return {...state, outputTokens: action.outputTokens, outputTouched: true, suggested: 0};
    case 'SET_DETAILS':
      if (state.details === action.open) return state;
      return {...state, details: action.open};
    case 'SET_KEY_CHOICE':
      if (state.keyChoice === action.keyChoice) return state;
      return {
        ...state,
        keyChoice: action.keyChoice,
        discovery: {kind: 'idle', seq: state.discovery.seq + 1},
      };
    case 'DISCOVERY_START': {
      const models = state.discovery.kind === 'loaded' || state.discovery.kind === 'loading'
        ? state.discovery.models
        : null;
      const filter = state.discovery.kind === 'loaded' || state.discovery.kind === 'loading'
        ? state.discovery.filter
        : '';
      return {...state, discovery: {kind: 'loading', seq: action.seq, models, filter}};
    }
    case 'DISCOVERY_LOADED':
      if (state.discovery.kind !== 'loading' || state.discovery.seq !== action.seq) return state;
      return {
        ...state,
        discovery: {kind: 'loaded', seq: action.seq, models: action.models, filter: '', note: action.note},
      };
    case 'DISCOVERY_FAILED':
      if (state.discovery.kind !== 'loading' || state.discovery.seq !== action.seq) return state;
      return {...state, discovery: {kind: 'failed', seq: action.seq, note: action.note}};
    case 'DISCOVERY_FILTER':
      if (state.discovery.kind !== 'loaded' || state.discovery.filter === action.filter) return state;
      return {...state, discovery: {...state.discovery, filter: action.filter}};
    case 'REPLACE_ASK':
      return {...state, replaceConfirm: {kind: 'confirming', name: action.name}};
    case 'REPLACE_CLEAR':
      if (state.replaceConfirm.kind === 'idle') return state;
      return {...state, replaceConfirm: {kind: 'idle'}};
  }
}

// ── 2. Endpoint card reducer ────────────────────────────────────────────────

export type EndpointCardState = {
  removing: boolean;
  testing: '' | 'connection' | 'model' | 'tune' | 'apply';
};

export type EndpointCardAction =
  | {type: 'ASK_REMOVE'}
  | {type: 'CANCEL_REMOVE'}
  | {type: 'START_TEST'; test: 'connection' | 'model' | 'tune' | 'apply'}
  | {type: 'CLEAR_TESTING'};

export const initialEndpointCardState: EndpointCardState = {removing: false, testing: ''};

export function endpointCardReducer(state: EndpointCardState, action: EndpointCardAction): EndpointCardState {
  switch (action.type) {
    case 'ASK_REMOVE':
      return state.removing ? state : {...state, removing: true};
    case 'CANCEL_REMOVE':
      return state.removing ? {...state, removing: false} : state;
    case 'START_TEST':
      return {...state, testing: action.test};
    case 'CLEAR_TESTING':
      return state.testing ? {...state, testing: ''} : state;
  }
}

// ── 3. Models page reducer ──────────────────────────────────────────────────

export type EndpointFormState =
  | {kind: 'closed'; seq: number}
  | {kind: 'add'; seq: number; providerId?: string; modelId?: string; draft: SetupSnapshot['draft'] | null}
  | {kind: 'edit'; seq: number; id: string; draft: SetupSnapshot['draft'] | null};

export type InlineKeyFormState =
  | {kind: 'closed'; seq: number}
  | {kind: 'open'; seq: number; groupId: string; provider: Provider};

export type BulkTuningState =
  | {kind: 'idle'}
  | {kind: 'running'; index: number; total: number; label: string};

export type ModelsPageState = {
  endpointForm: EndpointFormState;
  keyForm: InlineKeyFormState;
  autoTuningId: string;
  bulkTuning: BulkTuningState;
  bulkAutoApply: boolean;
  bulkNotice: {text: string; error: boolean} | null;
  notice: BoxNoticeValue | null;
  refreshed: number;
  externalRefresh: number;
};

export type ModelsPageAction =
  | {type: 'OPEN_ADD'; providerId?: string; modelId?: string}
  | {type: 'OPEN_ADD_DRAFT'; draft: SetupSnapshot['draft'] | null}
  | {type: 'RESET_ADD_DRAFT'}
  | {type: 'OPEN_EDIT'; id: string; draft?: SetupSnapshot['draft'] | null}
  | {type: 'CLOSE_ENDPOINT_FORM'}
  | {type: 'OPEN_ADD_KEY'; groupId: string; provider: Provider}
  | {type: 'CLOSE_ADD_KEY'}
  | {type: 'AUTO_TUNE_START'; endpointId: string}
  | {type: 'AUTO_TUNE_END'}
  | {type: 'BULK_TUNE_PROGRESS'; index: number; total: number; label: string}
  | {type: 'BULK_TUNE_FINISH'; notice?: {text: string; error: boolean} | null}
  | {type: 'SET_BULK_AUTO_APPLY'; value: boolean}
  | {type: 'SET_BULK_NOTICE'; notice: {text: string; error: boolean} | null}
  | {type: 'SET_NOTICE'; notice: BoxNoticeValue | null}
  | {type: 'REFRESHED'; external?: boolean};

export function createInitialModelsPageState(setup?: SetupSnapshot): ModelsPageState {
  const initialEditEndpoint = setup?.draft?.values.endpoint
    ? setup.endpoints.find(item => item.id === setup.draft?.values.endpoint)
    : undefined;
  const endpointForm: EndpointFormState = initialEditEndpoint
    ? {kind: 'edit', seq: 0, id: initialEditEndpoint.id, draft: setup?.draft ?? null}
    : (setup?.task === 'add' || setup?.draft)
      ? {kind: 'add', seq: 0, providerId: undefined, draft: setup?.draft ?? null}
      : {kind: 'closed', seq: 0};
  return {
    endpointForm,
    keyForm: {kind: 'closed', seq: 0},
    autoTuningId: '',
    bulkTuning: {kind: 'idle'},
    bulkAutoApply: true,
    bulkNotice: null,
    notice: null,
    refreshed: 0,
    externalRefresh: 0,
  };
}

export function modelsPageReducer(state: ModelsPageState, action: ModelsPageAction): ModelsPageState {
  switch (action.type) {
    case 'OPEN_ADD':
      return {
        ...state,
        endpointForm: {kind: 'add', seq: state.endpointForm.seq + 1, providerId: action.providerId, modelId: action.modelId, draft: null},
      };
    case 'OPEN_ADD_DRAFT':
      return {
        ...state,
        endpointForm: {
          kind: 'add',
          seq: state.endpointForm.seq + 1,
          providerId: state.endpointForm.kind === 'add' ? state.endpointForm.providerId : undefined,
          draft: action.draft,
        },
        notice: null,
      };
    case 'RESET_ADD_DRAFT':
      return {
        ...state,
        endpointForm: {kind: 'add', seq: state.endpointForm.seq + 1, providerId: undefined, draft: null},
      };
    case 'OPEN_EDIT':
      return {
        ...state,
        endpointForm: {kind: 'edit', seq: state.endpointForm.seq + 1, id: action.id, draft: action.draft ?? null},
        ...(action.draft !== undefined ? {notice: null} : {}),
      };
    case 'CLOSE_ENDPOINT_FORM':
      return {
        ...state,
        endpointForm: {kind: 'closed', seq: state.endpointForm.seq + 1},
      };
    case 'OPEN_ADD_KEY':
      return {
        ...state,
        keyForm: {kind: 'open', seq: state.keyForm.seq + 1, groupId: action.groupId, provider: action.provider},
      };
    case 'CLOSE_ADD_KEY':
      return {
        ...state,
        keyForm: {kind: 'closed', seq: state.keyForm.seq + 1},
      };
    case 'AUTO_TUNE_START':
      return {...state, autoTuningId: action.endpointId};
    case 'AUTO_TUNE_END':
      if (!state.autoTuningId) return state;
      return {...state, autoTuningId: ''};
    case 'BULK_TUNE_PROGRESS':
      return {...state, bulkTuning: {kind: 'running', index: action.index, total: action.total, label: action.label}};
    case 'BULK_TUNE_FINISH':
      return {
        ...state,
        bulkTuning: {kind: 'idle'},
        ...(action.notice !== undefined ? {bulkNotice: action.notice} : {}),
      };
    case 'SET_BULK_AUTO_APPLY':
      if (state.bulkAutoApply === action.value) return state;
      return {...state, bulkAutoApply: action.value};
    case 'SET_BULK_NOTICE':
      return {...state, bulkNotice: action.notice};
    case 'SET_NOTICE':
      return {...state, notice: action.notice};
    case 'REFRESHED':
      return {
        ...state,
        refreshed: state.refreshed + 1,
        ...(action.external ? {externalRefresh: state.externalRefresh + 1} : {}),
      };
  }
}

// ── 4. Named key row reducer ────────────────────────────────────────────────

export type NamedKeyState =
  | {kind: 'idle'}
  | {kind: 'rotating'}
  | {kind: 'renaming'}
  | {kind: 'confirming-delete'};

export type NamedKeyAction =
  | {type: 'TOGGLE_ROTATE'}
  | {type: 'TOGGLE_RENAME'}
  | {type: 'ASK_DELETE'}
  | {type: 'RESET'};

export const initialNamedKeyState: NamedKeyState = {kind: 'idle'};

export function namedKeyReducer(state: NamedKeyState, action: NamedKeyAction): NamedKeyState {
  switch (action.type) {
    case 'TOGGLE_ROTATE':
      return state.kind === 'rotating' ? {kind: 'idle'} : {kind: 'rotating'};
    case 'TOGGLE_RENAME':
      return state.kind === 'renaming' ? {kind: 'idle'} : {kind: 'renaming'};
    case 'ASK_DELETE':
      return {kind: 'confirming-delete'};
    case 'RESET':
      if (state.kind === 'idle') return state;
      return {kind: 'idle'};
  }
}

// ── 5. Managed AI box reducer ───────────────────────────────────────────────

export type ManagedAiState = {
  enableModels: boolean;
  model: string;
  enableDictation: boolean;
  enableReadAloud: boolean;
  enableSearch: boolean;
  hasDraftKey: boolean;
};

export type ManagedAiAction =
  | {type: 'SET_ENABLE_MODELS'; value: boolean}
  | {type: 'SET_MODEL'; value: string}
  | {type: 'SET_ENABLE_DICTATION'; value: boolean}
  | {type: 'SET_ENABLE_READ_ALOUD'; value: boolean}
  | {type: 'SET_ENABLE_SEARCH'; value: boolean}
  | {type: 'SET_HAS_DRAFT_KEY'; value: boolean}
  | {type: 'SYNC_SERVER'; managedAi: ManagedAiSetup; refused: boolean};

export function createInitialManagedAiState(managedAi: ManagedAiSetup): ManagedAiState {
  const dictationManaged = Boolean(managedAi.voice.dictation_managed ?? (managedAi.voice.mode === 'managed'));
  const readAloudManaged = Boolean(managedAi.voice.read_aloud_managed ?? (managedAi.voice.mode === 'managed'));
  return {
    enableModels: managedAi.models.enabled || !managedAi.has_key,
    model: managedAi.models.model,
    enableDictation: dictationManaged || (!managedAi.has_key && !managedAi.voice.dictation),
    enableReadAloud: readAloudManaged || (!managedAi.has_key && !managedAi.voice.read_aloud),
    enableSearch: managedAi.web_search.mode === 'managed' || (!managedAi.has_key && managedAi.web_search.mode === 'off'),
    hasDraftKey: false,
  };
}

export function managedAiReducer(state: ManagedAiState, action: ManagedAiAction): ManagedAiState {
  switch (action.type) {
    case 'SET_ENABLE_MODELS':
      if (state.enableModels === action.value) return state;
      return {...state, enableModels: action.value};
    case 'SET_MODEL':
      if (state.model === action.value) return state;
      return {...state, model: action.value};
    case 'SET_ENABLE_DICTATION':
      if (state.enableDictation === action.value) return state;
      return {...state, enableDictation: action.value};
    case 'SET_ENABLE_READ_ALOUD':
      if (state.enableReadAloud === action.value) return state;
      return {...state, enableReadAloud: action.value};
    case 'SET_ENABLE_SEARCH':
      if (state.enableSearch === action.value) return state;
      return {...state, enableSearch: action.value};
    case 'SET_HAS_DRAFT_KEY':
      if (state.hasDraftKey === action.value) return state;
      return {...state, hasDraftKey: action.value};
    case 'SYNC_SERVER': {
      // A save that did not connect every service keeps the choices, so the next try does not skip one.
      if (action.refused) {
        return state.hasDraftKey ? {...state, hasDraftKey: false} : state;
      }
      return createInitialManagedAiState(action.managedAi);
    }
  }
}
