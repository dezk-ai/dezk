/* docs/editions.md: the Security page fixtures of security.spec.ts. The specs of an extension
 * package use them too, and import test and expect from this file. */
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {expect} from '@playwright/test';
import {offered as entries} from './app-shell';
export {test, expect} from '@playwright/test';

export const root=resolve(import.meta.dirname,'../../..');
const include=readFileSync(resolve(root,'tenancy/templates/tenancy/security_assets.html'),'utf8');
export const bundle=include.match(/chat-assets\/([^']+)/)![1];
export const script=readFileSync(resolve(root,'tenancy/static/tenancy/chat-assets',bundle),'utf8');
export const css=readFileSync(resolve(root,'tenancy/static/tenancy/home.css'),'utf8');
export const shell='<meta name="viewport" content="width=device-width, initial-scale=1"><input name="csrfmiddlewaretoken" value="csrf"><div id="security-react" data-api="/company/security/api/" hidden></div><div id="security-fallback">Native Security form</div>';
/** The slot entries that an extension's specs offer (app-shell.ts); the open specs offer none.
 * The snapshots hold this object itself, so the entries that an extension's harness adds later show in them. */
export function offered() {
  return {offered:entries};
}
export const snapshot={extensions:offered(),schema:1,organization:{name:'Bank',sign_in_policy:'password',sign_in_policy_label:'Passwords allowed'},
  roles:[{key:'member',label:'Member'}],logo_url:null,history:[]};
/** The open Security page with its sections filled. The specs of an extension have their own fixture of
 * their fields in the harness of their package. */
export const full={...snapshot,
  inbound_apps:{available:true,enabled:true,ready:true,apps:[{id:'a1',name:'Calculator',port:8080,member:'Ann',created_at:'2026-10-12T10:00:00Z'}]},
  history:[{when:'2026-10-12T10:00:00Z',who:'Sam',what:'Changed the logo'}]};

// The Security tab is an overview of sections; one section shows at a time.
export async function sections(page:any,{hash='',json=full as any,width=1280,actions={} as Record<string,any>,retention=null as any,ceiling=null as any}={}){
  await page.setViewportSize({width,height:720});
  await page.route('https://security.test/**',async (route:any)=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/company/security/api/') return route.fulfill({json});
    if(path==='/company/model-access') return ceiling?route.fulfill({json:ceiling}):route.fulfill({status:404,body:''});
    if(path==='/company/retention/api/') return retention?route.fulfill({json:retention}):route.fulfill({status:404,body:''});
    const action=path.match(/\/company\/security\/api\/([a-z-]+)\/$/)?.[1];
    if(action&&actions[action]) return route.fulfill({json:actions[action]});
    return route.fulfill({contentType:'text/html',body:shell});
  });
  await page.goto('https://security.test/company/security/'+hash);
  await page.addStyleTag({content:css});
  await page.addScriptTag({content:script});
  await expect(page.locator('#security-react')).toBeVisible();
}

/** The company controls card data of the open edition: two controls and the runtime status, without the parts
 * of an extension. */
export function controlsFixture() {
  return {available:true,revision:null as number|null,values:{browser:true,web_search:true,network_mode:'team-only'},
    fields:[{key:'browser',label:'Browser in agent turns',value:true},{key:'web_search',label:'Agents can search the web',value:true}],
    runtime:{status:'not verified',note:'Settings checks do not confirm that every computer has applied the change.',in_force:'off',computers:[]}};
}
