/* docs/editions.md: the synthetic chat shell of chat.spec.ts. The specs of an extension
 * package use it too, and import test and expect from this file. */
import {type Page as BrowserPage} from '@playwright/test';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {type Turn} from '../../src/history';
import {offered, offerSlots} from './app-shell';
export {test, expect, type Page} from '@playwright/test';
/** docs/editions.md (amendment of 2026-11-26): the offered slot entries of an extension's specs (app-shell.ts). */
export {offered};

export const root = resolve(import.meta.dirname, '../../..');
const include = readFileSync(resolve(root, 'tenancy/templates/tenancy/chat_assets.html'), 'utf8');
export const bundle = include.match(/chat-assets\/([^']+)/)![1];
const scriptCache = new Map<string, string>();
const scriptBufferCache = new Map<string, Buffer>();
export const script = (name: string) => {
  let cached = scriptCache.get(name);
  if (cached === undefined) {
    cached = readFileSync(resolve(root, 'tenancy/static/tenancy', name), 'utf8');
    scriptCache.set(name, cached);
  }
  return cached;
};
const scriptBuffer = (name: string) => {
  let cached = scriptBufferCache.get(name);
  if (cached === undefined) {
    cached = readFileSync(resolve(root, 'tenancy/static/tenancy', name));
    scriptBufferCache.set(name, cached);
  }
  return cached;
};
export const turn = (cursor: number): Turn => ({message: `00000000-0000-4000-8000-${String(cursor).padStart(12, '0')}`,
  cursor, run: `10000000-0000-4000-8000-${String(cursor).padStart(12, '0')}`, text: `Question ${cursor}`,
  chunks: [`Answer ${cursor}\n\n${'Variable-height content. '.repeat(cursor % 7)}`], state: 'completed', outcome: 'completed', actions: []});
// Synthetic browser harness. No provider grants, credentials, model or VM.
export async function shell(page: BrowserPage) {
  await page.route('https://chat.test/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname === '/__harness/home.css') return route.fulfill({contentType: 'text/css; charset=utf-8', body: scriptBuffer('home.css')});
    if (pathname === '/static/tenancy/chat-assets/' + bundle) return route.fulfill({contentType: 'application/javascript; charset=utf-8', body: scriptBuffer('chat-assets/' + bundle)});
    return route.fulfill({contentType: 'text/html; charset=utf-8', body: `
    <!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">
    <link rel="stylesheet" href="/__harness/home.css">
    <script src="/static/tenancy/chat-assets/${bundle}" defer></script></head><body>
    <div id="csrf-source" hidden><input value="csrf"></div><div id="app" class="app"><aside class="rail"></aside>
    <main class="chat"><header class="chat-head"><span id="chat-bot-line"></span><span id="chat-status"></span><a id="conversation-link"></a></header>
    <section id="bots" class="thread" data-chat-enabled="true"><div id="chat-history"></div>
    <section id="write-approvals" data-list-url="/approvals" data-decide-url="/decide" data-forget-url="/forget"><p id="write-approvals-status"></p></section>
    <section id="chat-starters" class="chat-starters"><h3>Try a starting question</h3><div><button class="chip">A web page to summarize</button><button class="chip">A file to review</button><button class="chip">Plan my week</button></div></section>
    <p id="chat-error" hidden></p></section>
    <form id="chat-form" class="composer"><button type="button" id="new-conversation">+</button><textarea id="chat-text"></textarea><button id="send-chat">Send</button></form>
    <select id="chat-bot" hidden><option value="">Assistant</option></select><div id="chat-bots" class="drawer" hidden><div id="bot-editor"></div></div><div id="chat-job-root"></div><div id="chat-schedules"><ul id="chat-schedule-list"></ul></div></main>
    <aside class="panel"><section id="chat-bot-edit" aria-label="Edit agent"></section><iframe id="desktop-frame" src="about:blank"></iframe></aside></div>
    <section id="approval-management" class="drawer" hidden><h2>Connections</h2><div id="saved-write-approvals-container"></div></section><div id="toast-root"></div></body></html>`});
  });
  if (page.url().startsWith('https://chat.test/')) await page.goto('about:blank');
  await page.goto('https://chat.test/');
  // docs/editions.md (amendment of 2026-11-26): the fixture server offers the slot entries of an extension's specs (none in the open specs).
  await offerSlots(page);
  await page.evaluate(() => {
    const root = document.getElementById('toast-root');
    if (root) (window as any).PlatformChatView.mountToastStack?.(root);
  });
}

// The removed template page's wiring, kept as a test harness (ADR 0084 step 4b).
const harnessCache = new Map<string, string>();
export const harness = (name: string) => {
  let cached = harnessCache.get(name);
  if (cached === undefined) {
    cached = readFileSync(resolve(import.meta.dirname, name), 'utf8');
    harnessCache.set(name, cached);
  }
  return cached;
};

/** The fields that an extension's server adds to the connector form, to the docs row and to the catalog data. */
export type CatalogFields = {form?: Record<string, unknown>; row?: Record<string, unknown>; data?: Record<string, unknown>};

// Each connector is a row; the shell opens the row that a test works on.
export async function catalogShell(page: BrowserPage, result: object | null = null, answers: ((data: any) => object)[] = [], fields: CatalogFields = {}, directPrivate=true, web: object | null = null, open: string | null = web ? 'Web search' : 'docs', credential='per-user') {
  await shell(page);
  // Connector actions post in place and read a JSON answer. A scripted answer
  // is served in order; without one the request stays pending, as a slow server's would.
  await page.route(/https:\/\/chat\.test\/connector\//, async route => {
    const answer = answers.shift();
    if (answer) await route.fulfill({json: answer(await page.evaluate(() => JSON.parse(document.getElementById('connector-catalog-data')!.textContent!)))});
  });
  await page.evaluate(({result,fields,directPrivate,web,credential}) => {
    const drawer = document.createElement('section'); drawer.className = 'drawer wide'; drawer.id = 'settings';
    drawer.innerHTML = '<h2>Connectors</h2><div id="connector-catalog-view"></div>'; document.body.append(drawer);
    const form = {label: 'docs', kind: 'mcp', route: 'direct_host', origin: 'https://docs.example.test', path: '/api/mcp', addresses: '192.0.2.1', ca: 'system', allow_private: false, enabled: true, audience: 'teams', teams: ['eng'], credential_mode: credential, operations: ['search'], ...fields.form};
    const tool = {description: 'Search <img src=x onerror=alert(1)>', fingerprint: 'abc', effect: 'read', schema: '{"type":"object"}', reason: ''};
    const docs = {label: 'docs', kind: 'mcp', kind_label: 'MCP server', source: 'registered', origin: form.origin, path: form.path, audience: 'Engineering', credential_mode: 'Each member’s own credential', operations: ['search'], discovered: true,
      tools: [{...tool, name: 'search', tool: 'connector.docs.search', enabled: true, offerable: true, suspended: false, read_only: true},
        {...tool, name: 'changed', tool: 'connector.docs.changed', enabled: false, offerable: true, suspended: true, effect: 'write'},
        // A tool the approval change made Write, waiting for review.
        {...tool, name: 'list_issues', tool: 'connector.docs.list_issues', enabled: true, offerable: true, suspended: false, effect: 'write', changed_to_write: '2026-10-13', name_hint: 'Looks read-only (name starts with get_/list_/search_/read_)'},
        {...tool, name: 'unsafe', tool: 'connector.docs.unsafe', enabled: false, offerable: false, suspended: false, reason: 'Schema unsupported'}],
      route: form.route, revision: 3, enabled: true, registered: 'Today by Admin', tested: '', test_text: 'Never tested.', test_outcome: '', form,
      actions: {enable: '/connector/docs/enable', discover: '/connector/docs/discover', operations: '/connector/docs/operations', remove: '/connector/docs/remove'},
      ...fields.row};
    const data = {company: 'Example', update: '/connector/save', test: '/connector/test', refresh: '/catalog-refresh', teams: [{id: 'eng', name: 'Engineering'}, {id: 'support', name: 'Support'}], trust_stores: [{value: 'system', label: 'System', description: 'System certificates'}],
      credential_modes: [{value: 'none', label: 'No credential', offered: true}, {value: 'per-user', label: 'Per user', offered: true}, {value: 'team', label: 'Team credential', offered: false}], private_offered: directPrivate, direct_private_offered: directPrivate,
      result, web_search: web, rows: [docs,
        {...docs, label: 'off', origin: 'https://off.example.test', source: 'disabled', enabled: false, actions: {enable: '/connector/off/enable', discover: '/connector/off/discover', operations: '/connector/off/operations'}, form: {...form, label: 'off', enabled: false}}],
      ...fields.data};
    const script = document.createElement('script'); script.id = 'connector-catalog-data'; script.type = 'application/json'; script.textContent = JSON.stringify(data); document.body.append(script);
    document.addEventListener('submit', event => {event.preventDefault(); const form = event.target as HTMLFormElement;
      (window as any).submitted = {action: form.getAttribute('action'), fields: [...new FormData(form, (event as SubmitEvent).submitter).entries()]};});
  }, {result,fields,directPrivate,web,credential});
  await page.addScriptTag({content: harness('connector-catalog.js')});
  // A row with a stored result opens itself; a second click would close it.
  if (open) await page.getByRole('region', {name: open, exact: true}).locator('details').first().evaluate((details: HTMLDetailsElement) => {details.open = true;});
}

/** The Groups tab on its own, with one group. `routes` adds the routes of a case after the routes of the page shell.
 * An extension's specs add the fields of their server to the groups data with `window.groupsFields`. */
export async function groupsShell(page: BrowserPage, routes: (page: BrowserPage) => Promise<void> = async () => {}) {
  await shell(page);
  await routes(page);
  await page.route('https://chat.test/company/groups**', route => route.fulfill({contentType:'application/json',body:JSON.stringify({
    subject:{id:'person-1',name:'Alice Admin'},
    dimensions:[{name:'network.hostname',value:['docs.example.com']}],
    explanation:{sources:['company','Engineering']},
    model:{available:true,key:'fast',source:'Engineering'},
    review:{modes:{shell:'off',connector:'required'},sources:{shell:['company'],connector:['Engineering']}},
  })}));
  await page.evaluate(() => {
    const drawer=document.createElement('section');drawer.id='settings';drawer.className='drawer wide';
    drawer.innerHTML='<div id="company-groups-view"></div><script id="groups-data" type="application/json"></script>';
    document.body.append(drawer);
    const data={action:'/company/groups',effective_action:'/company/groups',network_preview:'/network/preview',network_revision:7,
      people:[{id:'person-1',name:'Alice Admin',email:'alice@example.com'},{id:'person-2',name:'Bob Builder',email:'bob@example.com'}],
      model_choices:[{key:'fast',label:'Fast model'},{key:'careful',label:'Careful model'}],
      browser_company_enabled:(window as any).browserCompanyEnabled ?? true,
      ...(window as any).groupsFields,
      groups:[{id:'group-1',name:'Engineering',revision:3,subjects:['person-1'],hostnames:(window as any).groupHostnames ?? ['gitlab.example.com'],address_grants:(window as any).groupAddressGrants ?? 0,removal_blocked:(window as any).groupRemovalBlocked ?? '',model_revision:null,inherit_models:true,allowed_models:[],default_model:'',browser_revision:null,browser_enabled:true,review_revision:null,review:{},file_revision:8,file_read:true,file_create:true,file_update:false,file_delete:false}],
      review_classes:['shell','connector'],company_review_revision:12,company_review:{shell:'off',connector:'required'},
      review_model:(window as any).reviewModel ?? {revision:20,selected:{id:'endpoint-1',label:'Haiku',model:'claude-haiku-4-5-20251001',name:'Claude Haiku 4.5 (claude-haiku-4-5-20251001)'},
        choices:[{id:'endpoint-1',label:'Haiku',model:'claude-haiku-4-5-20251001',name:'Claude Haiku 4.5 (claude-haiku-4-5-20251001)',eligible:true,reason:''}],
        supported:['Claude Haiku 4.5 (claude-haiku-4-5-20251001)']}};
    document.querySelector('#groups-data')!.textContent=JSON.stringify(data);
    document.addEventListener('submit',event=>{event.preventDefault();const form=event.target as HTMLFormElement;
      (window as any).submitted={action:form.getAttribute('action'),entries:[...new FormData(form).entries()]};});
  });
  await page.addScriptTag({content:harness('groups.js')});
}

/** A virtualized conversation of ``count`` turns in the synthetic chat shell (chat.spec.ts and the specs of an extension). */
export async function island(page: BrowserPage, count = 3000) {
  await shell(page);
  await page.evaluate(turns => {
    const w = window as any;
    w.frame = document.querySelector('#desktop-frame');
    w.turns = turns;
    w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {
      actions: {retry: () => {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}}, loadOlder: async () => { await w.loadOlder?.(); },
    });
    w.view.update('one', turns, false);
  }, Array.from({length: count}, (_, i) => turn(i + 1)));
}

