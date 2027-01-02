/* docs/editions.md: the synthetic standalone shell of app.spec.ts (ADR 0084 step 3b).
 * The specs of an extension package use it too. They import test and expect from this file,
 * because only frontend/ holds node_modules. No Django, model, guest or credentials. */
import {expect, type Page, type Route} from '@playwright/test';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
export {test, expect, type Browser, type Page, type Route} from '@playwright/test';

export const root = resolve(import.meta.dirname, '../../..');
/* docs/editions.md: what the specs of an extension add to these fixtures. The open specs add nothing.
 * An extension's harness fills these before its specs run: the labels of its Admin tabs (TAB_LABELS), the slot entries that its server offers
 * (`shell.extensions`), and the app routes that its specs serve themselves before start() serves the rest. The open
 * edition offers no entry. */
export const offered: Record<string, string[]> = {};
/** The server's labels of the Admin tabs; an extension's harness adds the labels of its own tabs. */
export const TAB_LABELS: Record<string, string> = {overview: 'Overview', models: 'Models', voice: 'Voice', connectors: 'Connectors', skills: 'Skills and plugins',
  network: 'Network', people: 'People', groups: 'Groups', security: 'Security'};
export const SPEC_ROUTES = new Set(['/company/members', '/company/announcements/api/', '/account/apps/api/', '/account/model/api/', '/account/files-preferences', '/account/getting-started']);
/** The fields that an extension's server adds to the bootstrap account and shell, and to the Security page answer that
 * start() serves; the fields that its server adds to a model choice, by model key. The open specs add nothing. */
export const BOOTSTRAP_FIELDS: {account: Record<string, unknown>; shell: Record<string, unknown>} = {account: {}, shell: {}};
export const SECURITY_FIELDS: Record<string, unknown> = {};
export const CHOICE_FIELDS: Record<string, Record<string, unknown>> = {};
/** Record the offered entries on a page that mounts a view of the chat bundle without startApp. */
/** The offer of a server that does not offer a feature group: the offer without the entries that show only with the group. */
export const offeredWithout = (entries: Record<string, string[]>) =>
  Object.fromEntries(Object.entries(offered).map(([slot, ids]) => [slot, ids.filter(id => !entries[slot]?.includes(id))]));
