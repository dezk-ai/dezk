// docs/editions.md (amendment of 2026-11-26): first, so the extension registers its slot entries before a page reads a slot.
// The Security entry loads only the modules of the slots of this page.
import '@extensions/security';
import {CompanyControls, type ControlsData, type ReadOnlyConnector, type SecurityPreview} from './company-controls';
import {Card} from './security-card';
import {createRoot} from 'react-dom/client';
import {Fragment, useEffect, useRef, useState, type FormEvent, type MouseEvent, type ReactNode} from 'react';
import {Retention} from './retention';
import {SignInSessions} from './sign-in-sessions';
import {ModelAccess} from './model-access';
import {SectionFeedbackContext, type SectionFeedback} from './section-feedback';
import {stamp} from './time';
import {plural} from './text';
import {offerSlots, slotText, useSlot, type Offered} from './slots';

type Snapshot = {hidden_cards?: string[]; extensions?: {offered: Offered}; security_profiles?: ControlsData; schema: number;model_access?:boolean;
  read_only_connectors?: ReadOnlyConnector[]; organization: {name: string; sign_in_policy: string; sign_in_policy_label: string; authenticator_offered?: boolean};
  invitation_email_enabled: boolean;
  operations_policy?: {available: boolean; missing: boolean; ready: boolean};
  inbound_apps?: {available: boolean; enabled: boolean; ready: boolean;
    apps?: {id: string; name: string; port: number; member: string; created_at: string}[]};
  roles: {key: string; label: string}[];
  logo_url: string | null;
  history: {when: string; who: string; what: string}[]};
type OneTime = {kind: string; value: string} & Record<string, unknown>;
type Reply = {sign_in_again?: string; security_preview?: SecurityPreview; snapshot?: Snapshot; notice?: string; error?: string; preview?: Record<string, unknown>;
  one_time?: OneTime; redirect?: string; refused?: string[]} & Record<string, unknown>;
type Form = (action: string, children: ReactNode, className?: string) => ReactNode;

/* docs/editions.md: an extension adds sections, cards and overview lines through the Security slots. */
/** What a Security slot entry receives. `data` is the page snapshot; an entry reads its own fields of it. */
export type SecurityProps = {data: any; loading: boolean; csrf: string; form: Form;
  submit: (event: FormEvent<HTMLFormElement>, action: string) => void; status: (enabled: boolean) => ReactNode;
  /** The reply of the last `preview` action and the form that asked for it. */
  preview: {reply: Record<string, unknown>; body: FormData} | null; clearPreview: () => void;
  /** The review replies of the actions, by the reply field that an entry names in `reviews`. */
  reviews: Record<string, any>; clearReview: (field: string) => void;
  /** Whether the Model access section shows its cards. */
  models: boolean};
/** The data of a `security.section` entry: a section that an extension adds. The entry's order places it among the
 * open sections (OPEN_SECTIONS). */
export type SecuritySection = {key: string; title: string; cards: string[]; summary: (data: any) => string};
/** The data of a `security.card` entry: cards by card id (a card shows when its node is not empty), the places of its
 * cards, the anchors inside them, the reply fields that hold a review, and parts and texts of the open cards. */
export type SecurityCards = {cards?: (props: SecurityProps) => Record<string, ReactNode>;
  places?: Record<string, {section: string; before?: string}>; anchors?: Record<string, string>; reviews?: string[];
  policy?: (props: SecurityProps) => ReactNode;
  /** A part that takes the place of the authenticator choice of the Sign-in policy card, when it gives one. */
  authenticator?: (props: SecurityProps) => ReactNode;
  /** A part of the message of a value that shows once, between its kind and the value. */
  oneTime?: (value: Record<string, unknown>) => ReactNode;
  /** The actions whose form empties after it succeeds, and the actions that end the reply of `preview`. */
  resets?: string[]; ends?: string[];
  /** The actions whose success tells the Groups tab that the company policy changed. */
  policyChanges?: RegExp;
  controlsCard?: ControlsCard;
  operations?: {missing: string; ready: string; description: string}; controls?: ControlsParts;
  /** The head of the standalone page for a snapshot: a part in the place of the back link, and the eyebrow. */
  head?: (data: any) => {back: ReactNode; eyebrow: string} | null;
  /** The cards that a snapshot hides, as the server's `hidden_cards` does. */
  hides?: (data: any) => string[]};
/** The parts of the company controls that an extension gives. */
export type ControlsParts = {shown?: (key: string, values: Record<string, boolean | string | null>) => boolean;
  connectors?: (data: any) => ReadOnlyConnector[] | undefined; runtime?: (props: SecurityProps) => ReactNode;
  connectorAction?: (item: ReadOnlyConnector, props: SecurityProps) => ReactNode};
/** The head, the texts and the first part of the company controls card that an extension gives. While an entry gives
 * them, the controls start closed. */
export type ControlsCard = {title: string; intro: string; note: string; apply: (preview: SecurityPreview) => string;
  top: (props: ControlsPartProps) => ReactNode};
