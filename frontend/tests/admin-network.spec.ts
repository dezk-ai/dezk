import {test, expect, type Page as BrowserPage} from '@playwright/test';

import {shell, harness} from './harness/chat-shell';

const CONFIRM='c'.repeat(32);
const NO_COUNTS={'mode-widened':0,'new-hostname':0,'new-address':0,'private-reach':0,'platform-adjacent':0,'credentialed-reach':0,restriction:0};
async function previewRoute(page: BrowserPage, finding={class:'new-hostname',subject:'person-1',kind:'hostname',value:'new.example.com',detail:'https 443 not-granted->allowed'}) {
  await page.route('https://chat.test/network/preview', route => route.fulfill({contentType:'application/json',body:JSON.stringify({
    delta:{schema:1,findings:[finding],counts:{...NO_COUNTS,[finding.class]:1},refused:false,truncated:false},
    confirm:CONFIRM})}));
}
async function reviewAndConfirm(page: BrowserPage, scope: BrowserPage | ReturnType<BrowserPage['locator']> = page) {
  await scope.getByRole('button',{name:'Review and save'}).click();
  await expect(scope.getByText('Newly reachable hostnames · 1')).toBeVisible();
  await scope.getByRole('button',{name:'Confirm save'}).click();
}

async function networkShell(page: BrowserPage, servedMode = '', extra: Record<string, unknown> = {}, report: unknown = null) {
  await shell(page);
  await previewRoute(page);
  // Registered after the shell's catch-all so it answers first; the panel fetches on mount.
  if (report) await page.route('https://chat.test/network/observe/report',route=>route.fulfill({contentType:'application/json',body:JSON.stringify(report)}));
  await page.evaluate(([servedMode, extra]) => {
    const drawer = document.createElement('section'); drawer.className='drawer wide'; drawer.id='settings';
    drawer.innerHTML='<h2>Network</h2><div id="network-view"></div>';document.body.append(drawer);
    const data={action:'/network/save',preview:'/network/preview',observe_action:'/network/observe',observation:null,...(extra as object),
      revision:4,saved_at:'2026-09-21T12:00:00Z',mode:'defaults-plus-team',served_mode:servedMode,
      company_defaults:['*.example.com'],company_restrictions:['blocked.example.com'],company_locks:['locked.example.com'],
      team_grants:{eng:['group.example.com']},teams:[{id:'eng',name:'Engineering'}],
      company_address_grants:[{cidr:'203.0.113.0/24',protocol:'tcp',port_start:443,port_end:443}],
      company_address_restrictions:[],company_address_locks:[],
      team_address_grants:{eng:[{cidr:'192.0.2.8/32',protocol:'tcp',port_start:22,port_end:22}]},
      groups:[{name:'Engineering',members:['Alice'],connectors:['docs']}],...(extra as Record<string, unknown>)};
    const script=document.createElement('script');script.id='network-data';script.type='application/json';script.textContent=JSON.stringify(data);document.body.append(script);
    // A submit the page cancelled never leaves it; only a real one is recorded.
    document.addEventListener('submit',event=>{if(event.defaultPrevented)return;event.preventDefault();const form=event.target as HTMLFormElement;(window as any).submitted={action:form.getAttribute('action'),body:Object.fromEntries(new FormData(form))};});
  },[servedMode, extra] as const);
  await page.addScriptTag({content:harness('network.js')});
}
const OBSERVATION={state:'observing',started_at:'2026-10-01T09:00:00Z',expires_at:'2026-10-15T09:00:00Z',base_revision:4,observed_revision:5,
  delta_counts:{...NO_COUNTS,restriction:2},candidate_digest:'d'.repeat(64),observe_url:'/network/observe',enforce_url:'/network/observe/enforce',
  withdraw_url:'/network/observe/withdraw',report_url:'/network/observe/report'};