export const offerSlots = (page: Page) => page.evaluate(value => (window as any).PlatformChatView.offerSlots(value), offered);
const include = readFileSync(resolve(root, 'tenancy/templates/tenancy/chat_assets.html'), 'utf8');
export const bundle = include.match(/chat-assets\/([^']+)/)![1];
const assetCache = new Map<string, string>();
const assetBufferCache = new Map<string, Buffer>();
export const asset = (name: string) => {
  let cached = assetCache.get(name);
  if (cached === undefined) {
    cached = readFileSync(resolve(root, 'tenancy/static/tenancy', name), 'utf8');
    assetCache.set(name, cached);
  }
  return cached;
};
const assetBuffer = (name: string) => {
  let cached = assetBufferCache.get(name);
  if (cached === undefined) {
    cached = readFileSync(resolve(root, 'tenancy/static/tenancy', name));
    assetBufferCache.set(name, cached);
  }
  return cached;
};
export const conversation = '20000000-0000-4000-8000-000000000001';
export const bot = '30000000-0000-4000-8000-000000000001';

// The strip draws with the rail; wait for it briefly, because isVisible() does not wait (slow CI, 2026-10-19).
export const shown = (locator: ReturnType<Page['locator']>) => locator.waitFor({state: 'visible', timeout: 5000}).then(() => true, () => false);

export function bootstrap(overrides: Record<string, unknown> = {}) {
  return {
    schema: 1, bundle,
    member: {display_name: 'Alice Admin', role: 'Security administrator', organization: 'Fixture Company', timezone: 'Europe/London',
      // ADR 0188 amendment (2026-10-21): the fixture member turned the Move to Trash question off; its own tests turn it on.
      appearance: {theme: 'dark', layout: 'workspace', url: '/account/appearance', confirm_trash: false, files_preferences_url: '/account/files-preferences',
        bot_order: [] as string[], bot_order_url: '/account/bot-order'} as
        {theme: string; layout: string; url: string; confirm_trash?: boolean; files_preferences_url?: string; bot_order?: string[]; bot_order_url?: string}},
    account: {...structuredClone(BOOTSTRAP_FIELDS.account), email: 'alice@example.com',
      memberships: [{id: 'm1', organization: 'Fixture Company', role: 'Security administrator', selected: true}],
      logout_url: '/accounts/logout/', vm_recovery_url: null as string | null},
    shell: {...structuredClone(BOOTSTRAP_FIELDS.shell), chat: true, desktop: {configured: true, renewable: true, locked_down: false, provisioned: true, state: 'Awake'},
      settings: true, company_tabs: ['overview', 'groups'],
      company_tab_labels: {...TAB_LABELS},
      company_tab: 'overview', models_task: 'choose', models_current_label: '', model_selection_available: true,
      extensions: {offered: structuredClone(offered)}},
    notices: {connector: null, settings: null, network: null, connector_result: null},
    snapshots: {
      connections: {selected: null, slots: [], providers: [], history: []},
      groups: {action: '/company/groups', effective_action: '/company/groups', network_revision: null,
        people: [{id: 'person-1', name: 'Alice Admin', email: 'alice@example.com'}], model_choices: [],
        browser_company_enabled: false, review_classes: ['shell', 'connector'],
        company_review_revision: null, company_review: null,
        groups: [{id: 'group-1', name: 'Engineering', revision: 1, subjects: ['person-1'], hostnames: [], model_revision: null,
          inherit_models: true, allowed_models: [], default_model: '', browser_revision: null, browser_enabled: false, review_revision: null, review: {}}]},
    },
    ...overrides,
  };
}

export type ChatAnswer = ({status?: number} & ({json?: unknown; sse?: never; before?: never; after?: never} | {sse: unknown; json?: never; before?: string; after?: string})) | undefined;
export async function start(page: Page, {data = bootstrap() as unknown, status = 200, hash = '', files = false,
  chat = (() => undefined) as (action: string, body: any) => ChatAnswer | Promise<ChatAnswer>,
  serviceProbeStatus = (() => 200) as () => number,
  serviceProbe = null as ((route: Route) => Promise<void>) | null,
  desktop = (() => undefined) as (path: string) => {status?: number; json?: unknown} | undefined} = {}) {
  const requests: string[] = [];
  await page.route('https://app.test/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/__harness/home.css') return route.fulfill({contentType: 'text/css; charset=utf-8', body: assetBuffer('home.css')});
    if (url.pathname === '/__harness/appearance.css') return route.fulfill({contentType: 'text/css; charset=utf-8', body: assetBuffer('appearance.css')});
    if (url.pathname === '/static/tenancy/chat-assets/' + bundle) return route.fulfill({contentType: 'application/javascript; charset=utf-8', body: assetBuffer('chat-assets/' + bundle)});
    if (url.pathname === '/__harness/app.js') return route.fulfill({contentType: 'application/javascript; charset=utf-8', body: assetBuffer('app.js')});
    if (url.pathname.startsWith('/api/announcements') || url.pathname.startsWith('/api/alerts/') || url.pathname.startsWith('/api/session/')
        || url.pathname === '/account/library' || url.pathname.startsWith('/account/library/')
        || url.pathname === '/account/routine-inbox'
        || SPEC_ROUTES.has(url.pathname)) return route.fallback();
    if (url.pathname === '/api/service-health') {
      requests.push('service-health');
      expect(route.request().method()).toBe('GET');
      if (serviceProbe) return serviceProbe(route);
      const probeStatus = serviceProbeStatus();
      return route.fulfill(probeStatus === 204 || probeStatus === 200
        ? {status: 204, body: ''}
        : {status: probeStatus, json: probeStatus === 401 ? {error: 'signed-out', login_url: '/accounts/login/'} : {}});
    }
    if (url.pathname === '/api/bootstrap') {
      requests.push('bootstrap');
      expect(route.request().method()).toBe('GET');
      return route.fulfill({status, json: data});
    }
    if (url.pathname.startsWith('/workspace/files/')) return route.fallback();
    // A test that serves the built chunks (serveChunks) registers that route first.
    if (url.pathname.startsWith('/static/tenancy/chat-assets/')) return route.fallback();
    if (url.pathname.startsWith('/chat/')) {
      const action = url.pathname.split('/').at(-1)!;
      requests.push(action);
      expect(route.request().headers()['x-client-version']).toBeTruthy();
      const body = route.request().postDataJSON();
      const answer = await chat(action, body);
      if (answer) return route.fulfill('sse' in answer
        ? {status: answer.status ?? 200, body: `${answer.before ?? ''}data: ${JSON.stringify(answer.sse)}\n\n${answer.after ?? ''}`, contentType: 'text/event-stream'}
        : {status: answer.status ?? 200, json: answer.json ?? {}});
      let result: unknown = [];
      if (action === 'authorize') result = {csrf: 'chat-csrf'};
      if (action === 'create' || action === 'ensure') result = conversation;
      if (action === 'conversation_bot') result = {bot, bot_version: bot, name: 'Assistant'};
      if (action === 'bots') result = [{id: bot, name: 'Assistant', default: true}];
      if (action === 'history_page') result = {turns: [{message: '00000000-0000-4000-8000-000000000001', cursor: 1,
        run: '10000000-0000-4000-8000-000000000001', text: 'Question 1', chunks: ['Answer 1'], state: 'completed',
        outcome: 'completed', actions: []}], next_before: null};
      if (action === 'stream_page') return route.fulfill({status: 503});
      if (action === 'history_page') expect(body.conversation).toBe(conversation);
      return route.fulfill({json: result});
    }
    if (files && url.pathname === '/desktop/authorize') {
      expect(route.request().headers()['x-csrftoken']).toBe('page-csrf');
      expect(route.request().postDataJSON()).toEqual({});
      return route.fulfill({json: {csrf: 'runtime-files-csrf', renewable: true, eligibility_pending: true}});
    }
    const desktopAnswer = url.pathname.startsWith('/desktop/') ? desktop(url.pathname) : undefined;
    if (desktopAnswer) return route.fulfill({status: desktopAnswer.status ?? 200, json: desktopAnswer.json ?? {}});
    if (url.pathname.startsWith('/desktop/')) return route.fulfill({status: 503, json: {}});
    if (url.pathname.startsWith('/accounts/login')) return route.fulfill({contentType: 'text/html', body: '<p>Sign in</p>'});
    if (url.pathname === '/company/groups') return route.fulfill({json: {}});
    if (url.pathname === '/company/logo') return route.fulfill({contentType: 'image/png', body: Buffer.from(
      'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==', 'base64')});
    if (url.pathname === '/company/security/api/') return route.fulfill({json: {schema: 1,
      organization: {name: 'Fixture Company', /* then the policy of the page */ sign_in_policy: 'password', sign_in_policy_label: 'Passwords allowed'},
      roles: [{key: 'member', label: 'Member'}], logo_url: '/company/logo?v=abc', history: [],
      ...structuredClone(SECURITY_FIELDS)}});
    return route.fulfill({contentType: 'text/html; charset=utf-8', body: `<!doctype html><html><head>
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <link rel="stylesheet" href="/__harness/home.css">
      <link rel="stylesheet" href="/__harness/appearance.css">
      <script src="/static/tenancy/chat-assets/${bundle}" defer></script>
      <script src="/__harness/app.js" defer></script></head><body>
      <form id="csrf-source" hidden><input name="csrfmiddlewaretoken" value="page-csrf"></form>
      <div id="app-root" data-bootstrap="/api/bootstrap" data-login-url="/accounts/login/"><p>Loading your workspace…</p></div></body></html>`});
  });
  if (page.url().startsWith('https://app.test/')) await page.goto('about:blank');
  await page.goto('https://app.test/' + hash);
  return requests;
}

// The owner (2026-11-03): the account button opens a short menu; its Settings item opens the Account drawer.
export async function openAccount(page: Page) {
  await page.locator('#account-button').click();
  await page.locator('#account-menu-settings').click();
}
// The sizes of a company.
export const SIZE_CHOICES = [
  {value: 'small', label: 'Small · 4 GB memory, 4 processors, 20 GB disk', memory_gib: 4, vcpus: 4, disk_gib: 20},
  {value: 'medium', label: 'Medium · 8 GB memory, 4 processors, 40 GB disk', memory_gib: 8, vcpus: 4, disk_gib: 40},
  {value: 'large', label: 'Large · 16 GB memory, 8 processors, 80 GB disk', memory_gib: 16, vcpus: 8, disk_gib: 80}];
export function sizedPeopleFixture(theme = 'dark') {
  const data: any = bootstrap();
  data.member.appearance.theme = theme;
  data.shell.company_tabs = ['overview', 'people'];
  const row = {role: 'Member', roles: ['member'], status: 'Active', status_value: 'active', teams: ['Sales'], editable: true, protected_reason: '', computer_size: ''};
  data.snapshots.company = {company: 'Fixture Company', viewer: 'Alice Admin', email: 'alice@example.test', role: 'Company owner', teams: [],
    model: 'Default', connectors: [], network: 'None', computer_size: 'Small · 4 GB memory, 4 processors (company default)', people: {
      can_manage_roles: false, can_manage_sizes: true, roles: [['member', 'Member']], invitations: true,
      rows: [{...row, id: 'alice', name: 'Alice Admin', email: 'alice@example.test'},
        {...row, id: 'ben', name: 'Ben Ortiz', email: 'ben@example.test'},
        {...row, id: 'chloe', name: 'Chloe Park', email: 'chloe@example.test', computer_size: 'large'},
        {...row, id: 'dan', name: 'Dan Lee', email: 'dan@example.test', status: 'Deleted', status_value: 'deleted', editable: false}],
      actions: {invite: '/people/invite', status: '/people/status', size: '/people/size', default_size: '/company/size'},
      sizes: {default: 'small', choices: SIZE_CHOICES,
        applies: 'A change applies the next time the computer starts from cold. Open windows and unsaved work in that computer are lost then; its files are kept.'}}};
  return data;
}

export const MODEL_NAMES: Record<string, string> = {'endpoint:haiku': 'Haiku', 'endpoint:sonnet': 'Sonnet', 'endpoint:qwen': 'Qwen'};
export const MODEL_IDS: Record<string, string> = {'endpoint:haiku': 'claude-haiku-4-5', 'endpoint:sonnet': 'claude-sonnet-5', 'endpoint:qwen': 'qwen'};
export function modelPicker(forBot: string, current: string, choice = '', dropped = false) {
  // As the server answers: `current_label` and each choice's `name` are the display name alone; each label adds the model id.
  return {bot: forBot, current, current_label: MODEL_NAMES[current], current_model: MODEL_IDS[current],
    default: 'endpoint:sonnet', choice, choice_dropped: dropped, choices: [
    {key: 'endpoint:haiku', label: 'Haiku · claude-haiku-4-5', name: 'Haiku', model: 'claude-haiku-4-5', rates: {input: 1000000, output: 5000000}},
    {key: 'endpoint:sonnet', label: 'Sonnet · claude-sonnet-5', name: 'Sonnet', model: 'claude-sonnet-5', rates: {input: 2000000, output: 10000000}},
    {key: 'endpoint:qwen', label: 'Qwen · qwen', name: 'Qwen', model: 'qwen', rates: null}].map(item => ({...item, ...CHOICE_FIELDS[item.key]}))};
}

/** The member's per-bot model picks as the server would answer them (ADR 0083 amendment 2026-10-11). */
export async function botModels(page: Page, picks: Record<string, string> = {}, refuse = false) {
  // `reads` counts the picker reads; it is not enumerable, so it is not part of what was posted.
  const posted: unknown[] & {reads?: number} = Object.defineProperty([], 'reads', {value: 0, writable: true});
  await page.route('https://app.test/account/model/api/**', route => {
    const request = route.request();
    if (request.method() === 'POST') {
      const body = request.postDataJSON();
      posted.push(body);
      // The CSRF cookie is HttpOnly, so the token must come from the page.
      expect(request.headers()['x-csrftoken']).toBe('page-csrf');
      if (refuse) return route.fulfill({status: 409, json: {error: 'Choose one of the listed models.'}});
      picks[body.bot] = body.model;
      return route.fulfill({json: modelPicker(body.bot, body.model || 'endpoint:sonnet', body.model)});
    }
    const forBot = new URL(request.url()).searchParams.get('bot')!;
    posted.reads!++;
    return route.fulfill({json: modelPicker(forBot, picks[forBot] || 'endpoint:sonnet', picks[forBot] || '')});
  });
  return posted;
}

export function accountData(theme = 'dark') {
  const data = bootstrap();
  Object.assign(data.member.appearance, {theme, text_size: 100});
  Object.assign(data.shell, {alerts: true, activity_notice: {presence: true, retention_days: 7,
    shared: ['Whether you are active', 'Each of your agents'], not_shared: ['Your messages']}});
  Object.assign(data, {about: {product: 'Dezk', description: '', copyright: '', notices_url: '/notices/',
    build: {version: '2026.10.20', build: '7', commit: 'abc', built_at: ''},
    person: {name: 'Alice Admin', email: 'alice@example.com'}, company: 'Fixture Company', roles: []}});
  return data;
}
export async function startAccount(page: Page, data = accountData(), hash = '', bots?: object[]) {
  await start(page, {data, hash, chat: action => action === 'bots' && bots ? {json: bots} : undefined});
}

/** The Network tab with an empty company policy. */
export function networkFixture() {
  const data=bootstrap() as any;data.shell.company_tabs=['overview','network'];
  data.snapshots.network={can_edit_policy:false,preview:'/preview',action:'/policy',revision:null,saved_at:'',mode:'none',served_mode:'',observe_action:'',observation:null,
    company_defaults:[],company_restrictions:[],company_locks:[],team_grants:{},company_address_grants:[],company_address_restrictions:[],company_address_locks:[],team_address_grants:{},
    teams:[{id:'group-1',name:'Engineering'}],groups:[],egress_action:'',egress_requests:[]};
  return data;
}

/* ADR 0178 amendment 2026-10-21 (product owner): Admin › Overview is a company header and cards. */
/** A role of the Overview fixtures; an extension's harness adds its roles to OVERVIEW_TABS and OVERVIEW_ROLES. */
export type OverviewRole = string;

export const OVERVIEW_TABS: Record<OverviewRole, string[]> = {
  owner: ['overview', 'models', 'connectors', 'network', 'people', 'security'],
  company: ['overview', 'models', 'connectors', 'people'],
  security: ['overview', 'network', 'people', 'security'],
};

export const OVERVIEW_ROLES: Record<OverviewRole, string> = {owner: 'Company owner', company: 'Company administrator',
  security: 'Security administrator'};

export function overviewData(role: OverviewRole = 'owner', {theme = 'dark', model = true, logo = false} = {}) {
  const data = bootstrap() as any;
  const tabs = OVERVIEW_TABS[role];
  Object.assign(data.member, {role: OVERVIEW_ROLES[role], timezone: 'America/New_York'});
  Object.assign(data.member.appearance, {theme});
  Object.assign(data.shell, {company_tabs: tabs, company_tab: 'overview'});
  data.shell.company_tab_labels = {...data.shell.company_tab_labels, activity: 'Activity'};
  const security = tabs.includes('security') ? '/company/security/' : '';
  data.snapshots.company = {company: 'Fixture Company', viewer: 'Alice Admin', email: 'alice@example.com', role: OVERVIEW_ROLES[role],
    teams: ['Engineering', 'Support'], computer_size: 'Small · 4 GB memory, 4 processors (company default)', people: null,
    model: tabs.includes('models') ? (model ? {name: 'GPT5.6 Luna', key_source: 'company'} : {name: '', key_source: ''}) : null,
    connectors: tabs.includes('connectors') ? [{name: 'gitlab-mcp', audience: 'everyone', state: ''}, {name: 'docs', audience: 'Engineering', state: 'turned off'}] : null,
    network: tabs.includes('network') ? {saved_at: '2026-10-15T10:20:00Z'} : null,
    security, logo: logo ? '/company/logo?v=abc' : '', logo_manage: security ? `${security}#logo` : ''};
  if (security) data.snapshots.security = {api: '/company/security/api/'};
  return data;
}

export const overviewHash = `#conversation=${conversation}&drawer=settings&tab=overview`;

export const REQUEST_CLOCK_MS = Date.parse('2030-01-01T12:00:01Z');

export async function pausedRequestClock(page: Page, {observe, timestamps = []}: {observe: string[]; timestamps?: string[]}) {
  await page.clock.pauseAt(new Date(REQUEST_CLOCK_MS));
  await observeFixtureRequests(page, {observe, timestamps});
}

export const fixtureTaskTurnPages = new WeakSet<Page>();

export async function installFixtureTaskTurn(page: Page) {
  if (fixtureTaskTurnPages.has(page)) return;
  await page.addInitScript(() => {
    if (window !== window.top) return;
    (window as any).fixtureTaskTurn = (callback: () => void) => {
      const task = new MessageChannel();
      task.port1.onmessage = () => {task.port1.close(); task.port2.close(); callback();};
      task.port2.postMessage(null);
    };
  });
  fixtureTaskTurnPages.add(page);
}

/* JSON mode waits for json(); finite mode waits for body or native stream-reader completion. */
export function fixtureRequestObserver({observe, timestamps = [], finite = false}: {observe: string[]; timestamps?: string[]; finite?: boolean}) {
  if (window !== window.top) return;
  const original = window.fetch.bind(window);
  const observedPaths = new Set([...observe, ...timestamps]), timedPaths = new Set(timestamps);
  const waiting = new Set<() => void>(), paths = new Map<string, number>();
  const taskTurn = (callback: () => void) => (window as any).fixtureTaskTurn(callback);
  let pending = 0, total = 0;
  const state = (window as any)[finite ? 'finiteFixtureRequests' : 'requestClockFixture'] = {times: [] as number[],
    pending: () => [...paths.entries()],
    snapshot: () => ({pending, total, paths: [...paths.entries()]}),
    whenIdle: () => new Promise<void>(resolve => {
      const check = () => {
        if (pending) waiting.add(check);
        else taskTurn(() => pending ? check() : resolve());
      };
      check();
    })};
  window.fetch = async (input, init) => {
    let path = '', matchesFinite = false;
    try {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
      const parsed = new URL(url, location.href);
      path = parsed.pathname;
      matchesFinite = parsed.hostname === 'app.test' && !parsed.href.includes('/stream_page');
    } catch { /* Delegate invalid or non-base URLs to fetch unchanged. */ }
    if (finite ? !matchesFinite : !observedPaths.has(path)) return original(input, init);
    if (timedPaths.has(path)) state.times.push(Date.now());
    pending++; total++; paths.set(path, (paths.get(path) ?? 0) + 1);
    let completed = false;
    const finish = () => {
      if (completed) return;
      completed = true;
      // Release through a real task after observer completion work.
      // MessageChannel is not controlled by the fake clock.
      taskTurn(() => {
        pending--;
        const left = (paths.get(path) ?? 1) - 1;
        if (left) paths.set(path, left); else paths.delete(path);
        if (!pending) {const checks = [...waiting]; waiting.clear(); for (const check of checks) check();}
      });
    };
    try {
      const response = await original(input, init);
      if (finite) {
        const type = (response.headers.get('Content-Type') || '').split(';', 1)[0].trim().toLowerCase();
        if (['text/event-stream', 'application/x-ndjson', 'application/ndjson'].includes(type)) {
          // Retain native readers and promises; a released lock is not body completion.
          const observeEnd = <T>(promise: Promise<T>) => {void promise.then(finish, finish); return promise;};
          const stream = response.body;
          for (const method of ['arrayBuffer', 'blob', 'formData', 'json', 'text', 'bytes']) {
            const consume = (response as any)[method];
            if (typeof consume !== 'function') continue;
            (response as any)[method] = function(...args: any[]) {
              const ownsBody = this === response && !response.bodyUsed && !stream?.locked;
              const result = Reflect.apply(consume, this, args) as Promise<unknown>;
              return ownsBody ? observeEnd(result) : result;
            };
          }
          if (!stream) finish();
          else {
            const getReader = stream.getReader, cancelBody = stream.cancel;
            let current: {released: boolean; cancelling: boolean} | undefined;
            stream.getReader = function(...args: any[]) {
              const reader = Reflect.apply(getReader, this, args);
              if (this !== stream) return reader;
              const owner: {released: boolean; cancelling: boolean} = current = {released: false, cancelling: false};
              const attached = () => current === owner && !owner.released;
              const completed = () => {if (attached() && !owner.cancelling) finish();};
              // Native releaseLock rejects closed even if a new reader can still read the body.
              void reader.closed.then(completed, completed);
              const release = reader.releaseLock, read = reader.read, cancel = reader.cancel;
              reader.releaseLock = function() {
                const result = Reflect.apply(release, this, []);
                if (this === reader) owner.released = true;
                return result;
              };
              reader.read = function(...args: any[]) {
                const result = Reflect.apply(read, this, args) as Promise<ReadableStreamReadResult<Uint8Array>>;
                if (this === reader) void result.then((chunk: ReadableStreamReadResult<Uint8Array>) => {
                  if (chunk.done) completed();
                }, () => { /* reader.closed observes terminal errors; an invalid read need not end the body. */ });
                return result;
              };
              reader.cancel = function(...args: any[]) {
                const ownsBody = this === reader && attached();
                if (ownsBody) owner.cancelling = true;
                const result = Reflect.apply(cancel, this, args) as Promise<void>;
                return ownsBody ? observeEnd(result) : result;
              };
              return reader;
            };
            stream.cancel = function(...args: any[]) {
              const ownsBody = this === stream && !stream.locked;
              const result = Reflect.apply(cancelBody, this, args);
              return ownsBody ? observeEnd(result) : result;
            };
          }
        } else try {void response.clone().arrayBuffer().then(finish, finish);} catch {finish();}
      } else {
        if (!response.ok || response.redirected || !(response.headers.get('Content-Type') || '').includes('application/json')) finish();
        const json = response.json.bind(response);
        response.json = async () => {try {return await json();} finally {finish();}};
      }
      return response;
    } catch (error) {finish(); throw error;}
  };
}

export async function observeFixtureRequests(page: Page, options: {observe: string[]; timestamps?: string[]}) {
  await installFixtureTaskTurn(page);
  await page.addInitScript(fixtureRequestObserver, options);
}

/* Wait for selected JSON reads and their observer task turns. */
export async function settleFixtureRequests(page: Page) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    await Promise.race([
      page.evaluate(() => (window as any).requestClockFixture.whenIdle()),
      new Promise<never>((_, reject) => {timer = setTimeout(() => reject(new Error('Fixture JSON requests did not settle within 10 s.')), 10_000);}),
    ]);
  } catch (error) {
    const pending = await page.evaluate(() => (window as any).requestClockFixture?.pending() ?? 'no request observer').catch(String);
    throw new Error(`${String(error)} Pending fixture paths: ${JSON.stringify(pending)}`);
  } finally {clearTimeout(timer);}
}