/** What the first part of the company controls card receives. */
export type ControlsPartProps = {data: ControlsData; loading: boolean; clearPreview: () => void;
  display: (value: boolean | string | null) => string; form: Form};
/** The data of a `security.overview` entry: the title and the overview line parts that an extension gives an open
 * section. An entry with `top` gives a part above the list of sections; `link` gives the address and the click handler
 * of a link to the card `anchor`. */
export type SecurityOverview = {section?: string; title?: string; summary?: (data: any) => string[];
  top?: (props: {data: any; link: OverviewLink}) => ReactNode;
  /** The name of the section in Go to, for an entry whose section the open page does not have. */
  goTo?: string};
export type OverviewLink = (anchor: string) => {href: string; onClick: (event: MouseEvent) => void};

const cardParts = () => useSlot('security.card').map(entry => ({id: entry.id, ...entry.data as SecurityCards}));
const overview = (section: string) => useSlot('security.overview').map(entry => entry.data as SecurityOverview)
  .filter(entry => entry.section === section);

// The server's logo bounds (tenancy/company_logo.py); it still checks every upload.
const LOGO_SIDE=1024, LOGO_BYTES=256*1024;

/** Scale an oversized PNG or JPEG down to the server's bounds before upload.
 * The server does not re-encode, so a photo-sized logo was simply refused
 * (2026-09-28). A file already within bounds, or one the browser cannot
 * decode, is sent unchanged for the server to judge. */
export async function fittedLogo(file: File): Promise<File> {
  if (!['image/png','image/jpeg'].includes(file.type)) return file;
  let image: ImageBitmap;
  try {image=await createImageBitmap(file);} catch {return file;}
  try {
    if (image.width<=LOGO_SIDE && image.height<=LOGO_SIDE && file.size<=LOGO_BYTES) return file;
    for (let side=LOGO_SIDE; side>=128; side=Math.floor(side*0.75)) {
      const scale=Math.min(1, side/Math.max(image.width,image.height));
      const canvas=document.createElement('canvas');
      canvas.width=Math.max(16,Math.round(image.width*scale));
      canvas.height=Math.max(16,Math.round(image.height*scale));
      canvas.getContext('2d')!.drawImage(image,0,0,canvas.width,canvas.height);
      const blob=await new Promise<Blob | null>(done=>canvas.toBlob(done,file.type,0.9));
      if (blob && blob.size<=LOGO_BYTES) return new File([blob],file.name,{type:file.type});
    }
    return file;
  } finally {image.close();}
}

/* The Security tab is an overview of focused sections. Every card keeps its id
 * and behaviour; a section shows only its own cards. A section is shown only when
 * one of its cards is available. The route selects a view and grants nothing. */
type SectionKey=string;
type Section={key: SectionKey; title: string; cards: string[]; order: number};
const OPEN_SECTIONS: Section[]=[
  {key:'sign-in',title:'Sign-in and people',cards:['sign-in-policy','sign-in-sessions','invite'],order:30},
  {key:'computers',title:'Operations policy',cards:['operations-policy'],order:40},
  {key:'apps',title:'Shared apps',cards:['inbound-apps'],order:50},
  {key:'regulated',title:'Company security settings',cards:['regulated-profile'],order:60},
  {key:'models',title:'Model access',cards:['model-access'],order:70},
  {key:'retention',title:'Retention and history',cards:['retention','history'],order:80},
  {key:'branding',title:'Branding',cards:['logo'],order:100},
];

/** The sections of the offered entries and the open sections, in order, each with its cards in order. The standalone
 * page records the offer with its first snapshot, so read this after that. */
function sections(): Section[] {
  const list=[...OPEN_SECTIONS,...useSlot('security.section').map(entry=>({...entry.data as SecuritySection,order:entry.order??0}))]
    .map(item=>({...item,cards:[...item.cards]})).sort((a,b)=>a.order-b.order);
  for (const part of cardParts()) for (const [card,place] of Object.entries(part.places||{})) {
    const section=list.find(item=>item.key===place.section);
    const at=section&&place.before?section.cards.indexOf(place.before):-1;
    section?.cards.splice(at<0?section.cards.length:at,0,card);
  }
  return list;
}

/** Anchors inside a card that a link may name, such as /company/security/#retention-current. */
function inner(): Record<string, string> {
  return Object.assign({'inbound-app-list':'inbound-apps','security-controls':'regulated-profile','retention-current':'retention'},
    ...cardParts().map(part=>part.anchors||{}));
}

function sectionOf(anchor: string): SectionKey | null {
  const card=inner()[anchor]||anchor;
  return sections().find(item=>item.cards.includes(card))?.key||null;
}

/** The section and card the address names. The drawer keeps `section=` among its
 * hash values; the standalone page also accepts `?section=` and a bare card anchor. */