/** Open the Connections row of ``name``. */
export const openRow = (page: BrowserPage, name: string) => page.getByRole('region', {name, exact: true}).locator('summary').first().click();

/** A provider row of the Connections fixture: its fields without the grants, and each grant as [id, name]. */
export type FixtureProvider = {provider: Record<string, unknown>; grants: [string, string][]};
const EXAMPLE_PROVIDER: FixtureProvider = {
  provider: {id:'example',name:'Example',kind:'mcp',enabled:true,origin:'https://example.test',operations:['search'],personal:true,connect:'/connectors/mcp/example/connect'},
  grants: [['work','work'],['personal','personal']]};

/** The Connections drawer with a first provider (default: a personal MCP server with two accounts) and two more MCP
 * servers. ``fields`` adds snapshot fields, and ``grantFields`` adds fields to the grant of each id. The specs of an
 * extension give their own first provider and fields. */
export async function connectionsShell(page: BrowserPage, first: FixtureProvider = EXAMPLE_PROVIDER,
                                       fields: Record<string, unknown> = {}, grantFields: Record<string, Record<string, unknown>> = {}) {
  await shell(page);
  await page.evaluate(({first, fields, grantFields}) => {
    const grant=(id:string,name:string)=>({id,label:name,name,account:name+'@example.test',status:'active',offered:true,rename:'/connectors/'+id+'/rename',revoke:'/connectors/'+id+'/revoke',...grantFields[id]});
    const snapshot={selected:true,slots:{used:7,bound:16},history:[],...fields,providers:[
      {...first.provider,grants:first.grants.map(([id,name])=>grant(id,name))},
      {id:'research',name:'Research',kind:'mcp',enabled:true,origin:'https://mcp.example.test',operations:['search'],personal:true,connect:'/connectors/mcp/research/connect',grants:[grant('lab','engineering')]},
      {id:'public',name:'Public',kind:'mcp',enabled:true,origin:'https://public.example.test',operations:['read'],personal:false,connect:null,grants:[]}]};
    document.body.insertAdjacentHTML('beforeend','<section class="drawer" id="connectors"><div id="connections-view"></div></section><script id="connections-data" type="application/json"></script>');
    document.getElementById('connections-data')!.textContent=JSON.stringify(snapshot);
    (window as any).submissions=[];
    document.addEventListener('submit',event=>{event.preventDefault();const form=event.target as HTMLFormElement;
      (window as any).submissions.push({action:new URL(form.getAttribute('action')!,location.href).pathname,fields:Array.from(new FormData(form,(event as SubmitEvent).submitter).entries())});},true);
  }, {first, fields, grantFields});
  await page.addScriptTag({content:harness('connections.js')});
}

