import {test, expect} from '@playwright/test';
import {crc32, deflateSync} from 'node:zlib';
import {script, css, snapshot, full, shell, sections, controlsFixture} from './harness/security-shell';

test('Security omits the retired browser entitlement even with an old snapshot',async({page})=>{
  await page.route('https://security.test/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/company/security/api/') return route.fulfill({json:{...snapshot,browser_tools:{available:true,enabled:false,ready:true}}});
    return route.fulfill({contentType:'text/html',body:'<input name="csrfmiddlewaretoken" value="csrf"><div id="security-react" data-api="/company/security/api/" hidden></div><div id="security-fallback">Native Security form</div>'});
  });
  await page.goto('https://security.test/company/security/');
  await page.addScriptTag({content:script});
  await expect(page.locator('#browser-tools')).toHaveCount(0);
  await expect(page.getByRole('button',{name:/browser tools for everyone/i})).toHaveCount(0);
});

test('Security switches inbound apps, states their reach, and stops one app',async({page})=>{
  let apps={available:true,enabled:false,ready:true,apps:[] as {id:string;name:string;port:number;member:string;created_at:string}[]};
  const stops:string[]=[];
  await page.route('https://security.test/**',async request=>{
    const path=new URL(request.request().url()).pathname;
    if(path==='/company/security/api/') return request.fulfill({json:{...snapshot,inbound_apps:apps}});
    const action=path.match(/\/api\/(inbound-app[a-z-]*)\/$/)?.[1];
    if(action==='inbound-app-stop'){
      stops.push(request.request().postData()||'');
      apps={...apps,apps:[]};
      return request.fulfill({json:{notice:'Notes is stopped.',snapshot:{...snapshot,inbound_apps:apps}}});
    }
    if(action){
      apps={...apps,enabled:action==='inbound-apps-enable',
        apps:action==='inbound-apps-enable'?[{id:'app-1',name:'Notes',port:8080,member:'Alice',created_at:''}]:[]};
      return request.fulfill({json:{notice:'Saved.',snapshot:{...snapshot,inbound_apps:apps}}});
    }
    return request.fulfill({contentType:'text/html',body:'<input name="csrfmiddlewaretoken" value="csrf"><div id="security-react" data-api="/company/security/api/" hidden></div><div id="security-fallback">Native Security form</div>'});
  });
  await page.goto('https://security.test/company/security/#section=apps');
  await page.addScriptTag({content:script});
  const card=page.locator('#inbound-apps');
  await expect(card).toContainText("Anyone with the app's link");
  await expect(card).toContainText('The server tells the browser to open apps in a sandbox on this site, so they do not receive members');
  await page.getByRole('button',{name:'Turn on inbound apps'}).click();
  await expect(card).toContainText('Notes on port 8080, Alice');
  await card.getByRole('button',{name:'Stop'}).click();
  await expect(card).not.toContainText('Notes on port 8080');
  expect(stops.length).toBe(1);
  expect(stops[0]).toContain('app-1');
  await page.getByRole('button',{name:'Turn off inbound apps'}).click();
  await expect(card).toContainText('Off');
});