test('Network offers observe mode only for a change that removes access and posts the reviewed form to the observe action',async({page})=>{
  await networkShell(page);
  await page.getByLabel('Default policy').selectOption('team-only');
  await page.getByRole('button',{name:'Review and save'}).click();
  await expect(page.getByText('Newly reachable hostnames · 1')).toBeVisible();
  await expect(page.getByRole('button',{name:'Observe this restriction'})).toBeDisabled();
  await expect(page.getByText('Only a change that removes access can be observed.')).toBeVisible();
  await previewRoute(page,{class:'restriction',subject:'person-1',kind:'hostname',value:'blocked.example.com',detail:'https 443 allowed->restricted'});
  await page.getByRole('button',{name:'Review again'}).click();
  await expect(page.getByText('Access removed · 1')).toBeVisible();
  await expect(page.getByRole('button',{name:'Observe this restriction'})).toBeEnabled();
  await page.getByRole('button',{name:'Observe this restriction'}).click();
  const submitted=await page.evaluate(()=>(window as any).submitted);
  expect(submitted.action).toBe('/network/observe');
  expect(submitted.body.mode).toBe('team-only');
  expect(submitted.body.company_defaults).toBe('*.example.com');
  await expect(page.locator('#network-form')).toHaveAttribute('action','/network/save');
});

test('Network shows the observation with its report, overflow, and its two ends',async({page})=>{
  await networkShell(page,'',{observation:OBSERVATION},{
    candidate_digest:'d'.repeat(64),observed_revision:5,since:'2026-10-01T09:00:00Z',configured:true,unavailable:false,overflow:3,rows_total:2,
    rows:[{subject:'11111111-2222-3333-4444-555555555555',kind:'hostname',destination:'blocked.example.com',reason:'restricted',count:7,first_seen:1790000000,last_seen:1790003600},
      {subject:'11111111-2222-3333-4444-555555555555',kind:'address',destination:'203.0.113.9:443',reason:'not-granted',count:1,first_seen:1790000000,last_seen:1790000000}]});
  const panel=page.locator('#network-observation');
  await expect(panel.getByText('Trying out a restriction')).toBeVisible();
  await expect(panel.getByText('Access removed · 2')).toBeVisible();
  await expect(panel.locator('#network-observation-rows tr')).toHaveCount(2);
  await expect(panel.locator('#network-observation-rows tr').first()).toContainText('blocked.example.com');
  await expect(panel.locator('#network-observation-rows tr').first()).toContainText('7');
  await expect(panel.locator('#network-observation-overflow')).toContainText('3 more connections');
  // An active observation stops a second one from the editor.
  await page.getByLabel('Default policy').selectOption('team-only');
  await previewRoute(page,{class:'restriction',subject:'person-1',kind:'hostname',value:'blocked.example.com',detail:'https 443 allowed->restricted'});
  await page.getByRole('button',{name:'Review and save'}).click();
  await expect(page.getByRole('button',{name:'Observe this restriction'})).toBeDisabled();
  await expect(page.getByText('A restriction is already on trial; apply or cancel it first.')).toBeVisible();
  await page.route('https://chat.test/network/observe/report',route=>route.fulfill({contentType:'application/json',body:JSON.stringify({
    configured:true,unavailable:true,overflow:0,rows_total:0,rows:[]})}));
  await panel.getByRole('button',{name:'Refresh'}).click();
  await expect(panel.locator('#network-observation-unavailable')).toBeVisible();
  await page.route('https://chat.test/network/observe/report',route=>route.fulfill({contentType:'application/json',body:JSON.stringify({
    configured:false,unavailable:true,overflow:0,rows_total:0,rows:[]})}));
  await panel.getByRole('button',{name:'Refresh'}).click();
  await expect(panel.locator('#network-observation-unconfigured')).toBeVisible();
  await panel.getByRole('button',{name:'Apply the restriction'}).click();
  expect(await page.evaluate(()=>(window as any).submitted)).toEqual({action:'/network/observe/enforce',body:{csrfmiddlewaretoken:'csrf'}});
  await panel.getByRole('button',{name:'Cancel the trial'}).click();
  expect(await page.evaluate(()=>(window as any).submitted)).toEqual({action:'/network/observe/withdraw',body:{csrfmiddlewaretoken:'csrf'}});
});

