import {test, expect, type Page as BrowserPage} from '@playwright/test';

import {groupsShell as groupsShellOf} from './harness/chat-shell';

const CONFIRM='c'.repeat(32);
const NO_COUNTS={'mode-widened':0,'new-hostname':0,'new-address':0,'private-reach':0,'platform-adjacent':0,'credentialed-host':0,'credentialed-ip':0};
async function previewRoute(page: BrowserPage, finding={class:'new-hostname',subject:'person-1',kind:'hostname',value:'new.example.org',detail:'example'}) {
  await page.route('https://chat.test/network/preview', route => route.fulfill({contentType:'application/json',body:JSON.stringify({
    delta:{schema:1,findings:[finding],counts:{...NO_COUNTS,[finding.class]:1},refused:false,truncated:false},
    confirm:CONFIRM})}));
}
async function reviewAndConfirm(page: BrowserPage, scope: BrowserPage | ReturnType<BrowserPage['locator']> = page) {
  await scope.getByRole('button',{name:'Review and save'}).click();
  await expect(scope.getByText('Newly reachable hostnames · 1')).toBeVisible();
  await scope.getByRole('button',{name:'Confirm save'}).click();
}

// docs/editions.md: the specs of an extension use the Groups shell too, so it is in the harness.
const groupsShell = (page: BrowserPage) => groupsShellOf(page, page => previewRoute(page));

test('Groups edits members, network, and model policy through one native form',async({page})=>{
  await page.addInitScript(()=>{(window as any).groupsFields={model_choices:[
    {key:'fast',label:'Fast model'},
    {key:'careful',label:'Careful model'},
    {key:'old',label:'Old model · old/model',unavailable:'removed'},
  ]};});
  await groupsShell(page);
  await page.locator('.group-item').filter({hasText:'Engineering'}).click();
  const card=page.locator('#group-group-1');
  const oldRow=card.locator('label.check.unavailable').filter({hasText:'Old model'});
  await expect(oldRow.locator(':scope > *')).toHaveCount(2);
  await expect(oldRow.locator(':scope > span > small')).toHaveText('removed');
  await card.getByLabel('Group name').fill('Product Engineering');
  await card.getByLabel(/Alice Admin/).uncheck();
  await card.getByLabel(/Bob Builder/).check();
  await card.getByLabel('Allowed hostnames').fill('docs.example.com\napi.example.com');
  await card.getByLabel('Inherit the company model catalog').uncheck();
  await card.getByLabel('Fast model').check();
  await card.getByLabel('Default model').selectOption('fast');
  // A hostname change is reviewed first (ADR 0120); the confirmed form posts natively.
  await reviewAndConfirm(page,card);
  const submission=await page.evaluate(()=>(window as any).submitted);
  expect(submission.action).toBe('/company/groups');
  const body=Object.fromEntries(submission.entries);
  expect(body).toMatchObject({csrfmiddlewaretoken:'csrf',confirm:CONFIRM,group:'group-1',revision:'3',name:'Product Engineering',subjects:'person-2',hostnames:'docs.example.com\napi.example.com',network_revision:'7',model_policy:'1',allowed_models:'fast',default_model:'fast'});
  expect(body).not.toHaveProperty('inherit_models');
});

test('Groups lists groups beside one editor and creates a group with its members in one form',async({page})=>{
  await groupsShell(page);
  await expect(page.locator('.group-item')).toHaveCount(1);
  await expect(page.locator('.group-item.active')).toContainText('1 member');
  await expect(page.locator('#group-group-1 h3')).toHaveText('Engineering');
  await expect(page.getByText('A person can belong to several groups.',{exact:false})).toBeVisible();
  await page.getByRole('button',{name:'+ New group'}).click();
  const form=page.locator('#group-new');
  await expect(form.getByLabel('Group name')).toBeFocused();
  await expect(form.getByRole('button',{name:'Create group'})).toBeDisabled();
  await form.getByLabel('Group name').fill('Support');
  await form.getByLabel(/Bob Builder/).check();
  await expect(form.getByText('Members · 1 selected')).toBeVisible();
  await expect(form.getByRole('button',{name:/browser tools/})).toHaveCount(0);
  await form.getByRole('button',{name:'Create group'}).click();
  const body=Object.fromEntries((await page.evaluate(()=>(window as any).submitted)).entries);
  expect(body).toMatchObject({name:'Support',subjects:'person-2',model_policy:'1',inherit_models:'on',review_policy:'1',review_shell:'inherit',network_revision:'7'});
  expect(body).not.toHaveProperty('group');
  expect(body).not.toHaveProperty('revision');
  await form.getByRole('button',{name:'Cancel'}).click();
  await expect(page.locator('#group-group-1')).toBeVisible();
});