test('Security island shows an invitation only in its effect reply',async({page})=>{
  const actions:string[]=[];
  const sessionSaves:{idle_seconds:number|null;absolute_seconds:number|null}[]=[];
  let sessionState={
    revision:null as number|null,
    idle_seconds:28800 as number|null,
    absolute_seconds:604800 as number|null,
    idle_choices:[null,1800,3600,14400,28800,86400,172800],
    absolute_choices:[null,43200,86400,604800,2592000],
    default:{idle_seconds:28800,absolute_seconds:604800},
    saved_at:'',
  };
  await page.route('https://security.test/**',async route=>{
    const url=new URL(route.request().url());
    if(url.pathname==='/company/security/api/') return route.fulfill({json:snapshot});
    if(url.pathname==='/company/sign-in-sessions/api/'){
      if(route.request().method()==='POST'){
        const body=route.request().postDataJSON() as {idle_seconds:number|null;absolute_seconds:number|null};
        const nextRevision=(sessionState.revision??0)+1;
        sessionSaves.push({idle_seconds:body.idle_seconds,absolute_seconds:body.absolute_seconds});
        sessionState={...sessionState,revision:nextRevision,
          idle_seconds:body.idle_seconds,absolute_seconds:body.absolute_seconds,
          saved_at:`2026-12-2${nextRevision}T20:00:00Z`};
      }
      return route.fulfill({json:sessionState});
    }
    if(url.pathname.endsWith('/invite/')){
      actions.push('invite');
      return route.fulfill({json:{snapshot,one_time:{kind:'invitation',value:'https://security.test/invite/secret'}}});
    }
    return route.fulfill({contentType:'text/html',body:'<input name="csrfmiddlewaretoken" value="csrf"><div id="security-react" data-api="/company/security/api/" hidden></div><div id="security-fallback"><p>Native Security form</p></div>'});
  });
  await page.goto('https://security.test/company/security/#section=sign-in');
  await page.addStyleTag({content:css});
  await page.addScriptTag({content:script});
  await expect(page.getByRole('heading',{name:'Bank'})).toBeVisible();
  await expect(page.getByText('Native Security form')).toBeHidden();
  await page.getByLabel('Work email').fill('colleague@bank.example');
  await page.getByRole('button',{name:'Create invitation link'}).click();
  await expect(page.getByText('https://security.test/invite/secret')).toBeVisible();
  expect(actions).toEqual(['invite']);
  // Confirmations for turning off maximum session length and turning inactivity sign-out back on.
  const card=page.locator('#sign-in-sessions');
  await expect(card).toBeVisible();
  const maxSelect=card.locator('select[name="absolute"]');
  const idleSelect=card.locator('select[name="idle"]');
  const saveButton=card.getByRole('button',{name:'Save sign-in sessions'});
  const note=card.locator('p.muted.small');
  const savedText=(rev:number)=>page.evaluate(iso=>`Saved ${new Date(iso).toLocaleString()}.`,`2026-12-2${rev}T20:00:00Z`);
  // Turning maximum session length off asks for danger confirmation; Escape stays on the section without saving.
  await maxSelect.selectOption('');
  await saveButton.click();
  const maxDialog=page.getByRole('dialog',{name:'Turn off maximum session length?'});
  await expect(maxDialog).toContainText('A stolen session cookie stays valid until sign-out, suspension, a password reset, a limit change, or 30 days without any request.');
  await expect(maxDialog.getByRole('button',{name:'Turn off limit'})).toBeFocused();
  expect(sessionSaves).toEqual([]);
  await page.keyboard.press('Escape');
  await expect(maxDialog).toHaveCount(0);
  expect(new URL(page.url()).hash).toBe('#section=sign-in');
  await expect(saveButton).toBeFocused();
  expect(sessionSaves).toEqual([]);
  // Confirming saves maximum session length as Off.
  await saveButton.click();
  await maxDialog.getByRole('button',{name:'Turn off limit'}).click();
  await expect(maxDialog).toHaveCount(0);
  await expect(note).toHaveText(await savedText(1));
  await expect(maxSelect).toHaveValue('');
  expect(sessionSaves[0]).toEqual({idle_seconds:28800,absolute_seconds:null});
  // Turning inactivity sign-out off saves directly without a confirmation dialog.
  await idleSelect.selectOption('');
  await saveButton.click();
  await expect(note).toHaveText(await savedText(2));
  await expect(idleSelect).toHaveValue('');
  expect(sessionSaves[1]).toEqual({idle_seconds:null,absolute_seconds:null});
  await expect(page.getByRole('dialog')).toHaveCount(0);
  // Turning inactivity sign-out back on opens its confirmation dialog; Cancel does not save.
  await idleSelect.selectOption('28800');
  await saveButton.click();
  const idleDialog=page.getByRole('dialog',{name:'Turn on inactivity sign-out?'});
  await expect(idleDialog).toContainText('Automatic logout after idle is a security boost, but it disrupts work and may cause a decrease in team productivity.');
  await expect(idleDialog.getByRole('button',{name:'Turn on inactivity sign-out'})).toBeFocused();
  await idleDialog.getByRole('button',{name:'Cancel'}).click();
  await expect(idleDialog).toHaveCount(0);
  expect(sessionSaves.length).toBe(2);
  // Confirming saves inactivity sign-out back on.
  await saveButton.click();
  await idleDialog.getByRole('button',{name:'Turn on inactivity sign-out'}).click();
  await expect(idleDialog).toHaveCount(0);
  await expect(note).toHaveText(await savedText(3));
  await expect(idleSelect).toHaveValue('28800');
  expect(sessionSaves[2]).toEqual({idle_seconds:28800,absolute_seconds:null});
  // Turning both in one submit shows both confirmation dialogs sequentially before saving.
  await idleSelect.selectOption('');
  await maxSelect.selectOption('604800');
  await saveButton.click();
  await expect(note).toHaveText(await savedText(4));
  await expect(idleSelect).toHaveValue('');
  await expect(maxSelect).toHaveValue('604800');
  expect(sessionSaves[3]).toEqual({idle_seconds:null,absolute_seconds:604800});
  await idleSelect.selectOption('28800');
  await maxSelect.selectOption('');
  await saveButton.click();
  await expect(maxDialog).toBeVisible();
  await maxDialog.getByRole('button',{name:'Turn off limit'}).click();
  await expect(idleDialog).toBeVisible();
  expect(sessionSaves.length).toBe(4);
  await idleDialog.getByRole('button',{name:'Turn on inactivity sign-out'}).click();
  await expect(idleDialog).toHaveCount(0);
  await expect(note).toHaveText(await savedText(5));
  expect(sessionSaves[4]).toEqual({idle_seconds:28800,absolute_seconds:null});
});