test('Network preserves every policy category while changing the mode',async({page})=>{
  await networkShell(page);
  await expect(page.getByRole('button',{name:'Review and save'})).toBeDisabled();
  await expect(page.getByText('Saved revision 4',{exact:false})).toBeVisible();
  await expect(page.locator('#network-rules > li')).toHaveCount(4);
  for(const mode of ['none','allow-all','team-only']){
    await page.getByLabel('Default policy').selectOption(mode);
    await reviewAndConfirm(page);
    expect(await page.evaluate(()=>(window as any).submitted)).toEqual({action:'/network/save',body:{csrfmiddlewaretoken:'csrf',base_revision:'4',confirm:CONFIRM,mode,
      company_defaults:'*.example.com',company_restrictions:'blocked.example.com',company_locks:'locked.example.com',team_grants:JSON.stringify({eng:['group.example.com']}),
      company_address_grants:JSON.stringify([{cidr:'203.0.113.0/24',protocol:'tcp',port_start:443,port_end:443}]),
      company_address_restrictions:'[]',company_address_locks:'[]',
      team_address_grants:JSON.stringify({eng:[{cidr:'192.0.2.8/32',protocol:'tcp',port_start:22,port_end:22}]})}});
  }
  await page.getByRole('button',{name:'Discard changes'}).click();
  await expect(page.getByLabel('Default policy')).toHaveValue('defaults-plus-team');
  await expect(page.getByRole('button',{name:'Review and save'})).toBeDisabled();
});

// A rule kept for a removed group applies to no one and the server refuses it, so the
// editor names it and asks for a current group, Company or removal before review.
test('Network names rules of a removed group and asks to reassign them before saving',async({page})=>{
  const retired='e2616c9d-0b30-4382-95d4-5c7e6e0a0663';
  await networkShell(page,'',{retired_teams:[retired],team_address_grants:{[retired]:[{cidr:'203.0.113.31/32',protocol:'tcp',port_start:1194,port_end:1194}]}});
  await expect(page.locator('#network-retired-rules')).toHaveText('1 IP rule still belongs to a removed group and applies to no one. Choose a current group or Company for each, or remove it.');
  await page.getByRole('tab',{name:'IP addresses · 2',exact:true}).click();
  const card=page.locator('#network-address-rules > li').nth(1);
  await expect(card.getByLabel('Applies to')).toHaveValue(retired);
  await expect(card.getByLabel('Applies to').locator('option:checked')).toHaveText('Removed group e2616c9d — applies to no one');
  await expect(card.getByRole('note')).toContainText('applies to no one');
  await page.getByRole('tab',{name:'Hostnames · 4',exact:true}).click();
  await page.getByLabel('Default policy').selectOption('team-only');
  await page.getByRole('button',{name:'Review and save'}).click();
  await expect(page.getByText('Some rules still belong to a removed group.',{exact:false})).toBeVisible();
  await expect(page.getByRole('tab',{name:'IP addresses · 2',exact:true})).toHaveAttribute('aria-selected','true');
  expect(await page.evaluate(()=>(window as any).submitted ?? null)).toBeNull();
  await page.locator('#network-address-rules > li').nth(1).getByLabel('Applies to').selectOption('eng');
  await expect(page.locator('#network-retired-rules')).toHaveCount(0);
  await reviewAndConfirm(page);
  const body=await page.evaluate(()=>(window as any).submitted.body);
  expect(JSON.parse(body.team_address_grants)).toEqual({eng:[{cidr:'203.0.113.31/32',protocol:'tcp',port_start:1194,port_end:1194}]});
});

test('Network group grants cannot become locked denies and add/remove/discard keeps exact fields',async({page})=>{
  await networkShell(page);
  const locked=page.locator('#network-rules > li').nth(2);
  await locked.getByLabel('Applies to').selectOption('eng');
  await expect(locked.getByLabel('Action',{exact:true})).toHaveValue('allow');
  await expect(locked.getByLabel('Action',{exact:true})).toBeDisabled();
  await expect(locked.getByLabel('Locked company deny')).not.toBeChecked();
  await expect(locked.getByLabel('Locked company deny')).toBeDisabled();
  await page.getByRole('button',{name:'Add rule',exact:true}).click();
  await page.getByLabel('Hostname for rule 5').fill('new.example.com');
  const added=page.locator('#network-rules > li').nth(4);
  await added.getByLabel('Action',{exact:true}).selectOption('deny');
  await added.getByLabel('Locked company deny').check();
  await page.getByRole('button',{name:'Remove rule 2',exact:true}).click();
  await reviewAndConfirm(page);
  const body=await page.evaluate(()=>(window as any).submitted.body);
  expect(body.confirm).toBe(CONFIRM);
  expect(body.company_restrictions).toBe('');expect(body.company_locks).toBe('new.example.com');
  expect(JSON.parse(body.team_grants)).toEqual({eng:['locked.example.com','group.example.com']});
  await page.getByRole('button',{name:'Discard changes'}).click();
  await expect(page.getByLabel('Hostname for rule 2')).toHaveValue('blocked.example.com');
  await expect(page.locator('#network-rules > li').nth(2).getByLabel('Locked company deny')).toBeChecked();
});