/** The fields that an extension's server adds to the Company data, to the People actions and to the People rows
 * (``rows`` by row id, ``everyRow`` to each row). */
export type CompanyFields = {data?: Record<string, unknown>; actions?: Record<string, unknown>; rows?: Record<string, Record<string, unknown>>;
  everyRow?: Record<string, unknown>};

/** The Company drawer with its Overview and People (chat.spec.ts and the specs of an extension). */
export async function companyShell(page: BrowserPage, invitations = true, people = true,
                                   options:{count:number;multiple?:boolean;deleted?:boolean;signIn?:string;fields?:CompanyFields}={count:0}) {
  await shell(page);
  await page.evaluate(({invitations, people, options}) => {
    const drawer = document.createElement('section'); drawer.className = 'drawer wide'; drawer.id = 'settings';
    drawer.innerHTML = '<div id="company-overview-view"></div><div id="company-people-view"></div>';
    document.body.append(drawer);
    const row = {email: '', teams: ['Engineering'], role: 'Member', roles: ['member'], status: 'Active', status_value: 'active', editable: true, protected_reason: '', computer_size: ''};
    const data = {company: 'Fixture Company', viewer: 'Admin', email: 'admin@example.test', role: 'Security administrator', teams: ['Operations'],
      model: {name: 'Qwen', key_source: ''}, network: {saved_at: '2026-10-15T10:20:00Z'},
      connectors: [{name: 'gitlab-mcp', audience: 'everyone', state: ''}],
      computer_size: 'Small · 4 GB memory, 4 processors (company default)', people: people ? {
        rows: [{...row, id: 'self', name: 'Admin', role: 'Security administrator', roles: ['security_admin'], editable: false, protected_reason: 'Your membership is managed by another security administrator.'},
          {...row, id: 'alice', name: 'Alice', email: 'alice@example.test'},
          {...row, id: 'bob', name: 'Bob', email: 'b'.repeat(110) + '@example.test', status: 'Suspended', status_value: 'suspended'},
          {...row, id: 'html', name: '<img src=x onerror=alert(1)>', teams: ['Support']},
          ...(options.deleted ? [{...row, id: 'carol', name: 'Carol', email: 'carol@example.test', status: 'Deleted', status_value: 'deleted', editable: false, computer_freed: false}] : []),...Array.from({length:options.count},(_,i)=>({...row,id:`extra-${i}`,name:`User ${String(i).padStart(2,'0')}`}))],
        roles: [['member', 'Member'], ['network_admin', 'Network administrator'], ['security_admin', 'Security administrator']], invitations, invitation_sign_in: options.signIn,
        actions: {status: '/people/status', invite: '/people/invite', revoke_invitation: '/people/invitations/revoke', size: '/people/size', default_size: '/company/size', reset_computer: '/people/computer-reset'},
        pending: [{id: 'inv-1', email: 'waiting@example.test', roles: ['Member'], invited_by: 'Admin', created_at: '2026-10-12T10:00:00Z', expires_at: '2026-10-19T10:00:00Z'}],
        groups: '/company/groups',
        sizes: {default: 'small', applies: 'A change applies the next time the computer starts from cold.', choices: [
          {value: 'small', label: 'Small · 4 GB memory, 4 processors'}, {value: 'medium', label: 'Medium · 8 GB memory, 4 processors'},
          {value: 'large', label: 'Large · 16 GB memory, 8 processors'}]},
      } : null};
    if(options.multiple&&data.people){
      Object.assign(data.people.actions,{roles:'/people/roles',ownership:'/people/ownership'});
      data.people.roles.push(['activity_viewer','Activity viewer'],['company_owner','Company owner']);
      for(const row of data.people.rows)Object.assign(row,{role_revision:0,ownership_editable:true,last_owner:false});
      Object.assign(data.people.rows[0],{roles:['company_owner'],role:'Company owner',role_revision:1,last_owner:true});
      Object.assign(data.people.rows[1],{roles:['activity_viewer','network_admin'],role:'Activity viewer, Network administrator',role_revision:3});
    }
    const fields=options.fields??{};
    Object.assign(data,fields.data);
    if(data.people){
      Object.assign(data.people.actions,fields.actions);
      for(const row of data.people.rows)Object.assign(row,fields.everyRow,fields.rows?.[row.id]);
    }
    const script = document.createElement('script'); script.id = 'company-data'; script.type = 'application/json'; script.textContent = JSON.stringify(data); document.body.append(script);
    document.addEventListener('submit', event => {event.preventDefault(); const form = event.target as HTMLFormElement;
      (window as any).submitted = {action: form.getAttribute('action'), body: Object.fromEntries(new FormData(form, (event as SubmitEvent).submitter))};});
  }, {invitations, people, options});
  await page.addScriptTag({content: harness('company.js')});
}

