import {expect, test} from '@playwright/test';
import {
  createInitialManagedAiState,
  createInitialModelsPageState,
  createInitialRegistrationState,
  endpointCardReducer,
  initialEndpointCardState,
  initialNamedKeyState,
  managedAiReducer,
  modelsPageReducer,
  namedKeyReducer,
  registrationReducer,
} from '../src/model-setup/model';
import {apiAddress, endpointState, isOpenAIAPI, keyProvider, type ManagedAiSetup, type SetupSnapshot} from '../src/model-setup/types';

const setupFixture: SetupSnapshot = {
  action: '/settings/models/save',
  discover_action: '/settings/models/discover',
  kinds: [
    {value: 'anthropic', label: 'Anthropic', description: ''},
    {value: 'openai', label: 'OpenAI-compatible', description: ''},
  ],
  bounds: {context: [1024, 200000], output: [64, 64000], known_output: {'claude-sonnet': 8192}},
  task: '',
  keys: {anthropic: true, openai: false, 'openai-api': false, 'aws-bedrock': false},
  can_register_keys: true,
  endpoints: [],
  managed_ai: null,
  credentials: {anthropic: null, openai: null, 'openai-api': null, 'aws-bedrock': null},
  credential_actions: {register: '/keys/register', disable: '/keys/disable'},
  tests_offered: true,
};

const managedFixture: ManagedAiSetup = {
  action: '/managed/connect',
  origin: 'https://api.dezk.ai',
  portal_url: 'https://console.dezk.ai',
  has_key: false,
  models: {enabled: false, model: 'claude-sonnet-4-5'},
  voice: {mode: 'off', dictation: false, read_aloud: false},
  web_search: {available: true, mode: 'off', has_key: false, provider_label: ''},
};

test('leaf helpers identify OpenAI API, format API addresses, derive key providers and endpoint states', () => {
  expect(isOpenAIAPI('https://api.openai.com/v1')).toBe(true);
  expect(isOpenAIAPI('https://models.example.com/v1')).toBe(false);
  expect(apiAddress('openai', 'https://models.example.com')).toBe('https://models.example.com/v1');
  expect(apiAddress('openai', 'https://models.example.com/v1/')).toBe('https://models.example.com/v1');
  expect(apiAddress('anthropic', 'https://api.anthropic.com')).toBe('https://api.anthropic.com');
  expect(keyProvider('openai', 'https://api.openai.com/v1')).toBe('openai-api');
  expect(keyProvider('openai', 'https://local.example/v1')).toBe('openai');
  expect(keyProvider('bedrock', 'https://bedrock-runtime.us-east-1.amazonaws.com')).toBe('aws-bedrock');
  expect(endpointState({selected: true, enabled: true, selectable: true})).toBe('Company default');
  expect(endpointState({selected: false, enabled: false, selectable: true})).toBe('Disabled');
  expect(endpointState({selected: false, enabled: true, selectable: false})).toBe('Unavailable');
  expect(endpointState({selected: false, enabled: true, selectable: true})).toBe('Enabled');
});