test('Network edits IPv4 TCP company and group address ranges without offering future transports',async({page})=>{
  await networkShell(page);
  await page.getByRole('tab',{name:/IP addresses/}).click();
  await expect(page.locator('#network-address-rules > li')).toHaveCount(2);
  await expect(page.getByText('IPv6 and UDP are not available yet.')).toBeHidden();
  await page.getByRole('button',{name:'Add IP rule'}).click();
  const added=page.locator('#network-address-rules > li').nth(2);
  await added.getByLabel('IPv4 range for IP rule 3').fill('198.51.100.0/24');
  await added.getByLabel('Start port').fill('8000');
  await added.getByLabel('End port').fill('8010');
  await added.getByLabel('Action',{exact:true}).selectOption('deny');
  await added.getByLabel('Locked company deny').check();
  const group=page.locator('#network-address-rules > li').nth(1);
  await expect(group.getByLabel('Action',{exact:true})).toBeDisabled();
  await expect(group.getByText('TCP only')).toBeVisible();
  await reviewAndConfirm(page);
  const body=await page.evaluate(()=>(window as any).submitted.body);
  expect(JSON.parse(body.company_address_grants)).toEqual([
    {cidr:'203.0.113.0/24',protocol:'tcp',port_start:443,port_end:443}]);
  expect(JSON.parse(body.company_address_locks)).toEqual([
    {cidr:'198.51.100.0/24',protocol:'tcp',port_start:8000,port_end:8010}]);
  expect(JSON.parse(body.team_address_grants)).toEqual({eng:[
    {cidr:'192.0.2.8/32',protocol:'tcp',port_start:22,port_end:22}]});
  await page.getByRole('button',{name:'Discard changes'}).click();
  await expect(page.locator('#network-address-rules > li')).toHaveCount(2);
});

test('Network keeps hostname and IP rules on separate tabs and explains how they combine',async({page})=>{
  await networkShell(page);
  await expect(page.getByRole('tab',{name:'Hostnames · 4'})).toHaveAttribute('aria-selected','true');
  await expect(page.locator('#network-address-rules')).toHaveCount(0);
  await page.getByRole('button',{name:'Add rule',exact:true}).click();
  await page.getByLabel('Hostname for rule 5').fill('kept.example.com');
  await page.getByRole('tab',{name:'IP addresses · 2'}).click();
  await expect(page.locator('#network-rules')).toHaveCount(0);
  await expect(page.getByText('The default hostname policy does not apply here',{exact:false})).toBeVisible();
  await page.getByRole('button',{name:'Add IP rule'}).click();
  // How the sets combine is help under both tabs, closed until asked for.
  const help=page.locator('.network-help');
  await expect(help.getByText('Allowing a hostname does not open its server’s IP address',{exact:false})).toBeHidden();
  await help.getByText('How hostname and IP rules combine').click();
  await expect(help.getByText('Allowing a hostname does not open its server’s IP address',{exact:false})).toBeVisible();
  await expect(page.getByRole('tablist',{name:'Network rules',exact:true}).getByRole('tab')).toHaveCount(2);
  // An unfinished IP rule is shown, not saved, when saving from another tab.
  await page.getByRole('tab',{name:'Hostnames · 5'}).click();
  await page.getByRole('button',{name:'Review and save'}).click();
  expect(await page.evaluate(()=>(window as any).submitted)).toBeUndefined();
  await expect(page.getByRole('tab',{name:'IP addresses · 3'})).toHaveAttribute('aria-selected','true');
  await page.getByLabel('IPv4 range for IP rule 3').fill('198.51.100.7/32');
  // The review informs; the form is posted only after "Confirm save".
  await page.getByRole('button',{name:'Review and save'}).click();
  await expect(page.getByText('Newly reachable hostnames · 1')).toBeVisible();
  expect(await page.evaluate(()=>(window as any).submitted)).toBeUndefined();
  await page.getByRole('button',{name:'Confirm save'}).click();
  const body=await page.evaluate(()=>(window as any).submitted.body);
  expect(body.company_defaults).toBe('*.example.com\nkept.example.com');
  expect(JSON.parse(body.company_address_grants)).toHaveLength(2);
  expect(body.mode).toBe('defaults-plus-team');
});