/** The Models tab of Settings (chat.spec.ts and the specs of an extension). */
export async function modelsFlowShell(page: BrowserPage, hasKey = true, task = 'choose', extra: unknown[] = [], draft: unknown = null, namedKeys: unknown[]|null = null,
  {choice = {}}: {choice?: Record<string, unknown>} = {}) {
  await shell(page);
  await page.evaluate(({hasKey,task,extra,draft,namedKeys,choice})=>{
    const drawer=document.createElement('section');drawer.id='settings';drawer.className='drawer wide';
    drawer.innerHTML='<h2>Models</h2><div id="model-setup-view"></div>';
    document.body.append(drawer);
    const choices=[{id:'default',label:'Deployment default',source:'Deployment models',transport:'default',local_model:'',endpoint:'',warning:'',disabled:false,...choice}];
    const endpoints=[{id:'endpoint-1',label:'Team vLLM',kind:'openai',kind_label:'OpenAI API or compatible server (vLLM)',base_url:'http://10.0.0.5:8888',model:'qwen3.8-flash-next',context_tokens:131072,max_output_tokens:2048,use_key:true,enabled:true,revision:2,sampling_offered:true,selectable:true,reason:'',selected:false,digest:'',test_text:'Reachable, model present.',tested:'today by Admin',key:{id:'openai-key',version:1,state:'Active',named_key:'key-spark',name:'GPU vLLM'},registered:'today by Admin',actions:{select:'/models/select',test:'/models/test',enable:'/models/endpoint-1/enable',remove:'/models/endpoint-1/remove'}},...extra];
    // ADR 0199: named company keys; two OpenAI-compatible keys share one type.
    const named=(id:string,name:string,provider:string,isDefault:boolean,models:string[]=[],stale:string[]=[])=>({id,name,provider,
      provider_label:{anthropic:'Anthropic',openai:'OpenAI-compatible','openai-api':'OpenAI API','aws-bedrock':'AWS Bedrock'}[provider],default:isDefault,state:'active',
      version:2,key_id:name,workspace:name,registered:'today by Admin',models,stale_models:stale});
    const model_keys=namedKeys ?? (hasKey ? [named('key-anthropic','Anthropic production','anthropic',true),named('key-spark','GPU vLLM','openai',true,['Team vLLM']),
      named('key-lab','lab vLLM','openai',false),named('key-gpt','GPT project','openai-api',true),
      named('key-bedrock','Bedrock production','aws-bedrock',true)] : []);
    for(const [id,data] of [['models-data',{selected:'',action:'/models/select',choices}],['model-setup-data',{action:'/models/add',discover_action:'/models/discover',task,draft,keys:{anthropic:hasKey,openai:hasKey,'openai-api':hasKey,'aws-bedrock':hasKey},can_register_keys:true,bounds:{context:[4096,262144],output:[128,4096],known_output:{'claude-haiku-4-5':64000,qwen3:65536},rounds:[2,100],run_seconds:[300,900]},endpoints,credentials:{anthropic:hasKey?{id:'anthropic-key',workspace:'Fixture',version:1,state:'Active',registered:'today by Admin'}:null,openai:hasKey?{id:'openai-key',workspace:'gpu-lab',version:1,state:'Active',registered:'today by Admin'}:null,'openai-api':hasKey?{id:'gpt-key',workspace:'Default project',version:1,state:'Active',registered:'today by Admin'}:null,'aws-bedrock':hasKey?{id:'AKIA…MPLE',workspace:'Bedrock',version:1,state:'Active',registered:'today by Admin'}:null},model_keys,credential_actions:{register:'/keys/register',disable:'/keys/disable',rebind:'/keys/rebind',rename:'/keys/rename',default:'/keys/default',delete:'/keys/delete'},tests_offered:true,deployment:{selected:'openai',details:{openai:{base_url:'http://10.0.0.5:8888',model:'qwen3.8-flash-next'}},pins:[]},
      kinds:[{value:'openai',label:'OpenAI API or compatible server (vLLM)',description:''},{value:'ollama',label:'Ollama',description:''},{value:'llama-server',label:'llama.cpp',description:''},{value:'anthropic',label:'Anthropic',description:''},{value:'bedrock',label:'AWS Bedrock',description:''}]}]]){
      const element=document.createElement('script');element.id=id as string;element.type='application/json';element.textContent=JSON.stringify(data);document.body.append(element);
    }
    // A submit the page itself stopped (the replace confirmation) does not reach the server.
    document.addEventListener('submit',event=>{if(event.defaultPrevented)return;event.preventDefault();const form=event.target as HTMLFormElement;(window as any).submitted={action:form.getAttribute('action'),body:Object.fromEntries(new FormData(form))};});
    // A model or key form posts in place, then reads the bootstrap; record the post the same way.
    const real=window.fetch.bind(window);
    window.fetch=(async(input:RequestInfo|URL,init?:RequestInit)=>{
      const url=String(input instanceof Request?input.url:input);
      if(init?.method==='POST'&&init.body instanceof FormData){
        (window as any).submitted={action:new URL(url,location.href).pathname,body:Object.fromEntries(init.body)};
        // A test that sets postReply answers the post itself, as the key form's JSON answer does.
        const reply=(window as any).postReply;
        return reply?new Response(JSON.stringify(reply),{headers:{'Content-Type':'application/json'}}):new Response(null,{status:200});
      }
      if(url.endsWith('/api/bootstrap'))return new Response(JSON.stringify((window as any).bootstrapReply||{snapshots:{},notices:{}}),{headers:{'Content-Type':'application/json'}});
      return real(input,init);
    }) as typeof fetch;
  },{hasKey,task,extra,draft,namedKeys,choice});
  await page.addScriptTag({content:harness('models.js')});
  await page.evaluate(script=>{(window as any).modelsHarness=script;},harness('models.js'));
}