export async function stepRequestClock(page: Page, total: number, {step = 500, settle = () => settleFixtureRequests(page)}: {step?: number; settle?: () => Promise<void>} = {}) {
  await settle();
  for (let elapsed = 0; elapsed < total; elapsed += step) {
    await page.clock.runFor(Math.min(step, total - elapsed));
    await settle();
  }
}

/* The assistant routine fixtures of app.spec.ts, which the assistant cases of an extension use too. */
export const routineId = '40000000-0000-4000-8000-000000000001';
export const adminRoutine = {id: routineId, name: 'Weekly people summary', prompt: 'List new members.', revision: 1,
  schedule: {frequency: 'weekly', days: [0], month_day: null, time: '08:00', time_zone: 'Europe/Berlin'},
  schedule_text: 'Every Monday at 08:00 (Europe/Berlin)', next_run_at: '2026-10-26T07:00:00+00:00',
  last_run_at: '2026-10-19T07:00:05+00:00', last_status: 'ready', status_text: 'Ready', paused: false, pause_text: null,
  running: false, queued: false};
export const routineListing = (routines: unknown[], extra: Record<string, unknown> = {}) => ({routines, time_zone: 'Europe/London',
  starters: [{label: 'People and invitations', name: 'New members and pending invitations', prompt: 'List members who joined.',
    schedule: {frequency: 'weekly', days: [0], time: '08:00'}}],
  cost: {estimate_micro_usd: 123_000, max_steps: 8}, limits: {name: 60, prompt: 2000, routines: 20}, ...extra});