test('Groups requires an in-page confirmation before removal',async({page})=>{
  await page.addInitScript(()=>{(window as any).groupHostnames=[];});
  await groupsShell(page);
  const card=page.locator('#group-group-1');
  await card.getByRole('button',{name:'Remove group'}).click();
  await expect(card.getByRole('region',{name:'Remove Engineering?'})).toContainText('1 member');
  expect(await page.evaluate(()=>(window as any).submitted ?? null)).toBeNull();
  await card.getByRole('button',{name:'Cancel'}).click();
  await expect(card.getByRole('button',{name:'Confirm removal'})).toHaveCount(0);
  expect(await page.evaluate(()=>(window as any).submitted ?? null)).toBeNull();
  await card.getByRole('button',{name:'Remove group'}).click();
  await card.getByRole('button',{name:'Confirm removal'}).click();
  const body=Object.fromEntries((await page.evaluate(()=>(window as any).submitted)).entries);
  expect(body).toMatchObject({csrfmiddlewaretoken:'csrf',remove_group:'group-1',revision:'3'});
});

test('Groups explains every setting that keeps a group from being removed yet',async({page})=>{
  const blocked='This group is still in use: it still grants 1 hostname and 2 IP address rules in Network → Access policy; connector "files" in Connectors. Move these to other groups or remove them before removing the group; a removed group would apply them to no one.';
  await page.addInitScript(text=>{(window as any).groupAddressGrants=2;(window as any).groupRemovalBlocked=text;},blocked);
  await groupsShell(page);
  const card=page.locator('#group-group-1');
  await card.getByRole('button',{name:'Remove group'}).click();
  await expect(card.getByRole('alert')).toHaveText(blocked);
  await expect(card.getByRole('button',{name:'Confirm removal'})).toHaveCount(0);
  await card.getByRole('button',{name:'Cancel'}).click();
  await expect(card.getByRole('button',{name:'Remove group'})).toBeVisible();
});

test('Groups raises review for a group and saves the company baseline separately',async({page})=>{
  await groupsShell(page);
  await page.locator('.group-item').filter({hasText:'Engineering'}).click();
  const card=page.locator('#group-group-1');
  const connector=card.getByLabel('Connector actions');
  await expect(connector).toHaveValue('inherit');
  await expect(connector.locator('option[value="off"]')).toHaveCount(0);
  await connector.selectOption('required');
  await card.getByRole('button',{name:'Save group'}).click();
  let body=Object.fromEntries((await page.evaluate(()=>(window as any).submitted)).entries);
  expect(body).toMatchObject({group:'group-1',review_policy:'1',review_revision:'',review_shell:'inherit',review_connector:'required'});
  const company=page.locator('.company-review');
  await expect(company.getByRole('button',{name:'Save review settings'})).toBeDisabled();
  await expect(company.getByLabel('Workspace commands').locator('option[value="advisory"]')).toHaveCount(1);
  await company.getByLabel('Workspace commands').selectOption('required');
  await company.getByRole('button',{name:'Save review settings'}).click();
  body=Object.fromEntries((await page.evaluate(()=>(window as any).submitted)).entries);
  expect(body).toEqual({csrfmiddlewaretoken:'csrf',company_review:'1',review_revision:'12',review_shell:'required',review_connector:'required'});
});

test('Groups names the selected review model and the classes it reviews',async({page})=>{
  await groupsShell(page);
  const company=page.locator('.company-review');
  await expect(company).toContainText('Review model: Claude Haiku 4.5 (claude-haiku-4-5-20251001)');
  await expect(company).toContainText('It reviews workspace commands and connector actions in the modes set below. It always reviews browser actions, schedules and delegation in required mode.');
  await expect(company).not.toContainText('A reviewer model checks each action before it runs');
  await company.getByLabel('Review model').selectOption('');
  await company.getByRole('button',{name:'Save review model'}).click();
  const body=Object.fromEntries((await page.evaluate(()=>(window as any).submitted)).entries);
  expect(body).toEqual({csrfmiddlewaretoken:'csrf',review_model_select:'1',review_model_revision:'20',review_model_endpoint:''});
});