test('an emailed invitation batch reports refused addresses beside the form',async({page})=>{
  const emailed={...snapshot,invitation_email_enabled:true};
  await page.route('https://security.test/**',route=>{
    const url=new URL(route.request().url());
    if(url.pathname==='/company/security/api/') return route.fulfill({json:emailed});
    if(url.pathname.endsWith('/invite/')) return route.fulfill({json:{snapshot:emailed,
      notice:'Mail provider accepted invitations for: first@bank.example.',
      error:'No invitation was created for: second@bank.example.',
      refused:['second@bank.example']}});
    return route.fulfill({contentType:'text/html',body:'<input name="csrfmiddlewaretoken" value="csrf"><div id="security-react" data-api="/company/security/api/" hidden></div><div id="security-fallback"></div>'});
  });
  await page.goto('https://security.test/company/security/#section=sign-in');
  await page.addScriptTag({content:script});
  await page.getByLabel('Work email addresses').fill('first@bank.example, second@bank.example');
  await page.getByRole('button',{name:'Email invitation'}).click();
  const invite=page.locator('#invite');
  await expect(invite.getByRole('status')).toContainText('first@bank.example');
  await expect(invite.getByRole('alert')).toContainText('second@bank.example');
  await expect(invite.getByLabel('Work email addresses')).toHaveValue('second@bank.example');
});

test('failed Security bootstrap leaves the native page usable',async({page})=>{
  await page.route('https://security.test/**',route=>{
    if(route.request().url().endsWith('/company/security/api/'))
      return route.fulfill({status:503,body:'unavailable'});
    return route.fulfill({contentType:'text/html',body:'<input name="csrfmiddlewaretoken" value="csrf"><div id="security-react" data-api="/company/security/api/" hidden></div><div id="security-fallback"><button>Native action</button></div>'});
  });
  await page.goto('https://security.test/company/security/');
  await page.addScriptTag({content:script});
  await expect(page.getByRole('button',{name:'Native action'})).toBeVisible();
  await expect(page.locator('#security-react')).toBeHidden();
});

test('Security island fits a phone viewport',async({page})=>{
  await page.setViewportSize({width:390,height:844});
  await page.route('https://security.test/**',route=>{
    if(route.request().url().endsWith('/company/security/api/'))
      return route.fulfill({json:snapshot});
    return route.fulfill({contentType:'text/html',body:'<meta name="viewport" content="width=device-width, initial-scale=1"><input name="csrfmiddlewaretoken" value="csrf"><div id="security-react" data-api="/company/security/api/" hidden></div><div id="security-fallback">Native Security form</div>'});
  });
  await page.goto('https://security.test/company/security/#section=sign-in');
  await page.addStyleTag({content:css});
  await page.addScriptTag({content:script});
  await expect(page.getByRole('heading',{name:'Bank'})).toBeVisible();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await expect(page.getByRole('button',{name:'Create invitation link'})).toBeVisible();
});

test('a proxy block on an upload is not reported as a lost sign-in',async({page})=>{
  await page.route('https://security.test/**',async route=>{
    const url=new URL(route.request().url());
    if(url.pathname==='/company/security/api/') return route.fulfill({json:snapshot});
    if(url.pathname==='/company/security/api/logo/')
      return route.fulfill({status:403,contentType:'text/html',body:'<title>Attention Required! | Cloudflare</title>'});
    return route.fulfill({contentType:'text/html',body:'<input name="csrfmiddlewaretoken" value="csrf"><div id="security-react" data-api="/company/security/api/" hidden></div><div id="security-fallback"><p>Native Security form</p></div>'});
  });
  await page.goto('https://security.test/company/security/#section=branding');
  await page.addStyleTag({content:css});
  await page.addScriptTag({content:script});
  await page.locator('#logo input[type=file]').setInputFiles({name:'logo.png',mimeType:'image/png',buffer:Buffer.from('png')});
  await page.locator('#logo button',{hasText:'logo'}).last().click();
  await expect(page.getByText('blocked before it reached the server.')).toBeVisible();
  await expect(page.getByText('Your sign-in has ended')).toHaveCount(0);
});