/** Open the panel's Routines view of the open assistant. */
export async function assistantRoutinesView(page: Page) {
  const views = page.getByRole('group', {name: 'Assistant panel views'});
  await views.getByRole('button', {name: 'Routines'}).click();
  await expect(views.getByRole('button', {name: 'Routines'})).toHaveAttribute('aria-pressed', 'true');
}
/* The speaker fixtures. Screenshots go to SPEAKER_SHOTS when it is set; the suite never needs them. */
export const SHOTS = process.env.SPEAKER_SHOTS;
export const shot = async (page: Page, name: string) => { if (SHOTS) await page.screenshot({path: `${SHOTS}/${name}.png`, animations: 'disabled'}); };
export const suggested = {id: 'call-1', after: 1, name: 'Daily active users', prompt: 'List the members with status active.',
  schedule: {frequency: 'daily', days: [], month_day: null, time: '08:00', time_zone: 'America/New_York'},
  schedule_text: 'Every day at 08:00 (America/New_York)', saved: false};
/** The colours of one message: its label, time and text, its block, the bar, and what lies behind the block. */
export async function speakerColours(message: import('@playwright/test').Locator) {
  return message.evaluate(node => {
    const behind = (start: Element | null) => {
      for (let item = start; item; item = item.parentElement) {
        const value = getComputedStyle(item).backgroundColor;
        if (!/rgba\(.*,\s*0\)$/.test(value) && value !== 'transparent') return value;
      }
      return 'rgb(255, 255, 255)';
    };
    const style = getComputedStyle(node);
    const text = node.querySelector('.chat-user, .chat-answer') || node;
    return {who: node.querySelector('.said-who') ? getComputedStyle(node.querySelector('.said-who')!).color : null,
      time: node.querySelector('.said-time') ? getComputedStyle(node.querySelector('.said-time')!).color : null,
      text: getComputedStyle(text).color, block: behind(node), page: behind(node.parentElement),
      bar: style.borderLeftColor, barWidth: style.borderLeftWidth, align: style.textAlign};
  });
}

// ADR 0178 test 27. Each scheme's own surfaces, from home.css (Graphite) and appearance.css (the other seven schemes).
// A visible element painted with a surface of another scheme has not followed the member's choice.
export const SCHEME_SURFACES: Record<string, string[]> = {
  dark: ['#09090b', '#111114', '#1b1b20', '#121215', '#1c1c21', '#24242b', '#1e1e24', '#0a0a0c', '#0e0e11', '#070709', '#131a29', '#050506', '#0b0b0e', '#0d0d10', '#0a0a0d'],
  light: ['#f7f7f8', '#f5f5f7', '#f2f2f5', '#f3f3f5', '#ebebef', '#e2e2e8', '#e8e8ee', '#fafafa', '#f9f9fb', '#f0f0f3', '#ecf2fe', '#f0f0f4', '#f8f8fa'],
  graphite: ['#0e1013', '#15181d', '#1d2128', '#232830', '#2b313a', '#202731', '#0b0d10', '#111418'],
  daylight: ['#eceff2', '#e2e6eb', '#f7f8fa', '#e0e8ee', '#e6eaee', '#dce2e8', '#d3e3ea', '#f1f3f5', '#d9e8ee', '#e4e8ec'],
  paper: ['#ece6da', '#e3dccd', '#f5f0e6', '#e4ddcc', '#e8e1d3', '#ddd5c4', '#dcd8c4', '#f0ebe0', '#d8e0d6', '#e6dfd2'],
  sage: ['#e6ebe6', '#dce3dc', '#f2f5f1', '#dbe5dd', '#e0e6e0', '#d5ddd5', '#cfe0d5', '#edf1ec', '#d3e3d8', '#dfe5df'],
  dusk: ['#1f2227', '#262a31', '#24282e', '#2a2e35', '#2d333c', '#2b3037', '#333840', '#2f3b47', '#1b1e22', '#293843', '#1a1d21'],
  contrast: ['#111821', '#263241', '#243552', '#101820', '#1a2440', '#172849'],
};
export const SCHEME_BACKGROUND: Record<string, string> = {dark: '#000000', light: '#ffffff', graphite: '#0e1013', daylight: '#eceff2', paper: '#ece6da', sage: '#e6ebe6', dusk: '#1f2227', contrast: '#000000'};
// The eight schemes and the names a member sees in Preferences.
export const SCHEMES = [['dark', 'Dark'], ['light', 'Light'], ['graphite', 'Graphite'], ['daylight', 'Daylight'], ['paper', 'Paper'], ['sage', 'Sage'], ['dusk', 'Dusk'], ['contrast', 'High Contrast']] as const;
export const rgbOf = (hex: string) => [1, 3, 5].map(index => parseInt(hex.slice(index, index + 2), 16));
export const cssRgb = (hex: string) => `rgb(${rgbOf(hex).join(', ')})`;