test('Groups states that automated review is not active without a review model and offers no mode',async({page})=>{
  await page.addInitScript(()=>{(window as any).reviewModel={revision:null,selected:null,supported:['Claude Haiku 4.5 (claude-haiku-4-5-20251001)'],choices:[
    {id:'endpoint-1',label:'Haiku',model:'claude-haiku-4-5-20251001',name:'Claude Haiku 4.5 (claude-haiku-4-5-20251001)',eligible:true,reason:''},
    {id:'endpoint-2',label:'Untested',model:'claude-haiku-4-5-20251001',name:'Claude Haiku 4.5 (claude-haiku-4-5-20251001)',eligible:false,reason:'Test required'}]};});
  await groupsShell(page);
  const company=page.locator('.company-review');
  await expect(company).toContainText('Automated review is off.');
  await expect(company).toContainText("add the company's Anthropic key and an endpoint for Claude Haiku 4.5 (claude-haiku-4-5-20251001), and test it");
  await expect(company.locator('details', {hasText: 'More'})).toContainText('not judged while review is off');
  const why = company.locator('.review-model-unavailable');
  await expect(why.locator('summary')).toHaveText("Why other endpoints can't be chosen (1)");
  await expect(why).toContainText('Test required: Untested');
  await expect(company.getByLabel('Workspace commands')).toHaveCount(0);
  await expect(company.getByRole('button',{name:'Save review settings'})).toHaveCount(0);
  await expect(company.getByLabel('Review model').locator('option')).toHaveCount(2);
  const card=page.locator('#group-group-1');
  await expect(card.getByLabel('Connector actions')).toHaveCount(0);
  await expect(card).toContainText('Automated review is not active because no review model is selected.');
  await card.getByLabel('Group name').fill('Renamed');
  await card.getByRole('button',{name:'Save group'}).click();
  let body=Object.fromEntries((await page.evaluate(()=>(window as any).submitted)).entries);
  expect(body).not.toHaveProperty('review_policy');
  await company.getByLabel('Review model').selectOption('endpoint-1');
  await company.getByRole('button',{name:'Save review model'}).click();
  body=Object.fromEntries((await page.evaluate(()=>(window as any).submitted)).entries);
  expect(body).toEqual({csrfmiddlewaretoken:'csrf',review_model_select:'1',review_model_revision:'',review_model_endpoint:'endpoint-1'});
});

test('Groups shows no review model picker when no endpoint can be chosen',async({page})=>{
  await page.addInitScript(()=>{(window as any).reviewModel={revision:null,selected:null,supported:['Claude Haiku 4.5 (claude-haiku-4-5-20251001)'],choices:[
    {id:'endpoint-1',label:'anthropic',model:'claude-sonnet-5',name:'Claude Sonnet 5',eligible:false,reason:'its model is not a supported review model'},
    {id:'endpoint-2',label:'anthropic-check',model:'claude-sonnet-5',name:'Claude Sonnet 5',eligible:false,reason:'its model is not a supported review model'},
    {id:'endpoint-3',label:'haiku-live',model:'claude-haiku-4-5-20251001',name:'Claude Haiku 4.5',eligible:false,reason:'disabled'}]};});
  await groupsShell(page);
  const company=page.locator('.company-review');
  await expect(company).toContainText('No endpoint can be the review model yet.');
  await expect(company.getByLabel('Review model')).toHaveCount(0);
  await expect(company.getByRole('button',{name:'Save review model'})).toHaveCount(0);
  const why=company.locator('.review-model-unavailable');
  await expect(why.locator('li')).toHaveCount(2);
  await expect(why).toContainText('Its model is not a supported review model: anthropic, anthropic-check');
  await expect(why).toContainText('Disabled: haiku-live');
});


test('Groups omits the retired browser entitlement and ignores the retired company browser setting',async({page})=>{
  await page.addInitScript(()=>{(window as any).browserCompanyEnabled=false;});
  await groupsShell(page);
  await page.locator('.group-item').filter({hasText:'Engineering'}).click();
  const card=page.locator('#group-group-1');
  await expect(card.getByText('Enable browser tools in Security to set group restrictions.')).toHaveCount(0);
  await expect(card.getByLabel('Allow browser tools for this group')).toHaveCount(0);
  await card.getByLabel('Group name').fill('Engineering team');
  await card.getByRole('button',{name:'Save group'}).click();
  const submission=await page.evaluate(()=>(window as any).submitted);
  expect(submission.action).toBe('/company/groups');
  const body=Object.fromEntries(submission.entries);
  expect(body).toMatchObject({csrfmiddlewaretoken:'csrf'});
  expect(body).not.toHaveProperty('browser_policy');
  expect(body).not.toHaveProperty('browser_revision');
  expect(body).not.toHaveProperty('browser_enabled');
});

test('Groups shows effective settings, fits a phone, and clears on sign-out',async({page})=>{
  await page.setViewportSize({width:375,height:812});await groupsShell(page);
  await page.getByLabel('Member').selectOption('person-1');
  await expect(page.getByRole('heading',{name:'Alice Admin'})).toBeVisible();
  // Plain rows; the raw policy stays in its closed disclosure.
  await expect(page.getByText('Network hostname',{exact:true})).toBeVisible();
  await expect(page.getByText('docs.example.com',{exact:true})).toBeVisible();
  await expect(page.locator('.effective-result pre').first()).toBeHidden();
  await expect(page.getByText('fast · Engineering')).toBeVisible();
  await expect(page.getByText('required · Engineering')).toBeVisible();
  expect(await page.locator('#settings').evaluate(el=>el.scrollWidth<=el.clientWidth)).toBe(true);
  await page.evaluate(()=>window.dispatchEvent(new Event('platform-signed-out')));
  await expect(page.locator('#company-groups-view')).toBeEmpty();
});