function png(width:number,height:number){
  const chunk=(kind:string,data:Buffer)=>{const head=Buffer.alloc(4);head.writeUInt32BE(data.length);
    const body=Buffer.concat([Buffer.from(kind),data]);const tail=Buffer.alloc(4);tail.writeUInt32BE(crc32(body));
    return Buffer.concat([head,body,tail]);};
  const header=Buffer.alloc(13);header.writeUInt32BE(width,0);header.writeUInt32BE(height,4);header[8]=8;header[9]=2;
  const rows=Buffer.alloc((width*3+1)*height);
  for(let i=0;i<rows.length;i++) rows[i]=i%(width*3+1)===0?0:(i*31)%251;  // filter byte 0 on each row
  return Buffer.concat([Buffer.from([0x89,0x50,0x4e,0x47,0x0d,0x0a,0x1a,0x0a]),chunk('IHDR',header),
    chunk('IDAT',deflateSync(rows)),chunk('IEND',Buffer.alloc(0))]);
}

test('an oversized logo is scaled down in the browser before upload',async({page})=>{
  let received:{width:number;height:number;bytes:number}|null=null;
  await page.route('https://security.test/**',async route=>{
    const url=new URL(route.request().url());
    if(url.pathname==='/company/security/api/') return route.fulfill({json:snapshot});
    if(url.pathname==='/company/security/api/logo/'){
      const body=route.request().postDataBuffer()!;
      const start=body.indexOf(Buffer.from([0x89,0x50,0x4e,0x47]));
      const end=body.indexOf(Buffer.from('IEND'),start)+8;
      received={width:body.readUInt32BE(start+16),height:body.readUInt32BE(start+20),bytes:end-start};
      return route.fulfill({json:{notice:'Your company logo is saved.',snapshot}});
    }
    return route.fulfill({contentType:'text/html',body:'<input name="csrfmiddlewaretoken" value="csrf"><div id="security-react" data-api="/company/security/api/" hidden></div><div id="security-fallback"><p>Native Security form</p></div>'});
  });
  await page.goto('https://security.test/company/security/#section=branding');
  await page.addStyleTag({content:css});
  await page.addScriptTag({content:script});
  const original=png(2000,1000);
  await page.locator('#logo input[type=file]').setInputFiles({name:'logo.png',mimeType:'image/png',buffer:original});
  await page.locator('#logo button',{hasText:'logo'}).last().click();
  await expect(page.getByText('Your company logo is saved.')).toBeVisible();
  expect(received).not.toBeNull();
  expect(Math.max(received!.width,received!.height)).toBeLessThanOrEqual(1024);
  expect(received!.width/received!.height).toBeCloseTo(2,1);
  expect(received!.bytes).toBeLessThanOrEqual(256*1024);
  await expect(page.locator('#logo')).toContainText('Recommended: a wide PNG with a transparent background, about 480 × 96 pixels');
});

test('Security omits retention for a sign-in the server refuses and shows the period of the answer',async({page})=>{
  let status=404;
  await page.route('https://security.test/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/company/security/api/') return route.fulfill({json:snapshot});
    if(path==='/company/retention/api/') return status===404?route.fulfill({status:404,body:''}):route.fulfill({json:{schema:1,
      revision:1,conversation_days:365,changed_at:null,changed_by:null,minimum_days:90,maximum_days:3650}});
    return route.fulfill({contentType:'text/html',body:'<input name="csrfmiddlewaretoken" value="csrf"><div id="security-react" data-api="/company/security/api/" hidden></div><div id="security-fallback">Native Security form</div>'});
  });
  await page.goto('https://security.test/company/security/#section=retention');
  await page.addScriptTag({content:script});
  await expect(page.locator('#history')).toBeVisible();
  await expect(page.locator('#retention')).toHaveCount(0);
  status=200;
  await page.reload();
  await page.addScriptTag({content:script});
  await expect(page.locator('#retention-current')).toContainText('365 days');
  await expect(page.getByLabel('Days to keep conversations')).toHaveAttribute('max','3650');
  // docs/editions.md: the open edition has no tiers and shows the range of the answer.
  await expect(page.locator('#retention')).toContainText('From 90 to 3,650 days.');
});

test('Security model ceiling saves exact model and provider restrictions separately from product setup',async({page})=>{
 const requests:any[]=[];
 const policy={revision:null,allowed_models:null,allowed_origins:null,can_manage:true,choices:[{key:'endpoint:lab',label:'Lab model'},{key:'endpoint:test',label:'Company provider'}]};
 await page.route('https://security.test/**',async route=>{
  const path=new URL(route.request().url()).pathname;
  if(path==='/company/security/api/')return route.fulfill({json:{...snapshot,model_access:true}});
  if(path==='/company/model-access'){
   if(route.request().method()==='POST'){requests.push(JSON.parse(route.request().postData()!));expect(route.request().headers()['x-csrftoken']).toBe('csrf');return route.fulfill({json:{...policy,revision:2,...requests[0]}});}
   return route.fulfill({json:policy});
  }
  return route.fulfill({contentType:'text/html',body:'<input name="csrfmiddlewaretoken" value="csrf"><div id="security-react" data-api="/company/security/api/" hidden></div><div id="security-fallback"></div>'});
 });
 await page.goto('https://security.test/company/security/#section=models');await page.addScriptTag({content:script});
 const panel=page.getByRole('region',{name:'Model access restrictions'});
 await panel.getByLabel('Restrict allowed models').check();await panel.getByLabel('Company provider',{exact:true}).uncheck();
 await panel.getByLabel('Restrict registered provider origins').check();await panel.getByLabel('Approved provider origins').fill('https://api.openai.com');
 await panel.getByRole('button',{name:'Save model restrictions',exact:true}).click();
 await expect.poll(()=>requests.length).toBe(1);expect(requests[0]).toEqual({expected_revision:null,allowed_models:['endpoint:lab'],allowed_origins:['https://api.openai.com']});
 await expect(page.locator('.security-section-head').getByRole('status')).toContainText('Takes effect within a few minutes');
});