/* ADR 0209 phase 2: the built-in assistants as bots on the member's computer (app.spec.ts). The specs of an extension
 * add their own assistant (`AssistantBot`). */
export const adminBot = '30000000-0000-4000-8000-0000000000a1';
export const adminChat = '20000000-0000-4000-8000-0000000000a1';
/** One built-in assistant bot of the fixture: its bot, conversation, shell flag and control-plane path. */
export type AssistantBot = {id: string; name: string; kind: string; conversation: string; flag: string; path: string};
export const ADMIN_ASSISTANT_BOT: AssistantBot = {id: adminBot, name: 'Admin assistant', kind: 'admin_assistant',
  conversation: adminChat, flag: 'admin_assistant', path: '/company/assistant/'};

export type ControlAnswer = {status?: number; json?: unknown};
/** ADR 0209 phase 2: the call events and signed answers of the assistant bot relay, and their outcomes. */
export const callId = (index: number) => `40000000-0000-4000-8000-${String(index).padStart(12, '0')}`;
export const assistantEvent = (name: string, call = callId(1), args: object = {kind: 'members'},
  assistant: AssistantBot = ADMIN_ASSISTANT_BOT) => ({
  schema: 1, call, kind: assistant.kind, bot: assistant.id, conversation: assistant.conversation, name, arguments: args,
  outside: ['file'], issued_at_ms: 1, deadline_at_ms: 150001, signature: 'a'.repeat(64)});
export const signed = (event: {call: string; name: string}, content = '{"rows":[]}', status = 'ok') =>
  ({schema: 1, call: event.call, name: event.name, status, content, signature: 'b'.repeat(64)});

export const resultOf = (relayed: {action: string; body: any}[], call: string) =>
  relayed.find(item => item.action === 'assistant_result' && item.body.answer.call === call)?.body;
export const failedOf = (relayed: {action: string; body: any}[], call: string) =>
  relayed.find(item => item.action === 'assistant_unavailable' && item.body.call === call)?.body;

export async function startAssistantBots(page: Page, {events = [] as object[], control = (() => ({json: {}})) as (url: string, body: any) => ControlAnswer | Promise<ControlAnswer>, repeat = false,
  chat = (() => undefined) as (action: string, body: any) => ChatAnswer, flag = true, files = null as null | ((path: string, body: Buffer | null) => {status?: number; json?: unknown; body?: Buffer}),
  state = (() => ({proposals: []})) as (url: URL) => object, assistants = [ADMIN_ASSISTANT_BOT]} = {}) {
  const relayed: {action: string; body: any}[] = [], posts: {url: string; body: any; csrf: string}[] = [], filesSeen: string[] = [];
  let listings = 0;
  const data = bootstrap();
  data.shell = {...data.shell, assistant_bots: flag, ...Object.fromEntries(assistants.map(item => [item.flag, flag]))} as typeof data.shell;
  await start(page, {data, chat: (action, body) => {
    if (action === 'bots') return {json: [{id: bot, name: 'Assistant', default: true},
      ...assistants.map(({id, name, kind}) => ({id, name, kind}))]};
    const mine = assistants.find(item => action === 'ensure' ? item.id === body.bot : item.conversation === body.conversation);
    const own = action === 'ensure' ? body.bot : mine?.id ?? null;
    if (action === 'ensure' && mine) return {json: mine.conversation};
    if (action === 'conversation_bot' && own) return {json: {bot: own, bot_version: own, name: mine!.name}};
    if (['history_page', 'stream_page', 'schedules', 'skills'].includes(action) && own)
      return action === 'history_page' ? {json: {turns: [], next_before: null}} : action === 'stream_page' ? {status: 503} : {json: []};
    if (action === 'assistant_calls') {
      relayed.push({action, body});
      // `repeat`: a call stays listed until this page ends it, as a pending call stays listed for every open page.
      return {json: {calls: repeat ? events.filter(item => !relayed.some(done => done.action !== 'assistant_calls'
        && (done.body.call ?? done.body.answer?.call) === (item as {call: string}).call)) : listings++ ? [] : events}};
    }
    if (['assistant_result', 'assistant_unavailable'].includes(action)) {
      relayed.push({action, body});
      return chat(action, body) || {json: action === 'assistant_result' ? {call: body.answer.call, state: 'answered'}
        : {call: body.call, state: 'failed'}};
    }
    return chat(action, body);
  }});
  await page.route('https://app.test/company/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/bot-state/')) return route.fulfill({json: state(url)});
    if (!assistants.some(item => url.pathname.startsWith(item.path))) return route.fallback();
    const body = route.request().postDataJSON();
    posts.push({url: url.pathname, body, csrf: route.request().headers()['x-csrftoken'] || ''});
    const answer = await control(url.pathname, body);
    return route.fulfill({status: answer.status ?? 200, json: answer.json ?? {}});
  });
  if (files) {
    await page.route('https://app.test/desktop/authorize', route => route.fulfill({json: {csrf: 'files-csrf'}}));
    await page.route('https://app.test/workspace/files/**', route => {
      const request = route.request(), url = new URL(request.url());
      expect(request.headers()['x-csrftoken']).toBe('files-csrf');
      const raw = request.postDataBuffer();
      filesSeen.push(url.pathname + (url.pathname.endsWith('/upload') ? ' ' + decodeURIComponent(request.headers()['x-workspace-path']) : ''));
      const answer = files(url.pathname, raw);
      return answer.body ? route.fulfill({status: answer.status ?? 200, body: answer.body, contentType: 'application/octet-stream'})
        : route.fulfill({status: answer.status ?? 200, json: answer.json ?? {}});
    });
  }
  return {relayed, posts, filesSeen};
}


/** The recovery reply of Manage computer, held until ``finish`` (app.spec.ts and the specs of an extension). */
export async function slowRecovery(page: Page, reply: (body: any) => {status?: number; json: any}) {
  const sent: any[] = [];
  let release: (() => void) | undefined;
  await page.route('https://app.test/workspace/recover', async route => {
    const body = route.request().postDataJSON();
    sent.push(body);
    await new Promise<void>(resolve => {release = resolve;});
    const answer = reply(body);
    return route.fulfill({status: answer.status ?? 200, json: answer.json});
  });
  return {sent, finish: async () => {
    await expect.poll(() => Boolean(release)).toBe(true);
    const go = release!; release = undefined; go();
  }};
}
/** Account › Manage computer with its recovery controls open (app.spec.ts and the specs of an extension). */
export async function openRecovery(page: Page, data = bootstrap(), phone = false) {
  data.account.vm_recovery_url = '/workspace/recover';
  await start(page, {data});
  // Maintenance is under Manage computer in the panel; a phone opens it as a restart hint does.
  // The page draws the panel after start returns; the event needs its listener.
  await page.locator('#manage-computer').waitFor({state: 'attached'});
  if (phone) await page.evaluate(() => window.dispatchEvent(new CustomEvent('platform:manage-computer')));
  else await page.locator('#manage-computer > summary').click();
  await expect(page.locator('#manage-computer')).toHaveAttribute('open', '');
  return page.locator('#vm-recovery');
}