function linked(embedded: boolean): {section: SectionKey | null; card: string | null} {
  const values=new URLSearchParams(location.hash.replace(/^#/,''));
  const given=values.get('section')||(embedded?null:new URLSearchParams(location.search).get('section'));
  if (given&&sections().some(item=>item.key===given)) return {section:given,card:null};
  const anchor=location.hash.replace(/^#/,'');
  if (!embedded&&/^[a-z-]+$/.test(anchor)&&sectionOf(anchor)) return {section:sectionOf(anchor),card:anchor};
  return {section:null,card:null};
}

function sectionHref(section: SectionKey | null, embedded: boolean) {
  const values=new URLSearchParams(embedded?location.hash.replace(/^#/,''):'');
  if (section) values.set('section',section); else values.delete('section');
  const query=new URLSearchParams(location.search);
  if (!embedded) query.delete('section');
  const search=query.toString(), hash=values.toString();
  return location.pathname+(search?`?${search}`:'')+(hash?`#${hash}`:'');
}

/** The title of a section: an offered overview entry may give it. */
const sectionTitle=(item: {key: SectionKey; title: string})=>
  overview(item.key).find(entry=>entry.title)?.title||item.title;

/** The saved model ceiling the Model access card reads from /company/model-access. */
type ModelCeiling={allowed_models: string[] | null; allowed_origins: string[] | null; choices: {key: string}[]};

function ceilingSummary(policy: ModelCeiling | null): string {
  if (!policy) return '';
  const models=policy.allowed_models===null?'All models allowed'
    :!policy.allowed_models.length?'No models allowed'
    :`${policy.allowed_models.length} of ${plural(policy.choices.length,'model')} allowed`;
  const origins=policy.allowed_origins===null?'any provider':plural(policy.allowed_origins.length,'approved provider');
  return `${models} · ${origins}`;
}

/** One line of current state for a section's overview row, from the same snapshot. */
function summary(key: SectionKey, data: Snapshot, ceiling: ModelCeiling | null=null): string {
  // docs/editions.md: the offered overview entries give the parts of their feature groups.
  const parts=overview(key).flatMap(entry=>entry.summary?.(data)||[]).filter(Boolean);
  const added=useSlot('security.section').find(entry=>entry.id===key);
  if (added) return (added.data as SecuritySection).summary(data);
  // docs/editions.md: an extension's `security.section` entry names more of this section; the open edition names only its sign-in policy.
  if (key==='sign-in') return [data.organization.sign_in_policy_label,...parts].join(' · ');
  if (key==='computers') {
    // docs/editions.md: an extension adds its parts to the computers section; the open edition has only the policy.
    return parts.join(' · ')||(data.operations_policy?.ready?'Operations policy saved':'Operations policy not initialized');
  }
  if (key==='apps') {
    // docs/editions.md: an offered overview entry of this section gives its whole line.
    if (parts.length) return parts.join(' · ');
    return `${data.inbound_apps?.enabled?'On':'Off'} · ${plural((data.inbound_apps?.apps||[]).length,'shared app')}`;
  }
  if (key==='regulated') {
    if (parts.length) return parts.join(' · ');
    return data.security_profiles?.available?data.security_profiles.revision===null?'Default settings':'Settings saved':'';
  }
  if (key==='models') return ceilingSummary(ceiling);
  if (key==='retention') return [...parts,plural(data.history.length,'recent change')].join(' · ');
  return data.logo_url?'Logo set':'No logo';
}

type Field=HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;
const fields=(form: HTMLFormElement)=>[...form.elements].filter((element): element is Field=>
  (element instanceof HTMLInputElement||element instanceof HTMLSelectElement||element instanceof HTMLTextAreaElement)
  &&!!element.name&&element.type!=='hidden');
const checkable=(element: Field): element is HTMLInputElement=>element instanceof HTMLInputElement&&(element.type==='checkbox'||element.type==='radio');
const values=(form: HTMLFormElement)=>JSON.stringify(fields(form).map(element=>checkable(element)?element.checked
  :element instanceof HTMLSelectElement?element.selectedIndex:element.value));

/** Whether a form differs from the values it was drawn or last saved with. Unnamed
 * controls (a provider choice, a scope) only change which fields are shown. */
function edited(form: HTMLFormElement, saved: WeakMap<HTMLFormElement, string>) {
  const baseline=saved.get(form);
  if (baseline!==undefined) return values(form)!==baseline;
  return fields(form).some(element=>{
    if (checkable(element)) return element.checked!==element.defaultChecked;
    if (element instanceof HTMLSelectElement) {
      const initial=[...element.options].findIndex(option=>option.defaultSelected);
      return element.selectedIndex!==(initial<0?0:initial);
    }
    if (element instanceof HTMLInputElement&&element.type==='file') return !!element.value;
    return element.value!==element.defaultValue;
  });
}

function Security({api,csrf,initialNotice,initialError,onReady,embedded=false}: {api: string; csrf: string;
  initialNotice: string; initialError: string; onReady: () => void; embedded?: boolean}) {
  const [data,setData]=useState<Snapshot | null>(null);
  const [reviews,setReviews]=useState<Record<string, any>>({});
  const [securityPreview,setSecurityPreview]=useState<SecurityPreview | null>(null);
  const [notice,setNotice]=useState(initialNotice);
  const [error,setError]=useState(initialError);
  const [inviteResult,setInviteResult]=useState<{notice?: string; error?: string} | null>(null);
  const [oneTime,setOneTime]=useState<OneTime | null>(null);
  const [preview,setPreview]=useState<SecurityProps['preview']>(null);
  const [loading,setLoading]=useState(false);
  useEffect(()=>{let live=true; fetch(api,{credentials:'same-origin',cache:'no-store'}).then(async response=>{
    if (response.redirected) {window.location.assign(response.url); return;}
    if (!response.ok) throw new Error('Security settings could not be loaded. Reload to use the standard page.');
    const snapshot=await response.json() as Snapshot;
    if (!live) return;
    if (!embedded) {
      // docs/editions.md: the page without the bootstrap shell records the offered slot entries of its first
      // snapshot, and then reads the section and the card that the address names again.
      offerSlots(snapshot.extensions?.offered);
      const target=linked(false);
      cardTarget.current=target.card; setSection(target.section);
    }
    setData(snapshot); onReady();
  }).catch(cause=>{if(live)setError(String(cause.message||cause));});
    return ()=>{live=false;};},[api,onReady,embedded]);
  const [section,setSection]=useState<SectionKey | null>(()=>linked(embedded).section);
  // The overview's Model access state; 'missing' when the server offers no ceiling here.
  const [ceiling,setCeiling]=useState<ModelCeiling | 'missing' | null>(null);
  const ceilingWanted=!!data?.model_access&&!cardParts().some(part=>part.hides?.(data).includes('model-access'));
  useEffect(()=>{
    if (!ceilingWanted||section) return;
    let live=true;
    fetch('/company/model-access',{credentials:'same-origin',headers:{Accept:'application/json'}}).then(async response=>{
      if (response.status===404) {if (live) setCeiling('missing'); return;}
      if (!response.ok||response.redirected) return;
      const value=await response.json();
      if (live&&Array.isArray(value.choices)) setCeiling(value);
    }).catch(()=>{});
    return ()=>{live=false;};
  },[ceilingWanted,section]);
  const [leaving,setLeaving]=useState<{to: SectionKey | null; card: string | null; history: boolean} | null>(null);
  const [dirty,setDirty]=useState(false);
  const current=useRef(section), unsaved=useRef(false);
  current.current=section;
  const cardTarget=useRef<string | null>(linked(embedded).card);
  const focusTarget=useRef<'heading' | SectionKey | null>(null);
  const view=useRef<HTMLDivElement>(null), heading=useRef<HTMLHeadingElement>(null), keepButton=useRef<HTMLButtonElement>(null);
  const saved=useRef(new WeakMap<HTMLFormElement, string>()), settled=useRef<HTMLFormElement[]>([]);
  function mark(value: boolean) {unsaved.current=value; setDirty(value);}
  function recheck() {mark([...(view.current?.querySelectorAll('form')||[])].some(form=>edited(form,saved.current)));}
  // A move reads the forms itself, since a change's deferred check may not have run yet.
  // Discarding skips it once, as the forms still hold the discarded values.
  const discarding=useRef(false);
  function pending() {if (discarding.current) return false; recheck(); return unsaved.current || !!securityPreview || Object.keys(reviews).length>0;}
  // A change re-renders controlled fields (Model access) before the check reads them.
  const recheckSoon=()=>setTimeout(recheck);
  // Cards that save on their own endpoints report here; every member is stable.
  const [sectionFeedback]=useState<SectionFeedback>(()=>({
    notify:(kind,text)=>{setOneTime(null); setNotice(kind==='ok'?text:''); setError(kind==='error'?text:'');},
    clear:()=>{setNotice(''); setError(''); setOneTime(null);},
    baseline:form=>{saved.current.set(form,values(form)); recheck();},
  }));
  /** Show a section, or the overview with null. A move the history already made
   * (Back, a typed or linked hash) is not pushed again. */
  function show(to: SectionKey | null, card: string | null, fromHistory: boolean) {
    const from=current.current;
    mark(false); setLeaving(null); setSecurityPreview(null); setReviews({}); discarding.current=false; current.current=to;
    if (!fromHistory) history.pushState(to?{securitySection:to,securityFrom:from??'overview'}:null,'',sectionHref(to,embedded));
    cardTarget.current=card; focusTarget.current=to?'heading':from;
    setSection(to);
  }
  function go(to: SectionKey, card: string | null=null) {
    if (to===current.current&&!card) return;
    if (pending()) {setLeaving({to,card,history:false}); return;}
    show(to,card,false);
  }
  function back() {
    if (pending()) {setLeaving({to:null,card:null,history:false}); return;}
    // The entry this view pushed from the overview is undone, so browser Forward reopens it.
    const state=history.state as {securitySection?: string; securityFrom?: string} | null;
    if (state?.securitySection===current.current&&state?.securityFrom==='overview') history.back();
    else show(null,null,false);
  }
  function discard() {
    const target=leaving; if (!target) return;
    mark(false); setLeaving(null); discarding.current=true;
    if (target.to===null&&!target.history) back();
    else show(target.to,target.card,target.history);
  }
  function keep() {
    const target=leaving; setLeaving(null);
    if (target?.history) history.pushState({securitySection:current.current,securityFrom:'overview'},'',sectionHref(current.current,embedded));
    heading.current?.focus();
  }
  useEffect(()=>{
    const moved=()=>{
      const target=linked(embedded);
      if (target.section===current.current&&!target.card) {setLeaving(null); return;}
      if (pending()) {setLeaving({to:target.section,card:target.card,history:true}); return;}
      show(target.section,target.card,true);
    };
    // Admin's Overview links ("Change logo →") name a card in this tab.
    const named=(event: Event)=>{
      const card=String((event as CustomEvent).detail||''), to=sectionOf(card);
      if (to) go(to,card);
    };
    window.addEventListener('popstate',moved); window.addEventListener('hashchange',moved);
    window.addEventListener('security-open-card',named);
    return ()=>{window.removeEventListener('popstate',moved); window.removeEventListener('hashchange',moved);
      window.removeEventListener('security-open-card',named);};
  });
  useEffect(()=>{
    if (!dirty) return;
    const warn=(event: BeforeUnloadEvent)=>{event.preventDefault(); event.returnValue='';};
    window.addEventListener('beforeunload',warn);
    return ()=>window.removeEventListener('beforeunload',warn);
  },[dirty]);
  useEffect(()=>{if (leaving) keepButton.current?.focus();},[leaving]);
  // In the Admin drawer the section header sticks below the drawer's own header and tabs,
  // and a linked card scrolls clear of all three.
  useEffect(()=>{
    const wrapper=view.current, head=wrapper?.querySelector<HTMLElement>('.security-section-head');
    if (!wrapper||!head) return;
    const settings=wrapper.closest<HTMLElement>('#settings');
    const above=settings?[...settings.querySelectorAll<HTMLElement>(':scope > .drawer-head, :scope > .tabs')]:[];
    const measure=()=>{
      const baseTop=settings?settings.getBoundingClientRect().top:0;
      const stickyTop=above.length?Math.max(0,...above.map(item=>item.getBoundingClientRect().bottom-baseTop)):0;
      wrapper.style.setProperty('--security-sticky-top',`${Math.round(stickyTop)}px`);
      wrapper.style.setProperty('--security-head-height',`${Math.round(head.getBoundingClientRect().height)}px`);
    };
    measure();
    const observer=new ResizeObserver(measure);
    for (const item of [head,...above]) observer.observe(item);
    return ()=>observer.disconnect();
  },[section,data]);
  // A saved form's values become its new baseline once the reply has been drawn.
  useEffect(()=>{
    if (!settled.current.length) return;
    for (const form of settled.current.splice(0)) if (form.isConnected) saved.current.set(form,values(form));
    recheck();
  });
  useEffect(()=>{
    if (!data) return;
    const target=focusTarget.current, card=cardTarget.current;
    focusTarget.current=null; cardTarget.current=null;
    if (section) {
      if (target==='heading') heading.current?.focus({preventScroll:true});
      const anchor=card&&document.getElementById(card);
      if (anchor) anchor.scrollIntoView({block:'start'});
      // An overview scrolled past the section's place starts the section at its header.
      else if (target==='heading'&&view.current&&view.current.getBoundingClientRect().top<0) view.current.scrollIntoView({block:'start'});
    } else if (target) document.getElementById(`security-row-${target}`)?.focus();
  },[section,data]);
  function submit(event: FormEvent<HTMLFormElement>, action: string) {
    event.preventDefault(); if (loading) return;
    const formElement=event.currentTarget;
    const body=new FormData(formElement);
    void send(action, body, formElement);
  }
  async function send(action: string, body: FormData, formElement: HTMLFormElement | null) {
    setLoading(true); setError(''); setNotice(''); setOneTime(null);
    if (action==='invite') setInviteResult(null);
    try {
      const logo=body.get('logo');
      if (action==='logo' && logo instanceof File && logo.size) body.set('logo',await fittedLogo(logo));
      const response=await fetch(`${api}${action}/`,{method:'POST',credentials:'same-origin',cache:'no-store',
        headers:{'X-CSRFToken':csrf},body});
      if (response.redirected) {window.location.assign(response.url); return;}
      if (response.status===413) throw new Error('The file is too large to upload.');
      if (!(response.headers.get('Content-Type')||'').includes('application/json'))
        // Only a refused session means the sign-in ended; a proxy's own page
        // (a firewall block on the upload, 2026-09-28) does not.
        throw new Error(response.status===401
          ?'Your sign-in has ended. Reload and sign in again.'
          :`The request was blocked before it reached the server. A firewall or proxy in front of the site may be refusing it.`);
      const result=await response.json() as Reply;
      // An offered card entry names the reply fields that hold its review.
      const reviewed=cardParts().flatMap(part=>part.reviews||[]).filter(field=>result[field]);
      if (response.ok && reviewed.length) setReviews(current=>({...current,...Object.fromEntries(reviewed.map(field=>[field,result[field]]))}));
      if (response.ok && result.snapshot) setReviews({});
      if (response.ok && result.security_preview) setSecurityPreview(result.security_preview);
      if (response.ok && result.snapshot) setSecurityPreview(null);
      // CASA 2.4.1: a sign-in policy change needs a recent sign-in; the page signs in again, then the change is repeated.
      const again=result.sign_in_again;
      if (!response.ok && typeof again==='string' && again.startsWith('/') && !again.startsWith('//')) {window.location.assign(again); return;}
      if (!response.ok) throw new Error(result.error||'The change was refused.');
      if (result.redirect) {window.location.assign(result.redirect); return;}
      if (result.snapshot) setData(result.snapshot);
      if (cardParts().some(part=>part.policyChanges?.test(action))) window.dispatchEvent(new CustomEvent('company-policy-changed'));
      if (action==='invite') setInviteResult({notice:result.notice,error:result.error});
      else if (result.notice) setNotice(result.notice);
      if (result.one_time) setOneTime(result.one_time);
      if (result.preview) setPreview({reply:result.preview,body});
      if (cardParts().some(part=>part.ends?.includes(action))) setPreview(null);
      if (action==='invite' && result.refused?.length && formElement) {
        const input=formElement.elements.namedItem('email');
        if (input instanceof HTMLInputElement) input.value=result.refused.join(', ');
      } else if (formElement && (action==='logo' || action==='invite' || cardParts().some(part=>part.resets?.includes(action))))
        formElement.reset();
      if (formElement && !action.endsWith('-preview')) settled.current.push(formElement);
    } catch (cause) {
      const message=cause instanceof Error ? cause.message : 'The change could not be saved.';
      if (action==='invite') setInviteResult({error:message}); else setError(message);
    }
    finally {setLoading(false);}
  }
  const form=(action:string, children:ReactNode, className='security-row-form')=><form method="post"
    className={className} onSubmit={event=>submit(event,action)}>{children}</form>;
  if (!data) return <p role="status">Loading security settings… {error}</p>;
  // docs/editions.md: an offered card entry gives the extension's text of the operations policy card.
  const parts=cardParts();
  const extensionPolicy=parts.find(part=>part.operations)?.operations;
  const controls=parts.flatMap(part=>part.controls?[part.controls]:[]);
  const controlStatus=(enabled:boolean)=><p className="security-status"><span className={`pill ${enabled?'ok':'neutral'}`}>
    {enabled?'On':'Off'}</span></p>;
  const props: SecurityProps={data,loading,csrf,form,submit,status:controlStatus,preview,clearPreview:()=>setPreview(null),reviews,
    clearReview:field=>setReviews(current=>{const next={...current}; delete next[field]; return next;}),models:ceilingWanted&&ceiling!=='missing'};
  const cards: Record<string, ReactNode>={
    'invite': <Card id="invite" title="Invite people" description={data.invitation_email_enabled
      ? slotText('security.invite-email', 'Send one-time invitations by email to up to 20 colleagues. Separate addresses with spaces or commas.')
      : 'Create a one-time link for a colleague. You send it to them yourself.'}>
      {form('invite',<><label>Work email{data.invitation_email_enabled?' addresses':''} <input name="email" type={data.invitation_email_enabled?'text':'email'} required/></label><label>Role <select name="role">
        {data.roles.map(role=><option key={role.key} value={role.key}>{role.label}</option>)}</select></label>
        <button disabled={loading}>{loading?'Sending…':data.invitation_email_enabled?'Email invitation':'Create invitation link'}</button></>)}
      {inviteResult?.notice&&<p className="security-message ok" role="status">{inviteResult.notice}</p>}
      {inviteResult?.error&&<p className="security-message error" role="alert">{inviteResult.error}</p>}
    </Card>,
    'sign-in-policy': <Card id="sign-in-policy" title="Sign-in policy" description={slotText('security.sign-in-policy', 'Choose whether members also enter a code from an authenticator app.')}>
      <p className="security-status"><span className="pill neutral">Current</span> {data.organization.sign_in_policy_label}</p>
      {parts.map(part=>part.policy&&<Fragment key={part.id}>{part.policy(props)}</Fragment>)}
      {/* docs/editions.md: an extension may give a part in the place of the authenticator choice. */}
      {parts.map(part=>part.authenticator?.(props)).find(Boolean)
        ??(data.organization.sign_in_policy==='password_totp'
        ?form('authenticator-off',<><p className="muted">Every member enters a code from an authenticator app after their password.</p>
          <button disabled={loading}>Stop requiring an authenticator app</button></>)
        :data.organization.sign_in_policy==='password_allowed'&&data.organization.authenticator_offered&&form('authenticator-on',<><p className="muted">{slotText('sign-in.authenticator-on', 'Every member will enter a code from an authenticator app after their password. Each member sets up the app at their next sign-in.')}</p>
          <button disabled={loading}>Require an authenticator app</button></>))}
    </Card>,
    'regulated-profile': data.security_profiles?.available&&<CompanyControls key={data.security_profiles.revision ?? 'initial'} data={data.security_profiles}
      connectors={controls.map(part=>part.connectors?.(data)).find(Boolean) || data.read_only_connectors || []} preview={securityPreview} clearPreview={()=>setSecurityPreview(null)} loading={loading} form={form}
      shown={(key,values)=>controls.every(part=>part.shown?.(key,values)??true)} runtime={controls.map(part=>part.runtime?.(props)).find(Boolean)}
      connectorAction={item=>controls.map(part=>part.connectorAction?.(item,props)).find(Boolean)}/>,
    'operations-policy': (data.operations_policy?.available&&<Card id="operations-policy" title="Company operations policy"
      description={extensionPolicy?.description??'Set up the company policy that inbound apps need.'}>
      <p className="security-status"><span className={`pill ${data.operations_policy.ready?'ok':'neutral'}`}>{data.operations_policy.ready?'Ready':data.operations_policy.missing?'Not initialized':'Needs attention'}</span></p>
      {data.operations_policy.missing?<>
        <p className="muted">{extensionPolicy?.missing??'Initialize the standard company policy. Inbound apps stay off until you enable them.'} Group permissions and member approvals still apply.</p>
        {form('operations-policy-initialize',<button disabled={loading}>Initialize company operations policy</button>)}
      </>:data.operations_policy.ready?<p className="muted">{extensionPolicy?.ready??'The company operations policy is saved. Turn on inbound apps in Shared apps.'}</p>
        :<p className="muted">The saved policy cannot be used by these controls. Ask whoever runs Dezk for your company to review it. Initialization does not replace an existing policy.</p>}
    </Card>),
    'inbound-apps': data.inbound_apps?.available&&<InboundAppsCard {...props}/>,
    'logo': <Card id="logo" title="Company logo" description="Shown to members in the workspace header at 24 pixels high. Recommended: a wide PNG with a transparent background, about 480 × 96 pixels. PNG or JPEG; a larger image is scaled down to 1024 pixels and 256 KB before upload.">
      {data.logo_url&&<div className="logo-current"><img src={data.logo_url} alt={`${data.organization.name} logo`} className="company-logo-preview"/>
        {form('logo-remove',<button className="secondary danger" disabled={loading}>Remove logo</button>,'security-inline')}</div>}
      {form('logo',<><label>Image file <input name="logo" type="file" accept="image/png,image/jpeg" required/></label>
        <button disabled={loading}>{data.logo_url?'Replace':'Upload'} logo</button></>)}
    </Card>,
    'retention': <Retention csrf={csrf}/>,
    'sign-in-sessions': <SignInSessions csrf={csrf}/>,
    'history': <Card id="history" title="History" description="Recent changes to identity and sign-in settings.">
      {data.history.length?<ul className="security-history">{data.history.map((row,index)=><li key={`${row.when}-${index}`}>
        <time>{stamp(new Date(row.when))}</time><span>{row.what}</span><span className="muted">{row.who}</span></li>)}</ul>
        :<p className="security-empty">No changes yet.</p>}
    </Card>,
  };
  if (props.models) cards['model-access']=<ModelAccess csrf={csrf}/>;
  // docs/editions.md: the offered card entries add their cards; an empty node adds none.
  for (const part of parts) for (const [card,node] of Object.entries(part.cards?.(props)||{})) if (node) cards[card]=node;
  // docs/editions.md: the server names the cards of the feature groups that this edition does not offer; an offered card
  // entry may hide cards for a snapshot.
  for (const card of [...data.hidden_cards||[],...parts.flatMap(part=>part.hides?.(data)||[])]) delete cards[card];
  const visible=sections().filter(item=>item.cards.some(card=>cards[card]));
  const open=visible.find(item=>item.key===section)||null;
  const feedback=<>
    {notice&&<p className="security-message ok" role="status">{notice}</p>}
    {error&&<p className="security-message error" role="alert">{error}</p>}
    {oneTime&&<div className="security-message ok" role="status"><strong>Shown once: {oneTime.kind}</strong>
      {parts.map(part=>part.oneTime&&<Fragment key={part.id}>{part.oneTime(oneTime)}</Fragment>)}<p><code className="security-code">{oneTime.value}</code></p></div>}
  </>;
  const follow=(to: SectionKey, card: string | null=null)=>(event: MouseEvent)=>{
    if (event.button!==0||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey) return;
    event.preventDefault(); go(to,card);
  };
  // A link of an extension's overview part to a card: it opens the section of the card, or Sign-in and people.
  const link: OverviewLink=anchor=>{const to=sectionOf(anchor)||'sign-in'; return {href:sectionHref(to,embedded),onClick:follow(to,anchor)};};
  const Page=embedded?'div':'main';
  const head=parts.map(part=>part.head?.(data)).find(Boolean);
  return <Page className={embedded?'security-page security-embedded':'security-page'}>
    {!embedded&&<><header className="security-header">{head?head.back:<a className="security-back" href="/">← Back to your workspace</a>}
      <form method="post" action="/accounts/logout/"><input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>
        <button type="submit" className="secondary">Sign out</button></form></header>
    <div className="security-title">{data.logo_url&&<img src={data.logo_url} alt="" className="security-title-logo"/>}
      <div><p className="eyebrow">{head?head.eyebrow:'SECURITY SETTINGS'}</p>
        <h1>{data.organization.name}</h1></div></div></>}
    {open?<div className="security-section" ref={view} onInput={recheckSoon} onChange={recheckSoon} onReset={recheckSoon}
        onKeyDown={event=>{
          if (event.key!=='Escape'||event.defaultPrevented||document.querySelector('dialog[open]')) return;
          if ((event.target as Element).closest?.('details[open]')) return;
          event.preventDefault(); event.stopPropagation(); back();
        }}>
      <div className="security-section-head">
        <div className="security-section-bar">
          <button type="button" className="secondary security-section-back" onClick={()=>back()}>← Back</button>
          <h2 id="security-section-title" ref={heading} tabIndex={-1}>{sectionTitle(open)}</h2>
        </div>
        {leaving&&<div className="security-unsaved" role="alert" id="security-unsaved">
          <span>You have unsaved changes</span>
          <button type="button" onClick={discard}>Discard changes</button>
          <button type="button" className="secondary" ref={keepButton} onClick={keep}>Keep editing</button></div>}
        {feedback}
      </div>
      <SectionFeedbackContext.Provider value={sectionFeedback}>
        {open.cards.map(card=>cards[card]?<Fragment key={card}>{cards[card]}</Fragment>:null)}</SectionFeedbackContext.Provider>
    </div>
    :<div className="security-overview">
      {feedback}
      {useSlot('security.overview').map(entry=>{const top=(entry.data as SecurityOverview).top;
        return top&&<Fragment key={entry.id}>{top({data,link})}</Fragment>;})}
      <nav aria-label="Security settings"><ul className="security-sections">{visible.map(item=><li key={item.key}>
        <a id={`security-row-${item.key}`} className="security-section-row" href={sectionHref(item.key,embedded)} onClick={follow(item.key)}>
          <span className="security-section-name">{sectionTitle(item)}</span>
          <span className="security-section-state">{summary(item.key,data,ceiling==='missing'?null:ceiling)}</span>
          <span className="security-section-go" aria-hidden="true">›</span></a></li>)}</ul></nav>
    </div>}
  </Page>;
}

/** The Inbound apps card (ADR 0130). An extension that replaces the card by its id (`security.card`) gives its own
 * `form` and `status`, and a `note` after the status. */
export function InboundAppsCard({data, loading, form, status, note}: SecurityProps & {note?: ReactNode}) {
  const apps: NonNullable<Snapshot['inbound_apps']>['apps'] = data.inbound_apps.apps;
  return <Card id="inbound-apps" title="Inbound apps" description="Control whether members may share apps that agents build in their workspace at public links.">
    {status(data.inbound_apps.enabled)}
    {note}
    <p className="muted">An agent may ask to share an app it built, on one port of the member's workspace, with the command that starts it. The member approves the app and its command. Anyone with the app's link can then reach it, and its requests reach that member's workspace, which holds their files and browser sessions. The server tells the browser to open apps in a sandbox on this site, so they do not receive members' sign-in cookies and cannot set cookies. This is an application guard that the browser applies, not an isolation boundary. Group permissions are set in Groups. Turning this off stops every app and keeps group choices.</p>
    {data.inbound_apps.enabled?form('inbound-apps-disable',<button className="secondary" disabled={loading}>Turn off inbound apps</button>)
      :form('inbound-apps-enable',<><button disabled={loading||!data.inbound_apps.ready}>Turn on inbound apps</button>
        {!data.inbound_apps.ready&&<p className="muted">Save a company operations policy before enabling this.</p>}</>)}
    {(apps||[]).length>0&&<div id="inbound-app-list">
      <h3>Shared apps</h3>
      <ul>{(apps||[]).map(item=><li key={item.id}>{item.name} on port {item.port}, {item.member}{' '}
        {form('inbound-app-stop',<><input type="hidden" name="app" value={item.id}/><button className="secondary" disabled={loading}>Stop</button></>,'security-inline')}</li>)}</ul>
    </div>}
  </Card>;
}

/** The Admin drawer's Security tab: the same settings without the page chrome. */
export function mountSecurity(target: HTMLElement, data: {api: string}, csrf: string) {
  const root=createRoot(target);
  root.render(<Security api={data.api} csrf={csrf} initialNotice="" initialError="" onReady={()=>{}} embedded/>);
  return {clear: () => root.unmount()};
}

const target=document.getElementById('security-react');
if(target){
  const csrf=(document.querySelector('input[name="csrfmiddlewaretoken"]') as HTMLInputElement | null)?.value||'';
  const fallback=document.getElementById('security-fallback');
  const root=createRoot(target);
  root.render(<Security api={target.dataset.api||'/company/security/api/'} csrf={csrf}
    initialNotice={target.dataset.notice||''} initialError={target.dataset.error||''}
    onReady={()=>{target.hidden=false;if(fallback)fallback.hidden=true;}}/>);
}