test('the Security overview lists each available section with its current state',async({page})=>{
  const choices=['a','b','c','d','e'].map(key=>({key,label:key}));
  await sections(page,{json:{...full,model_access:true},ceiling:{revision:2,allowed_models:['a','b','c'],
    allowed_origins:['https://one.example','https://two.example'],can_manage:true,choices}});
  // docs/editions.md: these are the rows of the open sections.
  await expect(page.locator('#security-row-models .security-section-state')).toHaveText('3 of 5 models allowed · 2 approved providers');
  // docs/editions.md (R9-F): the open edition has no block by the company security settings, so the apps row says the
  // saved switch.
  await expect(page.locator('#security-row-apps .security-section-state')).toHaveText('On · 1 shared app');
  await expect(page.locator('.security-card')).toHaveCount(0);
  // An unrestricted ceiling reads as such; a server without one hides the row.
  await page.unrouteAll();
  await sections(page,{json:{...full,model_access:true},ceiling:{revision:null,allowed_models:null,allowed_origins:null,can_manage:true,choices}});
  await expect(page.locator('#security-row-models .security-section-state')).toHaveText('All models allowed · any provider');
  await page.unrouteAll();
  await sections(page,{json:{...full,model_access:true}});
  await expect(page.locator('#security-row-branding')).toBeVisible();
  await expect(page.locator('#security-row-models')).toHaveCount(0);
  // docs/editions.md: the open edition offers no slot entry, so the page has only its own sections and cards.
  await page.unrouteAll();
  await sections(page,{json:{...full,model_access:true,extensions:{offered:{}},operations_policy:{available:true,missing:false,ready:true}}});
  await expect(page.getByRole('navigation',{name:'Security settings'}).locator('.security-section-name')).toHaveText(['Sign-in and people',
    'Operations policy','Shared apps','Retention and history','Branding']);
  // Each summary says the state of its open settings.
  await expect(page.locator('#security-row-sign-in .security-section-state')).toHaveText('Passwords allowed');
  await expect(page.locator('#security-row-computers .security-section-state')).toHaveText('Operations policy saved');
  await expect(page.locator('#security-row-retention .security-section-state')).toHaveText('1 recent change');
  await page.locator('#security-row-sign-in').click();
  await expect(page.locator('#sign-in-policy')).toBeVisible();
  await expect(page.locator('#sign-in-policy .muted').first()).toHaveText('Choose whether members also enter a code from an authenticator app.');
  await page.getByRole('button',{name:'← Back'}).click();
  await page.locator('#security-row-computers').click();
  await expect(page.locator('#operations-policy')).toContainText('Set up the company policy that inbound apps need.');
  await expect(page.locator('#operations-policy')).toContainText('Turn on inbound apps in Shared apps.');
});

test('opening a section shows only its cards and focuses its heading; Back restores the overview',async({page})=>{
  await sections(page);
  await page.getByRole('link',{name:/Shared apps/}).click();
  await expect(page.locator('#security-section-title')).toHaveText('Shared apps');
  await expect(page.locator('#security-section-title')).toBeFocused();
  await expect(page.locator('.security-card')).toHaveCount(1);
  await expect(page.locator('#inbound-apps')).toBeVisible();
  await expect(page.locator('#invite')).toHaveCount(0);
  expect(new URL(page.url()).hash).toBe('#section=apps');
  await page.getByRole('button',{name:'← Back'}).click();
  await expect(page.locator('#security-row-apps')).toBeFocused();
  await expect(page.locator('.security-card')).toHaveCount(0);
  expect(new URL(page.url()).hash).toBe('');
  // Browser Forward and Back follow the same entries.
  await page.goForward();
  await expect(page.locator('#security-section-title')).toHaveText('Shared apps');
  await page.goBack();
  await expect(page.locator('#security-row-apps')).toBeVisible();
  // A row opens from the keyboard, and Escape in a section is Back.
  await page.locator('#security-row-branding').focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('heading',{name:'Branding'})).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(page.locator('#security-row-branding')).toBeFocused();
});