test('Network refuses unsupported deployment modes and clears on sign-out',async({page})=>{
  await networkShell(page,'allow-all');
  await expect(page.getByRole('alert')).toContainText('Choose the policy available for your company');
  await expect(page.getByRole('button',{name:'Review and save'})).toBeDisabled();
  await expect(page.locator('#network-mode option[value="team-only"]')).toBeDisabled();
  await page.getByLabel('Default policy').selectOption('allow-all');
  await reviewAndConfirm(page);
  expect(await page.evaluate(()=>(window as any).submitted.body.mode)).toBe('allow-all');
  await page.evaluate(()=>window.dispatchEvent(new Event('platform-signed-out')));
  await expect(page.locator('#network-view')).toBeEmpty();
});

test('Network rule cards and group summaries fit a phone and require a hostname',async({page})=>{
  await page.setViewportSize({width:375,height:812});await networkShell(page);
  await page.getByRole('button',{name:'Add rule',exact:true}).click();
  const host=page.getByLabel('Hostname for rule 5');await expect(host).toBeFocused();
  await page.getByRole('button',{name:'Review and save'}).click();
  expect(await page.evaluate(()=>(window as any).submitted)).toBeUndefined();
  await host.fill('example.com/path with spaces');
  expect(await host.evaluate(el=>(el as HTMLInputElement).checkValidity())).toBe(false);
  await host.fill('news.example.com');
  await page.getByText('Groups and access',{exact:true}).click();
  await expect(page.locator('#policy-team-rows')).toContainText('Alice');
  expect(await page.locator('#settings').evaluate(el=>el.scrollWidth<=el.clientWidth)).toBe(true);
  await page.locator('#network-rules > li').first().scrollIntoViewIfNeeded();
});

// ADR 0120 egress access requests on the Network tab: the approver sees the
// bot's reason as text, the exact grant, the delta, and posts the decision
// with the revision the page showed; a request outside the company ceiling
// cannot be approved, and a multi-group request needs a chosen group.
const EGRESS_DELTA={schema:1,findings:[{class:'new-hostname',subject:'person-1',kind:'hostname',value:'example.org',detail:'https 443 not-granted->allowed'}],
  counts:{'mode-widened':0,'new-hostname':1,'new-address':0,'private-reach':0,'platform-adjacent':0,'credentialed-reach':0,restriction:0},refused:false,truncated:false};