test('registrationReducer guards async discovery by sequence and preserves touched label/output', () => {
  let s = createInitialRegistrationState({data: setupFixture});
  expect(s.labelTouched).toBe(false);
  expect(s.outputTouched).toBe(false);

  s = registrationReducer(s, {type: 'SET_LABEL', label: 'Custom Name'});
  expect(s.labelTouched).toBe(true);
  s = registrationReducer(s, {type: 'SET_OUTPUT', outputTokens: '4096'});
  expect(s.outputTouched).toBe(true);

  // Start discovery seq 1, then invalidate by changing URL -> seq 1 response must be ignored.
  s = registrationReducer(s, {type: 'DISCOVERY_START', seq: 1});
  expect(s.discovery).toEqual({kind: 'loading', seq: 1, models: null, filter: ''});
  s = registrationReducer(s, {type: 'SET_URL', url: 'https://other.example/v1'});
  expect(s.discovery.kind).toBe('idle');
  expect(s.discovery.seq).toBeGreaterThan(1);
  const afterInvalidate = s;
  s = registrationReducer(s, {
    type: 'DISCOVERY_LOADED',
    seq: 1,
    models: [{id: 'm1', label: 'M1', context_tokens: 32000, max_output_tokens: 4000}],
    note: {text: 'Loaded 1 model', error: false},
  });
  expect(s).toBe(afterInvalidate);

  // Current seq resolves cleanly and respects labelTouched when picked.
  const nextSeq = s.discovery.seq + 1;
  s = registrationReducer(s, {type: 'DISCOVERY_START', seq: nextSeq});
  s = registrationReducer(s, {
    type: 'DISCOVERY_LOADED',
    seq: nextSeq,
    models: [{id: 'm2', label: 'Server Model', context_tokens: 64000, max_output_tokens: 8000}],
    note: {text: 'Loaded 1 model', error: false},
  });
  expect(s.discovery.kind).toBe('loaded');
  // Reloading discovery preserves previously loaded models while in flight.
  const reloadSeq = s.discovery.seq + 1;
  const reloading = registrationReducer(s, {type: 'DISCOVERY_START', seq: reloadSeq});
  expect(reloading.discovery).toEqual({
    kind: 'loading',
    seq: reloadSeq,
    models: [{id: 'm2', label: 'Server Model', context_tokens: 64000, max_output_tokens: 8000}],
    filter: '',
  });
  s = registrationReducer(s, {type: 'PICK_DISCOVERED', id: 'm2', bounds: setupFixture.bounds});
  expect(s.model).toBe('m2');
  expect(s.label).toBe('Custom Name');
  expect(s.contextTokens).toBe('64000');
  expect(s.outputTokens).toBe('8000');

  s = registrationReducer(s, {type: 'REPLACE_ASK', name: 'Custom Name'});
  expect(s.replaceConfirm).toEqual({kind: 'confirming', name: 'Custom Name'});
  s = registrationReducer(s, {type: 'REPLACE_CLEAR'});
  expect(s.replaceConfirm).toEqual({kind: 'idle'});
});

test('endpointCardReducer keeps removing orthogonal to testing and namedKeyReducer stays exclusive', () => {
  let card = initialEndpointCardState;
  card = endpointCardReducer(card, {type: 'ASK_REMOVE'});
  expect(card).toEqual({removing: true, testing: ''});
  // Page refresh clearing test state must preserve an open remove confirmation.
  expect(endpointCardReducer(card, {type: 'CLEAR_TESTING'})).toBe(card);
  // Starting a test keeps an open remove confirmation intact.
  card = endpointCardReducer(card, {type: 'START_TEST', test: 'tune'});
  expect(card).toEqual({removing: true, testing: 'tune'});
  card = endpointCardReducer(card, {type: 'CLEAR_TESTING'});
  expect(card).toEqual({removing: true, testing: ''});
  card = endpointCardReducer(card, {type: 'CANCEL_REMOVE'});
  expect(card).toEqual({removing: false, testing: ''});
  // Opening remove confirmation while testing is also permitted.
  card = endpointCardReducer(card, {type: 'START_TEST', test: 'model'});
  card = endpointCardReducer(card, {type: 'ASK_REMOVE'});
  expect(card).toEqual({removing: true, testing: 'model'});
  card = endpointCardReducer(card, {type: 'CLEAR_TESTING'});
  expect(card).toEqual({removing: true, testing: ''});

  let key = initialNamedKeyState;
  key = namedKeyReducer(key, {type: 'TOGGLE_ROTATE'});
  expect(key).toEqual({kind: 'rotating'});
  key = namedKeyReducer(key, {type: 'TOGGLE_RENAME'});
  expect(key).toEqual({kind: 'renaming'});
  key = namedKeyReducer(key, {type: 'ASK_DELETE'});
  expect(key).toEqual({kind: 'confirming-delete'});
  key = namedKeyReducer(key, {type: 'TOGGLE_ROTATE'});
  expect(key).toEqual({kind: 'rotating'});
  key = namedKeyReducer(key, {type: 'TOGGLE_ROTATE'});
  expect(key).toEqual({kind: 'idle'});
});