test('leaving a section with an unsaved field asks to discard or keep editing',async({page})=>{
  await sections(page);
  await page.locator('#security-row-sign-in').click();
  await page.getByLabel('Work email').fill('new.example');
  await page.getByRole('button',{name:'← Back'}).click();
  const bar=page.locator('#security-unsaved');
  await expect(bar).toContainText('You have unsaved changes');
  await expect(bar.getByRole('button',{name:'Keep editing'})).toBeFocused();
  await bar.getByRole('button',{name:'Keep editing'}).click();
  await expect(bar).toHaveCount(0);
  await expect(page.getByLabel('Work email')).toHaveValue('new.example');
  // Browser Back is held the same way, and the address returns to the section.
  await page.goBack();
  await expect(bar).toBeVisible();
  await bar.getByRole('button',{name:'Keep editing'}).click();
  expect(new URL(page.url()).hash).toBe('#section=sign-in');
  await page.getByLabel('Work email').focus();
  await page.keyboard.press('Escape');
  await expect(bar).toBeVisible();
  await bar.getByRole('button',{name:'Discard changes'}).click();
  await expect(page.locator('#security-row-sign-in')).toBeFocused();
  await expect(page.locator('#invite')).toHaveCount(0);
  // A field changed back to its value does not hold Back.
  await page.locator('#security-row-sign-in').click();
  await page.getByLabel('Work email').fill('x');
  await page.getByLabel('Work email').fill('');
  await page.getByRole('button',{name:'← Back'}).click();
  await expect(bar).toHaveCount(0);
  await expect(page.locator('#security-row-sign-in')).toBeVisible();
});

test('a hash or card link opens its section',async({page})=>{
  await sections(page,{hash:'#section=retention'});
  // docs/editions.md: an extension adds its own cards to this section; the open page shows its own.
  await expect(page.locator('#security-section-title')).toBeVisible();
  await expect(page.locator('#history')).toBeVisible();
  await expect(page.locator('#logo')).toHaveCount(0);
  await page.evaluate(()=>{location.hash='section=apps';});
  await expect(page.locator('#security-section-title')).toHaveText('Shared apps');
  await expect(page.locator('#security-section-title')).toBeFocused();
  await expect(page.locator('#inbound-app-list')).toContainText('Calculator');
  // The Admin Overview's links name a card, such as /company/security/#logo.
  await page.evaluate(()=>{location.hash='logo';});
  await expect(page.getByRole('heading',{name:'Branding'})).toBeVisible();
  await expect(page.locator('#logo')).toBeInViewport();
  // A section this company does not have shows the overview.
  await page.evaluate(()=>{location.hash='section=models';});
  await expect(page.getByRole('navigation',{name:'Security settings'})).toBeVisible();
});

test('the Security overview and a section fit a 375-pixel screen',async({page})=>{
  await sections(page,{width:375});
  // docs/editions.md: an extension may give the setup steps of a setup account. The open
  // page shows no step, even when the page data holds steps.
  await expect(page.locator('.security-steps, .security-setup-status')).toHaveCount(0);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  const row=page.locator('#security-row-sign-in');
  const name=await row.locator('.security-section-name').boundingBox(), state=await row.locator('.security-section-state').boundingBox();
  expect(state!.y).toBeGreaterThanOrEqual(name!.y+name!.height-1);
  await row.click();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await page.mouse.wheel(0,1500);
  const back=page.getByRole('button',{name:'← Back'});
  await expect(back).toBeInViewport();
  await back.click();
  await expect(page.locator('#security-row-sign-in')).toBeFocused();
});

test('each reason field shares one action row with exactly the submit button it is recorded with',async({page})=>{
  const retention={schema:1,revision:1,conversation_days:365,changed_at:null,changed_by:null,minimum_days:90,maximum_days:3650};
  // docs/editions.md: the reason fields of the open cards.
  for (const [hash,count] of [['#section=retention',1]] as const) {
    await page.unrouteAll();
    await sections(page,{hash,retention});
    await expect(page.locator('[name=reason]')).toHaveCount(count);
    const report=await page.locator('[name=reason]').evaluateAll(fields=>fields.map(field=>{
      const row=field.closest('.security-action-row'), form=field.closest('form');
      const buttons=[...(form?.querySelectorAll('button')||[])].filter(button=>button.type==='submit');
      return {inRow:buttons.map(button=>row?.contains(button)),describedBy:buttons[0]?.getAttribute('aria-describedby')===field.id,
        label:row?.querySelector(`label[for="${field.id}"]`)?.textContent,last:form?.lastElementChild===row};
    }));
    // docs/editions.md: an extension may add its note to the label.
    for (const item of report) expect(item).toEqual({inRow:[true],describedBy:true,
      label:expect.stringMatching(/^Reason for this change/),last:true});
  }
});