/* The rail menu fixtures of app.spec.ts and the specs of an extension. */
/** A role of the rail menu fixtures; an extension's harness adds the shell fields of its roles to MENU_FIELDS. */
export type MenuRole = string;
export const MENU_FIELDS: Record<MenuRole, Record<string, unknown>> = {};
export function menuData(role: MenuRole, overrides: Record<string, unknown> = {}) {
  const data = bootstrap();
  const admin = role === 'owner' || role === 'administrator';
  Object.assign(data.shell, {alerts: true, settings: admin,
    company_tabs: admin ? ['overview', 'people', 'groups', 'models', 'security'] : []}, MENU_FIELDS[role], overrides);
  return data;
}
export async function startMenu(page: Page, role: MenuRole, {unread = 3, overrides = {} as Record<string, unknown>, appearance = {} as Record<string, unknown>, hash = ''} = {}) {
  await page.route('https://app.test/api/alerts/**', route => route.fulfill({json: {before: null, unread, events: []}}));
  const data = menuData(role, overrides);
  Object.assign(data.member.appearance, appearance);
  await start(page, {data, hash, chat: overrides.admin_assistant
    ? action => action === 'bots' ? {json: [{id: bot, name: 'Assistant', default: true}, {id: adminBot, name: 'Admin assistant', kind: 'admin_assistant'}]} : undefined
    : undefined});
  await expect(page.locator('#rail-menu')).toBeAttached();
  if (unread) await expect(page.locator('#alerts-button .alert-nav-count')).toBeAttached();
}
export const menuNames = (page: Page, group: 'work' | 'company') => page.locator(`#rail-menu [data-rail-group="${group}"] .rail-link`)
  .evaluateAll(links => links.filter(link => getComputedStyle(link).display !== 'none').map(link => link.getAttribute('aria-label')));

/* The rooms fixtures of app.spec.ts and the specs of an extension. */
export async function showRooms(page: Page) {
  const rooms = page.getByRole('navigation', {name: 'Rail views'}).getByRole('button', {name: 'Rooms', exact: true});
  if (await shown(rooms) && await rooms.getAttribute('aria-pressed') !== 'true') await rooms.click();
}
export async function openRoom(page: Page) {
  await showRooms(page);
  await page.locator('[data-room]').first().click();
}
export function roomsFixture() {
  const room = '50000000-0000-4000-8000-000000000001';
  const data = bootstrap() as any;
  data.shell.rooms = true;
  data.snapshots.rooms = {viewer: 'alice', chat: true, colleagues: [], visibilities: [],
    sources: [{value: 'mail', label: 'Example mail'}],
    actions: {create: '/r/create', join: '/r/join', leave: '/r/leave', delete: '/r/delete', 'remove-member': '/r/remove-member', 'add-member': '/r/add', 'invite-bot': '/r/invite',
      'accept-bot': '/r/accept', 'decline-bot': '/r/decline', 'remove-bot': '/r/remove', instructions: '/r/instructions', 'bot-profile': '/r/profile'},
    rooms: [{id: room, name: 'TEST', visibility: 'company', created_by: 'Alice Admin', joined: true,
      members: [{handle: 'alice', name: 'Alice Admin', removable: false}, {handle: 'bob', name: 'Bob Builder', removable: true}],
      bots: [{id: 'rb1', owner_name: 'Alice Admin', invited_by: 'Alice Admin', state: 'accepted', bot, mine: true, profile: ['mail'], profile_version: 1}],
      instructions: '', instructions_version: 0, can_edit_instructions: true, is_creator: true, members_edit_instructions: false}]};
  const routine = {id: '60000000-0000-4000-8000-000000000001', bot_name: 'Assistant', prompt: 'Post the open GitLab issues.',
    creator: 'Bob Builder', owner: 'Alice Admin', due: '2026-10-12T09:00:00Z', every_seconds: 604800, until: null, timezone: null,
    state: 'approval', reason: null, fired_count: 0, mine: true, created_by_me: false,
    approve: {sources: ['mail'], members: ['Alice Admin', 'Bob Builder']}};
  const thread = (routines: unknown[]) => ({room: {id: room, name: 'TEST', members: [], bots: [{id: 'rb1', owner: 'a', bot, owner_name: 'Alice Admin', name: 'Assistant'}]},
    posts: [{id: 'p1', sequence: 0, author_kind: 'routine', author: routine.id, author_name: 'Routine by Bob Builder',
      text: 'Post the open GitLab issues.', created: 1_800_000_000}], pending: [], routines});
  return {room, data, routine, thread};
}

/* ADR 0185: the runtime VM Files fixtures of app.spec.ts and the specs of an extension. */
export function vmEntry(name: string, kind = 'file', size = 20) {
  return {name, kind, size: kind === 'file' ? size : 0, modified_ns: 1700000000000000000};
}
export const vmRevision = 'a'.repeat(64);
export type VmCall = {operation: string; body: any};

/* A synthetic owner computer: folders by path, listed in pages of `pageSize` entries. */
export async function vmFiles(page: Page, folders: Record<string, ReturnType<typeof vmEntry>[]>, {state = () => 'awake', generation = () => 3,
  pageSize = 128, read, list, observe, start, upload = () => true, manage = () => false, stream = () => false, revision = () => vmRevision}: {state?: () => string; generation?: () => number; pageSize?: number; upload?: () => boolean; manage?: () => boolean; stream?: () => boolean; revision?: (path: string) => string;
  observe?: (body: any) => Promise<Parameters<import('@playwright/test').Route['fulfill']>[0]>;
  read?: (body: any) => Promise<Parameters<import('@playwright/test').Route['fulfill']>[0] | undefined>;
  list?: (body: any) => Parameters<import('@playwright/test').Route['fulfill']>[0] | undefined | Promise<Parameters<import('@playwright/test').Route['fulfill']>[0] | undefined>;
  start?: () => Parameters<import('@playwright/test').Route['fulfill']>[0] | undefined} = {}) {
  const calls: VmCall[] = [];
  await page.route('**/workspace/files/**', async route => {
    const operation = new URL(route.request().url()).pathname.split('/').at(-1)!;
    // The player's ranged GET carries its token in the path and no body or CSRF header.
    if (route.request().method() === 'GET') {
      // A range stays open, so the player waits rather than failing to decode synthetic bytes;
      // a request without a range is the whole-file download.
      const range = route.request().headers()['range'];
      calls.push({operation: 'media', body: {token: operation, range}});
      if (range === undefined) return route.fulfill({body: Buffer.alloc(16), headers: {'Content-Type': 'application/octet-stream',
        'Content-Disposition': 'attachment'}}).catch(() => {});
      return new Promise<void>(() => {});
    }
    const body = route.request().postDataJSON();
    calls.push({operation, body});
    expect(route.request().headers()['x-csrftoken']).toBe('runtime-files-csrf');
    expect(Object.keys(body)).not.toContain('owner');
    if (operation === 'status') return route.fulfill({json: {state: state(), generation: state() === 'awake' ? generation() : null, upload: state() === 'awake' && upload(), manage: state() === 'awake' && manage(), stream: state() === 'awake' && stream()}});
    if (operation === 'stream') return route.fulfill({json: {token: 'T'.repeat(43), type: 'video/mp4', size: 300 * 1024 * 1024}});
    // The computer's PDF rendering of a deck.
    if (operation === 'render') return route.fulfill({body: '%PDF-1.4\n%%EOF', headers: {'Content-Type': 'application/octet-stream',
      'X-File-Type': 'application/pdf', 'X-File-Name': body.path.replace(/\.pptx$/, '.pdf')}});
    // ADR 0185 amendment: the Files start route answers 202 with the status result.
    if (operation === 'start') return route.fulfill(start?.() ?? {status: 202, json: {state: state(), generation: null, upload: false}});
    if (operation === 'observe') return route.fulfill(observe ? await observe(body) : {json: {generation: generation(),
      size: Buffer.byteLength(`Contents of ${body.path}`), sha256: createHash('sha256').update(`Contents of ${body.path}`).digest('hex')}}).catch(() => {});
    if (operation === 'read') {
      const custom = await read?.(body);
      if (custom) return route.fulfill(custom).catch(() => {});
      const name = body.path.split('/').at(-1);
      return route.fulfill({body: `Contents of ${body.path}`, headers: {'Content-Type': 'application/octet-stream',
        'X-File-Type': name.endsWith('.md') ? 'text/markdown' : name.endsWith('.txt') ? 'text/plain' : 'application/octet-stream', 'X-File-Name': name}});
    }
    const custom = await list?.(body);
    if (custom) return route.fulfill(custom);
    const entries = folders[body.path];
    if (!entries) return route.fulfill({status: 404, json: {}});
    const first = body.after ? entries.findIndex(entry => entry.name === body.after) + 1 : 0;
    const slice = entries.slice(first, first + pageSize);
    return route.fulfill({json: {generation: generation(), revision: revision(body.path), entries: slice,
      next: first + pageSize < entries.length ? slice.at(-1)!.name : null}});
  });
  return calls;
}
export const lists = (calls: VmCall[]) => calls.filter(call => call.operation === 'list').map(call => call.body);
export const starts = (calls: VmCall[]) => calls.filter(call => call.operation === 'start').map(call => call.body);
/* A Files start opens no desktop: count the desktop's own start and the Computers fallback. */
export async function watchDesktopStarts(page: Page) {
  await page.evaluate(() => {
    (window as any).desktopStarts = 0;
    document.getElementById('connect-desktop')?.addEventListener('click', () => (window as any).desktopStarts++);
    document.addEventListener('platform-open-computers', () => (window as any).desktopStarts++);
  });
}
export async function expectNoDesktop(page: Page) {
  expect(await page.evaluate(() => (window as any).desktopStarts)).toBe(0);
  await expect(page.getByRole('button', {name: 'Release computer'})).toHaveCount(0);
  // Nothing covers the rail: the element at the Files view's centre is still inside it.
  expect(await page.evaluate(() => {
    const rail = document.getElementById('rail-files')!, box = rail.getBoundingClientRect();
    return rail.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
  })).toBe(true);
}
export const reads = (calls: VmCall[]) => calls.filter(call => call.operation === 'read').map(call => call.body);