test('modelsPageReducer keeps endpoint forms mutually exclusive and tracks auto/bulk tuning independently', () => {
  let s = createInitialModelsPageState(setupFixture);
  expect(s.endpointForm.kind).toBe('closed');
  expect(s.keyForm.kind).toBe('closed');
  expect(s.autoTuningId).toBe('');
  expect(s.bulkTuning.kind).toBe('idle');

  s = modelsPageReducer(s, {type: 'OPEN_ADD', providerId: 'anthropic'});
  expect(s.endpointForm.kind).toBe('add');
  const addSeq = s.endpointForm.seq;

  // RESET_ADD_DRAFT clears preset providerId and draft without clearing notice.
  s = modelsPageReducer(s, {type: 'SET_NOTICE', notice: {text: 'Saved', box: 'box-1', error: false}});
  s = modelsPageReducer(s, {type: 'RESET_ADD_DRAFT'});
  expect(s.endpointForm).toEqual({kind: 'add', seq: addSeq + 1, providerId: undefined, draft: null});
  expect(s.notice).toEqual({text: 'Saved', box: 'box-1', error: false});

  s = modelsPageReducer(s, {type: 'OPEN_EDIT', id: 'ep-1'});
  expect(s.endpointForm).toEqual({kind: 'edit', seq: addSeq + 2, id: 'ep-1', draft: null});

  // Auto-tune and bulk tune must not overwrite or prematurely clear each other.
  s = modelsPageReducer(s, {type: 'BULK_TUNE_PROGRESS', index: 1, total: 3, label: 'Alpha'});
  s = modelsPageReducer(s, {type: 'AUTO_TUNE_START', endpointId: 'ep-1'});
  expect(s.autoTuningId).toBe('ep-1');
  expect(s.bulkTuning).toEqual({kind: 'running', index: 1, total: 3, label: 'Alpha'});

  s = modelsPageReducer(s, {type: 'AUTO_TUNE_END'});
  expect(s.autoTuningId).toBe('');
  expect(s.bulkTuning).toEqual({kind: 'running', index: 1, total: 3, label: 'Alpha'});

  s = modelsPageReducer(s, {type: 'AUTO_TUNE_START', endpointId: 'ep-2'});
  s = modelsPageReducer(s, {type: 'BULK_TUNE_FINISH', notice: {text: 'Tuned 3 models.', error: false}});
  expect(s.bulkTuning).toEqual({kind: 'idle'});
  expect(s.autoTuningId).toBe('ep-2');
  expect(s.bulkNotice).toEqual({text: 'Tuned 3 models.', error: false});
});

test('managedAiReducer preserves user toggles on refused save and resets on clean sync', () => {
  let s = createInitialManagedAiState(managedFixture);
  expect(s.enableModels).toBe(true);
  s = managedAiReducer(s, {type: 'SET_ENABLE_MODELS', value: false});
  s = managedAiReducer(s, {type: 'SET_HAS_DRAFT_KEY', value: true});

  // Refused save clears draft key flag while preserving chosen toggles.
  s = managedAiReducer(s, {type: 'SYNC_SERVER', managedAi: managedFixture, refused: true});
  expect(s.hasDraftKey).toBe(false);
  expect(s.enableModels).toBe(false);

  // Clean sync restores server defaults.
  s = managedAiReducer(s, {type: 'SYNC_SERVER', managedAi: managedFixture, refused: false});
  expect(s.enableModels).toBe(true);
});