const kept={schema:1,revision:1,conversation_days:365,changed_at:null,changed_by:null,minimum_days:90,maximum_days:3650};
const ceiling={revision:1,allowed_models:null,allowed_origins:null,can_manage:true,
  choices:[{key:'endpoint:lab',label:'Lab model'},{key:'endpoint:test',label:'Company provider'}]};

test('a retention save reports in the sticky section header, and an edited period holds Back',async({page})=>{
  await sections(page,{retention:kept});
  await page.route('https://security.test/company/retention/api/',route=>{
    if(route.request().method()!=='POST') return route.fallback();
    const body=route.request().postDataJSON() as {conversation_days:number};
    return route.fulfill({json:{...kept,revision:2,conversation_days:body.conversation_days}});
  });
  await page.locator('#security-row-retention').click();
  const head=page.locator('.security-section-head'), bar=page.locator('#security-unsaved');
  await page.getByLabel('Days to keep conversations').fill('730');
  await page.getByRole('button',{name:'← Back'}).click();
  await expect(bar).toBeVisible();
  await bar.getByRole('button',{name:'Keep editing'}).click();
  await page.locator('#retention-period-reason').fill('Two-year policy');
  await page.getByRole('button',{name:'Save period'}).click();
  await expect(head.getByRole('status')).toHaveText('Retention period saved.');
  await expect(page.locator('#retention').getByRole('status')).toHaveCount(0);
  await expect(page.getByLabel('Days to keep conversations')).toHaveValue('730');
  await expect(page.locator('#retention-period-reason')).toHaveValue('');
  // A refused save reports there too.
  await page.route('https://security.test/company/retention/api/',route=>route.request().method()==='POST'
    ?route.fulfill({status:400,json:{error:'The period is outside your plan.'}}):route.fallback());
  await page.getByLabel('Days to keep conversations').fill('400');
  await page.locator('#retention-period-reason').fill('Try');
  await page.getByRole('button',{name:'Save period'}).click();
  await expect(head.getByRole('alert')).toHaveText('The period is outside your plan.');
  await expect(head.getByRole('status')).toHaveCount(0);
  // The saved form is clean again; the refused one still holds Back.
  await page.getByRole('button',{name:'← Back'}).click();
  await expect(bar).toBeVisible();
  await bar.getByRole('button',{name:'Discard changes'}).click();
  await expect(page.locator('#security-row-retention')).toBeFocused();
});

test('a model access save reports in the sticky section header, and an edit holds Back until it is saved',async({page})=>{
  await sections(page,{json:{...full,model_access:true},ceiling});
  await page.locator('#security-row-models').click();
  const panel=page.getByRole('region',{name:'Model access restrictions'});
  const head=page.locator('.security-section-head'), bar=page.locator('#security-unsaved');
  // Opening the section draws the saved policy; nothing is unsaved yet.
  await expect(panel.getByLabel('Restrict allowed models')).toBeVisible();
  await page.getByRole('button',{name:'← Back'}).click();
  await expect(bar).toHaveCount(0);
  await page.locator('#security-row-models').click();
  await panel.getByLabel('Restrict allowed models').check();
  await panel.getByLabel('Company provider',{exact:true}).uncheck();
  await page.getByRole('button',{name:'← Back'}).click();
  await expect(bar).toContainText('You have unsaved changes');
  await bar.getByRole('button',{name:'Keep editing'}).click();
  await expect(panel.getByLabel('Company provider',{exact:true})).not.toBeChecked();
  // Undoing the edit by hand is not an unsaved change.
  await panel.getByLabel('Restrict allowed models').uncheck();
  await page.keyboard.press('Escape');
  await expect(bar).toHaveCount(0);
  await expect(page.locator('#security-row-models')).toBeFocused();
  // A saved edit becomes the new baseline.
  await page.unrouteAll();
  await sections(page,{json:{...full,model_access:true},hash:'#section=models',ceiling:{...ceiling,allowed_origins:['https://api.openai.com']}});
  await panel.getByLabel('Approved provider origins').fill('https://api.anthropic.com');
  await panel.getByRole('button',{name:'Save model restrictions',exact:true}).click();
  await expect(head.getByRole('status')).toHaveText('Model restrictions saved. Takes effect within a few minutes.');
  await expect(panel.getByRole('status')).toHaveCount(0);
  await page.getByRole('button',{name:'← Back'}).click();
  await expect(bar).toHaveCount(0);
  await expect(page.locator('#security-row-models')).toBeVisible();
});