/* Shared helpers extracted from app.spec.ts (all existing exports above preserved unchanged). */
import {test} from '@playwright/test';

/** Abort unmatched app.test requests immediately so tests never stall waiting on DNS. */
export function installAppTestAbort() {
  test.beforeEach(async ({context}) => {
    await context.route('https://app.test/**', route => route.abort('failed'));
  });
}

/** Advance a paused clock in 1-second steps until `done` returns truthy or `limit` ms elapse. */
export async function fastForwardUntil(page: Page, limit: number, done: () => Promise<boolean | undefined>) {
  for (let passed = 0; passed < limit && !await done(); passed += 1000) await page.clock.fastForward(1000);
}

/** Advance the page clock in steps while letting timers and microtasks settle. */
export async function runIdle(page: Page, ms: number, step = 500) {
  for (let elapsed = 0; elapsed < ms; elapsed += step) await page.clock.runFor(Math.min(step, ms - elapsed));
}

/** Run the page clock in steps until `condition` holds. */
export async function runUntil(page: Page, condition: () => Promise<boolean> | boolean, timeout = 20_000, step = 500) {
  await expect.poll(async () => { await page.clock.runFor(step); return await condition(); }, {timeout, intervals: [50]}).toBe(true);
}

/** Toggle `document.hidden` / `document.visibilityState` and dispatch `visibilitychange`. */
export async function setHidden(page: Page, hidden: boolean) {
  await page.evaluate(value => {
    Object.defineProperty(document, 'hidden', {configurable: true, get: () => value});
    Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => value ? 'hidden' : 'visible'});
    document.dispatchEvent(new Event('visibilitychange'));
  }, hidden);
}

/** Reload the shell page; assets load automatically from the harness HTML. */
export async function reloadShell(page: Page) {
  await page.reload();
}

/** Navigate through about:blank to `https://app.test/<hash>`; assets load automatically from the harness HTML. */
export async function reopen(page: Page, hash: string) {
  await page.goto('about:blank');
  await page.goto('https://app.test/' + hash);
}

/** Track finite app.test fixture reads (excluding stream_page) and return an async settle barrier. */
export async function pendingFixtureReads(page: Page) {
  await installFixtureTaskTurn(page);
  await page.addInitScript(fixtureRequestObserver, {observe: [], finite: true});
  const pending = new Set<import('@playwright/test').Request>(), seen = new Set<string>();
  let requestTotal = 0;
  const describe = (request: import('@playwright/test').Request) => `${request.method()} ${new URL(request.url()).pathname}`;
  page.on('request', request => {
    if (new URL(request.url()).hostname === 'app.test' && !request.url().includes('/stream_page')) {
      pending.add(request);
      requestTotal++;
      seen.add(describe(request));
    }
  });
  const done = (request: import('@playwright/test').Request) => { pending.delete(request); };
  page.on('requestfinished', done);
  page.on('requestfailed', done);
  return async () => {
    const maxPasses = 100, budget = 10_000, deadline = Date.now() + budget;
    let previousTotal = requestTotal, previousPageTotal = -1, quietPasses = 0;
    let pagePaths: unknown = [];
    const details = () => `Fixture reads still open: ${[...pending].map(describe).join(', ')}\nFixture paths seen: ${[...seen].join(', ')}\nPage-side fixture paths: ${JSON.stringify(pagePaths)}`;
    for (let pass = 0; pass < maxPasses && Date.now() < deadline; pass++) {
      await expect.poll(async () => {
        const state = await page.evaluate(() => {
          const fixture = (window as any).finiteFixtureRequests;
          if (!fixture) throw new Error('Finite fixture request observer is unavailable.');
          return fixture.snapshot() as {pending: number; total: number; paths: [string, number][]};
        });
        pagePaths = state.paths;
        return {network: pending.size, fetch: state.pending};
      }, {timeout: Math.min(5_000, Math.max(1, deadline - Date.now()))}).toEqual({network: 0, fetch: 0}).catch(error => {
        throw new Error(`${String(error)}\n${details()}`);
      });
      const state = await page.evaluate(() => new Promise<{pending: number; total: number; paths: [string, number][]}>(resolve => {
        const fixture = (window as any).finiteFixtureRequests, taskTurn = (window as any).fixtureTaskTurn;
        if (!fixture || typeof taskTurn !== 'function') throw new Error('Finite fixture request instrumentation is unavailable.');
        taskTurn(() => resolve(fixture.snapshot()));
      })).catch(error => { throw new Error(`${String(error)}\n${details()}`); });
      pagePaths = state.paths;
      if (Date.now() >= deadline) break;
      quietPasses = !pending.size && !state.pending && requestTotal === previousTotal && state.total === previousPageTotal ? quietPasses + 1 : 0;
      if (quietPasses === 2) return;
      previousTotal = requestTotal;
      previousPageTotal = state.total;
    }
    throw new Error(`Fixture reads did not settle within ${budget} ms or ${maxPasses} passes.\n${details()}`);
  };
}

/** Switch the left rail to the Agents view if visible and not already active. */
export async function showBots(page: Page) {
  const bots = page.getByRole('navigation', {name: 'Rail views'}).getByRole('button', {name: 'Agents', exact: true});
  if (await shown(bots) && await bots.getAttribute('aria-pressed') !== 'true') await bots.click();
}

/** Open the Agent settings modal and select the requested section tab. */
export async function openAgentSettings(page: Page, section: 'Edit agent' | 'Routines' | 'Skills' = 'Edit agent') {
  const modal = page.locator('#agent-settings');
  if (!await modal.isVisible()) {
    const opener = page.locator('#agent-pill:visible, #chat-agent-settings:visible, #show-panel:visible').first();
    await opener.waitFor({state: 'visible'});
    await opener.click();
    await expect(modal).toBeVisible();
  }
  const tab = modal.getByRole('tab', {name: new RegExp(`^${section}(?:,|$)`)});
  await tab.click();
  await expect(tab).toHaveAttribute('aria-selected', 'true');
  return modal;
}