function egressRequest(overrides: Record<string, unknown> = {}) {
  return {id:'req-1',subject:{id:'person-1',name:'Alice'},team:'eng',candidate_teams:[{id:'eng',name:'Engineering'}],kind:'hostname',
    destination:'example.org',rule:{hostname:'example.org'},reason:'<b>docs</b> for the build',created_at:'2026-10-01T10:00:00Z',
    expires_at:'2026-10-08T10:00:00Z',policy_revision:4,stale:false,ceiling_refusal:null,grant_preview:{team_grants:{eng:['example.org']}},
    delta_team:'eng',delta:EGRESS_DELTA,...overrides};
}
// A decision posts in place and answers with the fresh snapshot; the test
// records each posted body and answers with `answer(body)`.
async function egressDecisions(page: BrowserPage, answer: (body: Record<string, string>) => unknown) {
  const posted: Record<string, string>[] = [];
  await page.route('https://chat.test/network/egress/decide', route => {
    const body = Object.fromEntries(new URLSearchParams(route.request().postData() ?? '')) as Record<string, string>;
    posted.push(body);
    route.fulfill({contentType: 'application/json', body: JSON.stringify(answer(body))});
  });
  return posted;
}
test('Network lists egress access requests and approves one with the shown revision',async({page})=>{
  const requests=[egressRequest(),
    egressRequest({id:'req-2',destination:'locked.example.com',ceiling_refusal:'company-locked',delta:null,grant_preview:{team_grants:{eng:['locked.example.com']}}}),
    egressRequest({id:'req-3',destination:'multi.example.org',team:null,candidate_teams:[{id:'eng',name:'Engineering'},{id:'ops',name:'Operations'}],delta:null,stale:true,policy_revision:3})];
  await networkShell(page,'',{egress_action:'/network/egress/decide',egress_requests:requests});
  const posted=await egressDecisions(page,body=>({ok:true,text:`Egress request ${body.decision==='approve'?'approved':'rejected'}.`,network:null}));
  await page.getByRole('tab',{name:'Access requests · 3',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Access requests · 3'})).toBeVisible();
  const first=page.locator('#egress-req-1');
  await expect(first.getByText('<b>docs</b> for the build')).toBeVisible();
  expect(await first.locator('b').count()).toBe(0);
  await expect(first.getByText('team_grants[Engineering] += example.org')).toBeVisible();
  await expect(first.getByText('Newly reachable hostnames · 1')).toBeVisible();
  await expect(first.getByRole('button',{name:'Confirm save'})).toHaveCount(0);
  await first.getByLabel('Note to the requester (optional)').fill('ok');
  await first.getByRole('button',{name:'Approve'}).click();
  await expect.poll(()=>posted.length).toBe(1);
  expect(posted[0]).toEqual({csrfmiddlewaretoken:'csrf',request_id:'req-1',network_revision:'4',team:'eng',note:'ok',decision:'approve'});
  const locked=page.locator('#egress-req-2');
  await expect(locked.getByRole('alert')).toContainText('a locked company deny covers it');await expect(locked.getByRole('alert')).not.toContainText('company-locked');
  await expect(locked.getByRole('button',{name:'Approve'})).toBeDisabled();
  await expect(locked.getByRole('button',{name:'Reject'})).toBeEnabled();
  const multi=page.locator('#egress-req-3');
  await expect(multi.getByText('policy changed since this request',{exact:false})).toBeVisible();
  await expect(multi.getByRole('button',{name:'Approve'})).toBeDisabled();
  await multi.getByLabel('Group that receives this grant').selectOption('ops');
  await expect(multi.getByRole('button',{name:'Approve'})).toBeEnabled();
  await multi.getByRole('button',{name:'Reject'}).click();
  await expect.poll(()=>posted.length).toBe(2);
  expect(posted[1]).toMatchObject({request_id:'req-3',team:'ops',note:'',decision:'reject'});
});

test('Approving an access request keeps the Requests tab, the scroll and the other requests in place',async({page})=>{
  const requests=['req-1','req-2','req-3','req-4'].map((id,index)=>egressRequest({id,destination:`host${index+1}.example.org`}));
  await networkShell(page,'',{egress_action:'/network/egress/decide',egress_requests:requests});
  const fresh=(left: string[], revision: number)=>({action:'/network/save',preview:'/network/preview',observe_action:'/network/observe',observation:null,
    egress_action:'/network/egress/decide',egress_requests:requests.filter(item=>left.includes(item.id as string)).map(item=>({...item,stale:true})),
    revision,saved_at:'2026-10-11T12:00:00Z',mode:'defaults-plus-team',served_mode:'',
    company_defaults:['*.example.com'],company_restrictions:['blocked.example.com'],company_locks:['locked.example.com'],
    team_grants:{eng:['group.example.com','host3.example.org']},teams:[{id:'eng',name:'Engineering'}],
    company_address_grants:[{cidr:'203.0.113.0/24',protocol:'tcp',port_start:443,port_end:443}],company_address_restrictions:[],company_address_locks:[],
    team_address_grants:{eng:[{cidr:'192.0.2.8/32',protocol:'tcp',port_start:22,port_end:22}]},groups:[{name:'Engineering',members:['Alice'],connectors:['docs']}]});
  let reloads=0;page.on('framenavigated',()=>{reloads+=1;});
  await egressDecisions(page,body=>body.request_id==='req-3'
    ? {ok:true,text:'Egress request approved: host3.example.org granted to Engineering in revision 5.',network:fresh(['req-1','req-2','req-4'],5)}
    : body.request_id==='req-2'
    ? {ok:false,text:'Another administrator already decided this request.',network:fresh(['req-1','req-4'],5)}
    : {ok:false,text:'The network policy changed. Reload before deciding.',network:fresh(['req-1','req-2','req-4'],5)});
  await page.getByRole('tab',{name:'Access requests · 4',exact:true}).click();
  const settings=page.locator('#settings');
  const third=page.locator('#egress-req-3');
  await third.scrollIntoViewIfNeeded();
  await page.locator('#egress-req-4').getByLabel('Note to the requester (optional)').fill('half typed');
  await third.getByRole('button',{name:'Approve'}).click();
  await expect(third.getByRole('status')).toContainText('host3.example.org · Egress request approved: host3.example.org granted to Engineering in revision 5.');
  await expect(page.getByRole('tab',{name:'Access requests · 3',exact:true})).toHaveAttribute('aria-selected','true');
  await expect(page.locator('#network-section-panel-requests')).toBeVisible();
  await expect(page.locator('#egress-requests > li')).toHaveCount(4);
  await expect(page.locator('#egress-req-4').getByLabel('Note to the requester (optional)')).toHaveValue('half typed');
  // The other cards post the new revision and show the policy moved.
  await expect(page.locator('#egress-req-1 input[name=network_revision]')).toHaveValue('5');
  await expect(page.locator('#egress-req-1').getByText('policy changed since this request',{exact:false})).toBeVisible();
  // The drawer is not reloaded to its top: the decided row is still in view.
  expect(await settings.evaluate(el=>el.scrollTop)).toBeGreaterThan(0);
  await expect(third).toBeInViewport();
  // A refused decision stays on its card with the reason.
  await page.locator('#egress-req-1').getByRole('button',{name:'Approve'}).click();
  await expect(page.locator('#egress-req-1').getByRole('alert')).toContainText('Reload before deciding');
  await expect(page.locator('#egress-requests > li')).toHaveCount(4);
  // A refusal for a request that left the list keeps its line and reason.
  await page.locator('#egress-req-2').getByRole('button',{name:'Approve'}).click();
  await expect(page.locator('#egress-req-2').getByRole('alert')).toContainText('host2.example.org · Another administrator already decided this request.');
  await expect(page.locator('#egress-requests > li')).toHaveCount(4);
  // The policy tab follows the new revision when it had no unsaved edits.
  await page.getByRole('tab',{name:'Access policy',exact:true}).click();
  await expect(page.getByText('Saved revision 5')).toBeVisible();
  expect(reloads).toBe(0);
});

test('An approval while the policy has unsaved edits keeps the edits and says the policy moved',async({page})=>{
  await networkShell(page,'',{egress_action:'/network/egress/decide',egress_requests:[egressRequest()]});
  await egressDecisions(page,()=>({ok:true,text:'Egress request approved.',network:{action:'/network/save',preview:'/network/preview',
    observe_action:'/network/observe',observation:null,egress_action:'/network/egress/decide',egress_requests:[],revision:5,
    saved_at:'2026-10-11T12:00:00Z',mode:'defaults-plus-team',served_mode:'',company_defaults:['*.example.com'],
    company_restrictions:['blocked.example.com'],company_locks:['locked.example.com'],team_grants:{eng:['group.example.com','example.org']},
    teams:[{id:'eng',name:'Engineering'}],company_address_grants:[],company_address_restrictions:[],company_address_locks:[],
    team_address_grants:{},groups:[]}}));
  await page.getByLabel('Default policy').selectOption('allow-all');
  await page.getByRole('tab',{name:'Access requests · 1',exact:true}).click();
  await page.locator('#egress-req-1').getByRole('button',{name:'Approve'}).click();
  await expect(page.locator('#egress-req-1').getByRole('status')).toContainText('Egress request approved.');
  await page.getByRole('tab',{name:'Access policy',exact:true}).click();
  await expect(page.getByLabel('Default policy')).toHaveValue('allow-all');
  await expect(page.locator('#network-form input[name=base_revision]')).toHaveValue('4');
  await expect(page.locator('#network-base-stale')).toContainText('saved revision 5 while you were editing');
  await expect(page.locator('#network-base-stale')).toContainText('so they cannot be saved');
  await page.getByRole('button',{name:'Discard changes'}).click();
  await expect(page.locator('#network-base-stale')).toHaveCount(0);
  await expect(page.locator('#network-form input[name=base_revision]')).toHaveValue('5');
  await expect(page.getByLabel('Default policy')).toHaveValue('defaults-plus-team');
});

test('Network offers every mode a node-authority deployment serves and locks single-mode deployments',async({page})=>{
  // ADR 0026 amendment 2026-10-13: each company keeps its own default rule.
  await networkShell(page,'',{served_modes:['allow-all','defaults-plus-team','none','team-only']});
  let select=page.getByLabel('Default policy');
  for(const value of ['none','team-only','defaults-plus-team','allow-all'])
    await expect(select.locator(`option[value="${value}"]`)).toBeEnabled();
  await expect(page.getByText('This deployment supports')).toHaveCount(0);
  await networkShell(page,'defaults-plus-team');
  select=page.getByLabel('Default policy');
  await expect(select.locator('option[value="allow-all"]')).toBeDisabled();
  await expect(select.locator('option[value="defaults-plus-team"]')).toBeEnabled();
  await expect(page.getByText('Your company can use')).toBeVisible();
});