test('a profile with approval-only writes can be left without an unsaved-change warning',async({page})=>{
  const data=controlsFixture();
  const json={...snapshot,security_profiles:{...data,
    fields:[...data.fields,{key:'connector_writes',label:'Connector writes',value:'approval'}],
    values:{...data.values,connector_writes:'approval'}}};
  await sections(page,{hash:'#section=regulated',json,actions:{'security-settings-preview':{security_preview:{token:'preview-token',
    name:'Company security settings',version:1,settings_only:true,changes:[]}}}});
  const back=page.getByRole('button',{name:'← Back',exact:true});
  // The controls start open where the server offers no presets, as in the open edition.
  const openControls=async()=>{if(!await page.locator('#security-controls').evaluate((details:HTMLDetailsElement)=>details.open))
    await page.locator('#security-controls > summary').click();};
  await back.click();
  await expect(page.getByRole('navigation',{name:'Security settings'})).toBeVisible();
  await expect(page.locator('#security-unsaved')).toHaveCount(0);
  await page.locator('#security-row-regulated').click();
  await openControls();
  await page.locator('#security-controls select').selectOption('off');
  await back.click();
  await expect(page.locator('#security-unsaved')).toContainText('You have unsaved changes');
  await page.getByRole('button',{name:'Discard changes',exact:true}).click();
  await page.locator('#security-row-regulated').click();
  await openControls();
  await page.getByRole('button',{name:'Review settings changes',exact:true}).click();
  await expect(page.getByRole('region',{name:'Review security changes'})).toBeVisible();
  await back.click();
  await page.getByRole('button',{name:'Discard changes',exact:true}).click();
  await page.locator('#security-row-regulated').click();
  await expect(page.getByRole('region',{name:'Review security changes'})).toHaveCount(0);
  await back.click();
  await expect(page.getByRole('navigation',{name:'Security settings'})).toBeVisible();
  // docs/editions.md 2c: the card sets each control and saves it with a reason.
  await page.unrouteAll();
  const review=page.getByRole('region',{name:'Review security changes'});
  const actions:string[]=[];
  const controls=controlsFixture();
  const open={...snapshot,extensions:{offered:{}},security_profiles:{...controls,
    runtime:{...controls.runtime,in_force:'in force',computers:[{member:'Ada',state:'awake',status:'waiting',scheduled_for:null}]}},
    read_only_connectors:[{label:'Docs',revision:2,attested:false}]};
  await sections(page,{hash:'#section=regulated',json:open,actions:{'security-settings-preview':{security_preview:{token:'normal-token',
    name:'Company security settings',version:1,settings_only:true,changes:[{key:'browser',label:'Browser in agent turns',before:true,after:false}]}},
    'security-profile-apply':{snapshot:open,notice:'Settings saved.'}}});
  page.on('request',(request:any)=>{const action=new URL(request.url()).pathname.split('/').filter(Boolean).at(-1)!; if(request.method()==='POST') actions.push(action);});
  await expect(page.getByRole('heading',{name:'Company security settings',exact:true}).first()).toBeVisible();
  // The MCP read-only confirmation is open, so the control that requires it can be met.
  await expect(page.getByRole('button',{name:'Confirm read-only',exact:true})).toBeVisible();
  await page.getByRole('checkbox',{name:'Browser in agent turns'}).uncheck();
  await page.getByRole('button',{name:'Review settings changes'}).click();
  await review.getByLabel('Reason for this change',{exact:false}).fill('No browser');
  await review.getByRole('button',{name:'Save reviewed settings'}).click();
  await expect(page.getByText('Settings saved.',{exact:true})).toBeVisible();
  expect(actions).toEqual(['security-settings-preview','security-profile-apply']);
});

test('Security initializes a missing operations policy without enabling computer features',async({page})=>{
  let initialized=false;
  const current=()=>({...snapshot,
    operations_policy:{available:true,missing:!initialized,ready:initialized}});
  await page.route('https://security.test/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/company/security/api/')return route.fulfill({json:current()});
    if(path==='/company/security/api/operations-policy-initialize/'){
      expect(route.request().method()).toBe('POST');
      initialized=true;
      return route.fulfill({json:{notice:'Company operations policy initialized.',snapshot:current()}});
    }
    return route.fulfill({contentType:'text/html',body:'<input name="csrfmiddlewaretoken" value="csrf"><div id="security-react" data-api="/company/security/api/" hidden></div><div id="security-fallback">Native Security form</div>'});
  });
  await page.goto('https://security.test/company/security/#section=computers');
  await page.addScriptTag({content:script});
  await expect(page.locator('#operations-policy')).toContainText('stay off until you enable them');
  await page.screenshot({path:test.info().outputPath('operations-policy-missing.png'),fullPage:true});
  await page.getByRole('button',{name:'Initialize company operations policy'}).click();
  await expect(page.locator('#operations-policy')).toContainText('Ready');
  await expect(page.getByRole('button',{name:'Initialize company operations policy'})).toHaveCount(0);
  await page.screenshot({path:test.info().outputPath('operations-policy-ready.png'),fullPage:true});
});