/** Open Account › Appearance settings. */
export async function openAppearance(page: Page) {
  await openAccount(page);
  await page.locator('#account').getByText('Appearance', {exact: true}).first().click();
  await expect(page.getByRole('button', {name: 'Larger text'})).toBeVisible();
}

/** Assert the collapsed left strip menu fits cleanly below the view buttons without overlapping icons. */
export async function expectStripMenu(page: Page, where = '') {
  await expect(page.locator('[data-rail-toggle="menu"]')).toBeHidden();
  await expect(page.getByRole('navigation', {name: 'Rail views'}).getByRole('button', {name: 'Rail menu'})).toBeHidden();
  const strip = (await page.locator('.rail-strip').boundingBox())!, menu = (await page.locator('#rail-menu').boundingBox())!;
  const views = await page.locator('.rail-strip-button').evaluateAll(buttons => Math.max(...buttons
    .filter(button => button.checkVisibility()).map(button => button.getBoundingClientRect().bottom)));
  expect(menu.y, where).toBeGreaterThanOrEqual(views);
  expect(menu.y + menu.height, where).toBeLessThanOrEqual(strip.y + strip.height);
  for (const link of await page.locator('#rail-menu .rail-link:visible').all()) {
    await link.scrollIntoViewIfNeeded();
    const box = (await link.boundingBox())!, frame = (await page.locator('#rail-menu').boundingBox())!;
    expect(box.x, where).toBeGreaterThanOrEqual(strip.x);
    expect(box.x + box.width, where).toBeLessThanOrEqual(strip.x + strip.width);
    expect(box.y, where).toBeGreaterThanOrEqual(frame.y - 1);
    expect(box.y + box.height, where).toBeLessThanOrEqual(frame.y + frame.height + 1);
    await expect(link.locator('.rail-label')).toBeHidden();
  }
  let above = -Infinity;
  for (const box of await page.locator('#rail-menu .rail-link:visible').evaluateAll(links => links.map(link => link.getBoundingClientRect().toJSON()))) {
    expect(box.top, where).toBeGreaterThanOrEqual(above - 0.5);
    above = box.bottom;
  }
}

/** Open the rail search modal and return the search input locator. */
export async function openRailSearch(page: Page) {
  const box = page.getByRole('searchbox', {name: 'Search agents and rooms'});
  if (!(await box.isVisible())) {
    const view = await page.locator('#navigation-rail').getAttribute('data-view');
    const name = view === 'rooms' ? 'Search rooms' : 'Search agents';
    await page.getByRole('button', {name, exact: true}).click();
    await expect(box).toBeVisible();
  }
  return box;
}

/** Bootstrap fixture with Simple interface mode enabled. */
export function simpleBootstrap() {
  const data = bootstrap();
  Object.assign(data.member.appearance, {interface_mode: 'simple'});
  return data;
}

/** Live stream fixture delivering a single turn then returning 503 so polls stay quiet. */
export function quietLiveStream() {
  let consumed = false;
  const received = {turns: [{message: '00000000-0000-4000-8000-000000000002', cursor: 2,
    run: '10000000-0000-4000-8000-000000000002', text: 'Live stream received', chunks: ['Stream acknowledged'],
    state: 'completed', outcome: 'completed', actions: []}], next_before: null};
  return {
    chat: (action: string): ChatAnswer => action === 'stream_page' ? (consumed ? {status: 503} : {sse: received}) : undefined,
    async waitForFrame(page: Page) {
      await expect(page.getByText('Live stream received', {exact: true})).toBeVisible();
      consumed = true;
    },
  };
}

export const offStatus = () => ({state: 'asleep', generation: null, upload: false, manage: false, skills: false, notes: false} as any);
export const onStatus = {state: 'awake', generation: 3, upload: true, manage: true, skills: true, notes: true};
export const COMPUTER_CLOCK_REQUESTS = ['/workspace/files/status', '/workspace/files/start', '/desktop/authorize'];
export const PHONE = {width: 390, height: 800};

export async function noSidewaysScroll(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(PHONE.width);
}

export async function tall(locator: ReturnType<Page['locator']>) {
  for (const item of await locator.all()) if (await item.isVisible()) expect((await item.boundingBox())!.height).toBeGreaterThanOrEqual(44);
}

export async function boxesOf(elements: import('@playwright/test').Locator, count: number) {
  await expect(elements).toHaveCount(count);
  const boxes = [];
  for (let index = 0; index < count; index++) {
    const box = await elements.nth(index).boundingBox();
    expect(box).not.toBeNull();
    boxes.push(box!);
  }
  return boxes;
}

export async function pickModelSelect(page: Page, label: string, option: string | RegExp) {
  await page.getByRole('button', {name: label}).click();
  await page.getByRole('listbox', {name: label}).getByRole('option', {name: option}).click();
}

export async function pausePillClock(page: Page) {
  await page.clock.install({time: new Date('2030-01-01T12:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T12:00:01Z'));
}

export const stateTurns = () => {
  const run = (n: number) => `10000000-0000-4000-8000-00000000000${n}`;
  const message = (n: number) => `00000000-0000-4000-8000-00000000000${n}`;
  return [
    {message: message(1), cursor: 1, run: run(1), text: 'Finished', chunks: ['Done.'], state: 'completed', outcome: 'completed', actions: []},
    {message: message(2), cursor: 2, run: run(2), text: 'Broken', chunks: [], state: 'retired', outcome: 'incomplete', actions: []},
    {message: message(3), cursor: 3, run: run(3), text: 'Working', chunks: [], state: 'admitted', outcome: 'incomplete',
      actions: [{type: 'tool_call', round: 1, name: 'browser_navigate', origin: 'host-observed', text: '{}'}]},
  ];
};

export async function countIdleWork(page: Page) {
  await page.addInitScript(() => {
    const w = window as any, seen = new WeakMap<object, [unknown, unknown]>();
    w.idleWork = {renders: {} as Record<string, number>, timers: 0};
    const setTimer = window.setTimeout, setRepeat = window.setInterval;
    const counted = (callback: unknown) => (...args: unknown[]) => { w.idleWork.timers++; if (typeof callback === 'function') callback(...args); };
    (window as any).setTimeout = (callback: unknown, ms?: number, ...args: unknown[]) => setTimer(counted(callback), ms, ...args);
    (window as any).setInterval = (callback: unknown, ms?: number, ...args: unknown[]) => setRepeat(counted(callback), ms, ...args);
    const label = (fiber: any): string => {
      for (let node = fiber.child; node; node = node.child) if (node.tag === 5) return node.memoizedProps.id || node.memoizedProps.className || node.type;
      return 'none';
    };
    const walk = (fiber: any) => {
      for (let node = fiber; node; node = node.sibling) {
        if ([0, 1, 11, 14, 15].includes(node.tag)) {
          const key = seen.has(node) || !node.alternate ? node : node.alternate;
          const last = seen.get(key);
          if (!last || last[0] !== node.memoizedProps || last[1] !== node.memoizedState) {
            const name = label(node);
            w.idleWork.renders[name] = (w.idleWork.renders[name] || 0) + 1;
          }
          seen.set(key, [node.memoizedProps, node.memoizedState]);
        }
        if (node.child) walk(node.child);
      }
    };
    w.__REACT_DEVTOOLS_GLOBAL_HOOK__ = {supportsFiber: true, renderers: new Map(), inject: () => 1, checkDCE() {},
      onCommitFiberRoot(_id: number, root: any) { walk(root.current.child); }, onCommitFiberUnmount() {}, onPostCommitFiberRoot() {}};
  });
  return {
    reset: () => page.evaluate(() => { (window as any).idleWork = {renders: {}, timers: 0}; }),
    read: () => page.evaluate(() => {
      const work = (window as any).idleWork as {renders: Record<string, number>; timers: number};
      return {...work, total: Object.values(work.renders).reduce((sum, value) => sum + value, 0)};
    }),
  };
}
