#!/usr/bin/env python3
import argparse
import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from urllib.parse import urlsplit

import plan as helper

OWNER = 'X-Dezk-App-Owner'
ACCESS = 'X-Dezk-App-Access'
BODY_LIMIT = 8192

PAGE = r"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Project plan</title>
<style>
:root{--pk-bg:#f5f6f8;--pk-panel:#fff;--pk-line:#e2e5e9;--pk-text:#1d2128;--pk-muted:#667080;--pk-accent:#2a6fdb;--pk-good:#1f8a4c;
--pk-warning:#b26a00;--pk-bad:#c8323a;--pk-sans:system-ui,sans-serif;color-scheme:light}
@media (prefers-color-scheme:dark){:root{--pk-bg:#1d2128;--pk-panel:#262b33;--pk-line:#353b45;--pk-text:#e8e8ec;--pk-muted:#9aa1ab;
--pk-accent:#5cc8e8;--pk-good:#5fc48a;--pk-warning:#e0b04a;--pk-bad:#e07a7a;color-scheme:dark}}
:root{--done:var(--pk-good);--work:var(--pk-accent);--late:var(--pk-bad);--open:var(--pk-muted);--off:var(--pk-line)}
*{box-sizing:border-box}body{font:14px/1.4 var(--pk-sans);margin:0;color:var(--pk-text);background:var(--pk-bg)}
header{position:sticky;top:0;z-index:5;display:flex;flex-wrap:wrap;gap:.45rem .9rem;align-items:center;padding:.55rem 1rem;background:var(--pk-panel);border-bottom:1px solid var(--pk-line)}
select,input,button{font:inherit;color:var(--pk-text);background:var(--pk-panel);border:1px solid var(--pk-line);border-radius:.45rem;padding:.3rem .5rem}
input:focus,select:focus,button:focus-visible,[tabindex]:focus-visible{outline:2px solid color-mix(in srgb,var(--pk-accent) 60%,transparent);outline-offset:1px}
#plan{font-weight:600;max-width:16rem}.tabs{display:inline-flex;background:var(--pk-bg);border:1px solid var(--pk-line);border-radius:.55rem;padding:2px}
.tabs button{border:0;background:none;padding:.25rem .75rem;border-radius:.4rem;cursor:pointer;color:var(--pk-muted)}
.tabs button[aria-pressed=true]{background:var(--pk-panel);color:var(--pk-text);font-weight:600;box-shadow:0 1px 2px #0002}
.facts{color:var(--pk-muted);font-size:.85rem;margin-left:auto}#status{margin:.6rem 1rem 0;padding:.45rem .7rem;border-radius:.45rem;background:color-mix(in srgb,var(--late) 12%,transparent);color:var(--late)}#status:empty{display:none}
.layout{display:flex;align-items:flex-start;gap:0}#main{flex:1;min-width:0;padding:.8rem 1rem 1.5rem}
.summary{display:flex;flex-wrap:wrap;align-items:center;gap:.3rem 1rem;margin-bottom:.7rem}
.battery{flex:1 1 14rem;display:flex;height:.5rem;border-radius:1rem;overflow:hidden;background:var(--pk-line);max-width:32rem}.battery span{height:100%}
.legend{display:flex;flex-wrap:wrap;gap:.25rem .8rem;font-size:.8rem;color:var(--pk-muted)}.legend i{display:inline-block;width:.6rem;height:.6rem;border-radius:50%;margin-right:.3rem;vertical-align:-1px}
.legend b{color:var(--pk-text);font-weight:600}.path{flex-basis:100%;font-size:.8rem;color:var(--pk-muted)}
.tools{display:flex;flex-wrap:wrap;gap:.4rem;align-items:center;margin:.2rem 0 .7rem}.tools select{font-size:.85rem}
.seg{display:inline-flex;border:1px solid var(--pk-line);border-radius:.45rem;overflow:hidden}.seg button{border:0;border-radius:0;font-size:.82rem;padding:.25rem .6rem;cursor:pointer}
.seg button+button{border-left:1px solid var(--pk-line)}.seg button[aria-pressed=true]{background:color-mix(in srgb,var(--pk-accent) 16%,var(--pk-panel));color:var(--pk-accent);font-weight:600}
.chip{font-size:.82rem;border-radius:1rem;padding:.18rem .65rem;cursor:pointer;display:inline-flex;align-items:center;gap:.3rem}
.chip[aria-pressed=true]{border-color:var(--pk-accent);color:var(--pk-accent);font-weight:600}.chip .av{width:1.15rem;height:1.15rem;font-size:8px;border:0;margin:0 0 0 -.35rem}
.av{display:inline-flex;align-items:center;justify-content:center;width:1.5rem;height:1.5rem;border-radius:50%;color:#fff;font-size:10px;font-weight:700;border:2px solid var(--pk-panel);flex:none}
.card{background:var(--pk-panel);border:1px solid var(--pk-line);border-radius:.7rem}
.gantt{display:flex;overflow:hidden}.gantt>svg{flex:none;border-right:1px solid var(--pk-line)}#chart{overflow-x:auto;flex:1;min-width:0}
svg text{fill:var(--pk-text);font:12px var(--pk-sans)}svg .dim{fill:var(--pk-muted)}svg .small{font-size:11px}svg .head{font-size:11px;fill:var(--pk-muted);font-weight:600}
.row{cursor:pointer}.row:hover rect.hit{fill:color-mix(in srgb,var(--pk-accent) 7%,transparent)}.row.on rect.hit{fill:color-mix(in srgb,var(--pk-accent) 13%,transparent)}
.bar{cursor:grab}.bar.edit .size{cursor:ew-resize}.bar .handle{opacity:0;cursor:crosshair;transition:opacity .12s}.bar:hover .handle,.bar:focus .handle{opacity:1}
.bar:focus{outline:none}.bar:focus .base{stroke:var(--pk-accent);stroke-width:2}.dragging,.dragging *{cursor:grabbing!important}
.phase text{font-weight:600}.phase{cursor:pointer}
#tip{position:fixed;z-index:9;pointer-events:none;background:var(--pk-panel);border:1px solid var(--pk-line);border-radius:.5rem;padding:.45rem .6rem;font-size:.8rem;box-shadow:0 4px 14px #0003;max-width:18rem}
#tip b{display:block;margin-bottom:.15rem}#tip div{color:var(--pk-muted)}#tip .bad{color:var(--late)}
.hint{font-size:.78rem;color:var(--pk-muted);margin:.5rem 0 0}.empty{padding:2.5rem 1rem;text-align:center;color:var(--pk-muted)}
table{border-collapse:collapse;width:100%}th,td{border-top:1px solid var(--pk-line);padding:.35rem .45rem;text-align:left;vertical-align:middle}
th{font-weight:600;font-size:.75rem;color:var(--pk-muted);border-top:0;text-transform:uppercase;letter-spacing:.03em}
td input,td select{font-size:.82rem;padding:.15rem .3rem;max-width:8.5rem}td input[type=number]{width:4.2rem}
tr.group td{background:color-mix(in srgb,var(--pk-text) 4%,transparent);font-weight:600;cursor:pointer}tr.task.on td{background:color-mix(in srgb,var(--pk-accent) 9%,transparent)}
td.name{cursor:pointer}td.name .id{color:var(--pk-muted);font-size:.78rem;margin-right:.35rem}.done .label{text-decoration:line-through;opacity:.6}
select.pill{border:0;border-radius:1rem;color:#fff;font-weight:600;padding:.15rem .5rem}small{color:var(--pk-muted)}.warn{color:var(--late)}
.tw{overflow-x:auto}#new{display:flex;flex-wrap:wrap;gap:.4rem;padding:.7rem}#new .text{flex:1;min-width:10rem}#new button{background:var(--pk-accent);border-color:var(--pk-accent);color:var(--pk-panel);font-weight:600;cursor:pointer}
.people{display:grid;grid-template-columns:repeat(auto-fill,minmax(17rem,1fr));gap:.7rem}.person{padding:.8rem .9rem}.person h3{margin:0 0 .4rem;font-size:.95rem;display:flex;gap:.5rem;align-items:center}
.person h4{margin:.6rem 0 .2rem;font-size:.72rem;text-transform:uppercase;letter-spacing:.04em;color:var(--pk-muted)}.person ul{margin:0;padding:0;list-style:none}
.person li{padding:.3rem 0;border-top:1px solid var(--pk-line);font-size:.85rem}.person li small{display:block}.person li.warn small{color:var(--late)}
#panel{flex:none;width:21rem;max-width:100%;align-self:stretch;background:var(--pk-panel);border-left:1px solid var(--pk-line);padding:.9rem 1rem 1.5rem;position:sticky;top:3.1rem;max-height:calc(100vh - 3.1rem);overflow:auto}
#panel:empty{display:none}#panel h2{font-size:1rem;margin:0;flex:1;overflow-wrap:anywhere}#panel .top{display:flex;gap:.5rem;align-items:flex-start;margin-bottom:.6rem}
#panel .close{border:0;background:none;font-size:1.2rem;line-height:1;cursor:pointer;color:var(--pk-muted);padding:.1rem .3rem}
#panel label{display:block;font-size:.75rem;color:var(--pk-muted);margin:.55rem 0 .15rem}#panel input,#panel select{width:100%}
#panel .two{display:grid;grid-template-columns:1fr 1fr;gap:0 .6rem}.meta{font-size:.82rem;color:var(--pk-muted);margin:.1rem 0 .3rem}
.deps{display:flex;flex-wrap:wrap;gap:.3rem;margin:.1rem 0 .3rem}.dep{display:inline-flex;align-items:center;gap:.2rem;font-size:.8rem;background:var(--pk-bg);border:1px solid var(--pk-line);border-radius:1rem;padding:.05rem .2rem .05rem .55rem}
.dep button{border:0;background:none;padding:0 .3rem;cursor:pointer;color:var(--pk-muted)}
#panel .delete{margin-top:1rem;border-color:var(--late);color:var(--late);cursor:pointer}#panel .sure{margin-top:1rem;font-size:.85rem;display:flex;flex-wrap:wrap;gap:.4rem;align-items:center}
#panel .sure span{flex-basis:100%}#panel .sure .delete{margin:0;background:var(--late);color:var(--pk-panel);font-weight:600}#panel .sure button{cursor:pointer}
#panel textarea{width:100%;font:inherit;font-size:.85rem;color:var(--pk-text);background:var(--pk-panel);border:1px solid var(--pk-line);border-radius:.45rem;padding:.35rem .5rem;resize:vertical}
.load th,.load td{text-align:center;white-space:nowrap;font-variant-numeric:tabular-nums}.load th:first-child,.load td:first-child{text-align:left}
.load td.now,.load th.now{background:color-mix(in srgb,var(--pk-accent) 9%,transparent)}.load td.over{background:color-mix(in srgb,var(--late) 18%,transparent);color:var(--late);font-weight:700}
.load td.zero{color:var(--pk-muted)}.load td.who{display:flex;gap:.4rem;align-items:center}
@media (max-width:600px){header{padding:.5rem .7rem}.facts{margin-left:0;flex-basis:100%}#main{padding:.7rem}
#panel{position:fixed;inset:auto 0 0 0;top:auto;width:auto;max-height:70vh;border-left:0;border-top:1px solid var(--pk-line);border-radius:.9rem .9rem 0 0;box-shadow:0 -6px 24px #0004;z-index:8}}
</style>
<header role="toolbar" aria-label="Project plan"><select id="plan" aria-label="Plan"></select><span class="tabs" id="views"></span><span class="facts" id="facts"></span></header>
<p id="status" role="status"></p><div class="layout"><div id="main"></div><aside id="panel" aria-label="Task details"></aside></div><div id="tip" hidden></div>
<script>
const $=q=>document.querySelector(q);
const put=(tag,text,cls)=>{const e=document.createElement(tag);if(text!=null)e.textContent=text;if(cls)e.className=cls;return e};
// A colour from a theme variable goes in style, where every browser reads var().
const svg=(tag,attrs)=>{const e=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const k in attrs){const v=attrs[k];
 if((k==='fill'||k==='stroke')&&typeof v==='string'&&/^(var|color-mix)\(/.test(v))e.style[k]=v;else e.setAttribute(k,v)}return e};
const note=$('#status');let view,current,mode='chart',colorBy='status',zoom='day',only='all',closed=new Set(),picked=null,busy=false;
// The Dezk app pane sends its colours; opened in its own tab, the page follows the system light or dark setting.
addEventListener('message',e=>{const m=e.data;if(e.source!==parent||!m||m.type!=='dezk-theme'||typeof m.tokens!=='object')return;
 for(const [k,v] of Object.entries(m.tokens))if(/^--pk-[a-z0-9-]+$/.test(k)&&typeof v==='string'&&v.length<200)document.documentElement.style.setProperty(k,v);
 if(m.scheme==='light'||m.scheme==='dark')document.documentElement.style.colorScheme=m.scheme});
const ZOOM={day:28,week:10,month:3.2};const narrow=()=>innerWidth<600;
async function call(path,body){const r=await fetch('./api/'+path,body?{method:'POST',headers:{'Content-Type':'application/json','X-Plan-Request':'1'},body:JSON.stringify(body)}:{});
const value=await r.json().catch(()=>({}));if(!r.ok)throw new Error(value.error||'The request failed.');return value}
async function send(path,body){let ok=true;try{await call(path,body);note.textContent=''}catch(e){note.textContent=e.message;ok=false}await load();return ok}
const change=(t,values)=>send('change',{plan:current.name,task:t.id,digest:t.digest,...values});
const link=(t,id,remove)=>send('change',{plan:current.name,task:t.id,[remove?'unlink':'link']:id});
const day=d=>Date.parse(d+'T00:00:00Z')/864e5,iso=d=>new Date(d*864e5).toISOString().slice(0,10);
const workday=d=>{const w=new Date(d*864e5).getUTCDay();return w!==0&&w!==6};const nextWork=d=>{while(!workday(d))d++;return d};
const workdays=(a,b)=>{let n=0;for(let d=a;d<=b;d++)if(workday(d))n++;return n};
const short=d=>new Date(day(d)*864e5).toLocaleDateString('en',{month:'short',day:'numeric',timeZone:'UTC'});
const trouble=t=>(t.status==='open'||t.status==='in_progress')&&(t.late||t.overdue||t.behind);
const stateOf=t=>t.status==='canceled'?'off':t.status==='done'?'done':trouble(t)?'late':t.status==='in_progress'?'work':'open';
const STATE={done:['Done','var(--done)'],work:['In progress','var(--work)'],late:['Late or behind','var(--late)'],open:['Not started','var(--open)'],off:['Canceled','var(--off)']};
const hue=n=>{let h=0;for(const c of n)h=(h*31+c.charCodeAt(0))%360;return `hsl(${h} 55% 45%)`};
const initials=n=>(n.split('-').length>1?n.split('-').slice(0,2).map(p=>p[0]).join(''):n.slice(0,2)).toUpperCase();
function avatar(n){const a=put('span',initials(n),'av');a.style.background=hue(n);a.title='@'+n;return a}
// With no task waiting for another, every task ties for the finish and no path is worth showing.
const crit=t=>t.critical&&current.tasks.some(x=>x.after.length);
const colorOf=t=>colorBy==='person'?(t.people.length?hue(t.people[0]):'var(--open)'):colorBy==='critical'?(crit(t)?'var(--late)':'var(--open)'):STATE[stateOf(t)][1];
const shown=t=>only==='all'||(only==='late'?trouble(t):t.people.includes(only));
const find=id=>current.tasks.find(t=>t.id===id);
function flags(t){return[crit(t)&&'critical path',!t.critical&&t.slack&&`slack ${t.slack} day${t.slack===1?'':'s'}`,t.late&&`late ${t.days_late} day${t.days_late===1?'':'s'}`,t.overdue&&'overdue',t.behind&&'behind'].filter(Boolean)}
function rows(p){const out=[];for(const ph of p.phases){const tasks=ph.tasks.map(id=>p.tasks.find(t=>t.id===id)).filter(shown).sort((a,b)=>a.early_start-b.early_start||a.line-b.line);if(!tasks.length)continue;
if(ph.name!==null)out.push({phase:ph});if(ph.name===null||!closed.has(ph.name))for(const t of tasks)out.push({task:t})}return out}
const toggle=ph=>{closed.has(ph.name)?closed.delete(ph.name):closed.add(ph.name);draw()};
function select(id){picked=picked===id?null:id;draw()}
function summary(p){const work=p.tasks.filter(t=>!t.milestone&&t.status!=='canceled'),total=work.reduce((s,t)=>s+t.days,0)||1,part={done:0,work:0,late:0,open:0};
for(const t of work){const k=stateOf(t);if(k==='done')part.done+=t.days;else{part.done+=t.days*t.progress/100;part[k]+=t.days*(100-t.progress)/100}}
const box=put('div',null,'summary'),b=put('div',null,'battery'),l=put('div',null,'legend');b.setAttribute('role','img');b.setAttribute('aria-label',`${Math.round(100*part.done/total)}% done`);
for(const k of['done','work','late','open']){const pc=Math.round(100*part[k]/total);const s=put('span');s.style.width=(100*part[k]/total)+'%';s.style.background=STATE[k][1];s.title=STATE[k][0]+' '+pc+'%';b.append(s);
const g=put('span'),i=put('i');i.style.background=STATE[k][1];g.append(i,STATE[k][0]+' ',put('b',pc+'%'));l.append(g)}
box.append(b,l);const path=p.tasks.filter(crit).sort((a,b)=>a.early_start-b.early_start||a.line-b.line).map(t=>t.id);
if(path.length)box.append(put('div','Critical path: '+path.slice(0,12).join(' → ')+(path.length>12?` and ${path.length-12} more`:'')+'. A delay to any of these moves the finish date.','path'));return box}
function tools(p){const t=put('div',null,'tools');const people=[...new Set(p.tasks.flatMap(x=>x.people))].sort();
const seg=(items,value,go)=>{const s=put('span',null,'seg');for(const[v,l]of items){const b=put('button',l);b.type='button';b.setAttribute('aria-pressed',value===v);b.onclick=()=>go(v);s.append(b)}t.append(s)};
if(mode==='chart'){seg([['day','Day'],['week','Week'],['month','Month']],zoom,z=>{zoom=z;draw()});
const today=put('button','Today','chip');today.type='button';today.onclick=()=>{const c=$('#chart');c&&(c.scrollLeft=Number(c.dataset.today)-120)};t.append(today);
const c=put('select');c.setAttribute('aria-label','Color by');for(const[v,l]of[['status','Color by status'],['person','Color by person'],['critical','Color by critical path']]){const o=put('option',l);o.value=v;c.append(o)}c.value=colorBy;c.onchange=()=>{colorBy=c.value;draw()};t.append(c)}
const chip=(label,on,go,extra)=>{const b=put('button',label,'chip');b.type='button';b.setAttribute('aria-pressed',on);b.onclick=go;if(extra)b.prepend(extra);t.append(b)};
chip('All',only==='all',()=>{only='all';draw()});chip('Late',only==='late',()=>{only='late';draw()});for(const n of people)chip(n,only===n,()=>{only=n;draw()},avatar(n));return t}
const tip=$('#tip');function showTip(e,t){tip.replaceChildren(put('b',t.id+' '+t.text));
tip.append(put('div',t.milestone?short(t.start_date):`${short(t.start_date)} – ${short(t.finish_date)} · ${t.days} working day${t.days===1?'':'s'}`));
if(!t.milestone)tip.append(put('div',`${STATE[stateOf(t)][0]} · ${t.progress}% done`));if(t.people.length)tip.append(put('div','@'+t.people.join(' @')));
const f=flags(t);if(f.length)tip.append(put('div',f.join(' · '),trouble(t)?'bad':''));if(t.due)tip.append(put('div','Due '+short(t.due),t.late||t.overdue?'bad':''));if(t.base)tip.append(put('div',based(t),t.slip>0?'bad':''));
if(t.notes.length)tip.append(put('div','Note: '+t.notes[0]+(t.notes.length>1?` (+${t.notes.length-1})`:'')));moveTip(e);tip.hidden=false}
const based=t=>'Baseline '+(t.milestone?short(t.base[1]):`${short(t.base[0])} – ${short(t.base[1])}`)+(t.slip?` · ${Math.abs(t.slip)} working day${Math.abs(t.slip)===1?'':'s'} ${t.slip>0?'later':'earlier'}`:' · on time');
function moveTip(e){tip.style.left=Math.min(e.clientX+14,innerWidth-tip.offsetWidth-8)+'px';tip.style.top=Math.min(e.clientY+16,innerHeight-tip.offsetHeight-8)+'px'}
const hideTip=()=>{tip.hidden=true};
function empty(){const e=put('div',null,'card empty');e.append(put('p','No tasks yet.'),put('small','Ask your agent to add some, or add one in Tasks.'));return e}
function chart(p){const wrap=put('div');if(!p.tasks.length){wrap.append(empty());return wrap}const list=rows(p);
if(!list.length){wrap.append(put('div','No task matches this filter.','card empty'));return wrap}
const all=p.tasks,first=Math.min(...all.map(t=>day(t.start_date)),day(p.today))-2;let last=Math.max(...all.map(t=>day(t.finish_date)),day(p.today))+5;
const W=ZOOM[zoom],H=34,top=40,LW=narrow()?0:Math.min(260,Math.max(170,innerWidth*.24)),fit=$('#main').clientWidth-32-LW;last=Math.max(last,first+Math.floor((fit-4)/W)-1);const width=(last-first+1)*W,height=top+list.length*H+6;
const s=svg('svg',{width,height}),lab=svg('svg',{width:LW,height,role:'group','aria-label':'Tasks of '+p.title}),xs=d=>(day(d)-first)*W,y=i=>top+i*H;
const defs=svg('defs',{});for(const[id,c]of[['arr','var(--pk-muted)'],['arrc','var(--late)']]){const m=svg('marker',{id,viewBox:'0 0 8 8',refX:7,refY:4,markerWidth:6,markerHeight:6,orient:'auto'});m.append(svg('path',{d:'M0 0L8 4L0 8z',fill:c}));defs.append(m)}s.append(defs);
list.forEach((r,i)=>{if(i%2)s.append(svg('rect',{x:0,y:y(i),width,height:H,fill:'color-mix(in srgb,var(--pk-text) 2.5%,transparent)'}))});
for(let d=first;d<=last;d++){const x=(d-first)*W,date=new Date(d*864e5),wd=date.getUTCDay();
if(zoom!=='month'&&(wd===0||wd===6))s.append(svg('rect',{x,y:top,width:W,height:height-top,fill:'color-mix(in srgb,var(--pk-text) 5%,transparent)'}));
const mark=zoom==='month'?date.getUTCDate()===1:wd===1;if(mark){const t=svg('text',{x:x+4,y:16,class:'head'});
t.textContent=zoom==='month'?date.toLocaleString('en',{month:'short',year:'numeric',timeZone:'UTC'}):date.toLocaleString('en',{month:'short',day:'numeric',timeZone:'UTC'});
s.append(t,svg('line',{x1:x,x2:x,y1:4,y2:height,stroke:'var(--pk-line)'}))}}
const tx=(day(p.today)-first)*W;s.append(svg('rect',{x:tx,y:top-6,width:Math.max(W,2),height:height-top+6,fill:'color-mix(in srgb,var(--pk-accent) 13%,transparent)'}));
const tp=svg('g',{});tp.append(svg('rect',{x:tx+W/2-21,y:top-17,width:42,height:15,rx:7.5,fill:'var(--pk-accent)'}));const tt=svg('text',{x:tx+W/2,y:top-6,'text-anchor':'middle',style:'fill:var(--pk-panel);font-size:10px;font-weight:700'});tt.textContent='Today';tp.append(tt);s.append(tp);
s.append(svg('line',{x1:0,x2:width,y1:top-0.5,y2:top-0.5,stroke:'var(--pk-line)'}));
const at={};list.forEach((r,i)=>{if(r.task)at[r.task.id]=i});
list.forEach((r,i)=>{const g=svg('g',{class:'row'+(r.task&&r.task.id===picked?' on':'')});g.append(svg('rect',{class:'hit',x:0,y:y(i),width,height:H,fill:'transparent'}));
if(r.task)g.onclick=()=>select(r.task.id);s.append(g)});
list.forEach((r,i)=>{if(!r.task)return;const t=r.task;for(const a of t.after){if(at[a]===undefined)continue;const o=list[at[a]].task,crit=t.critical&&o.critical;
const x1=o.milestone?xs(o.start_date)+W/2+7:xs(o.finish_date)+W,y1=y(at[a])+H/2,x2=t.milestone?xs(t.start_date)+W/2-8:xs(t.start_date)+1,y2=y(i)+H/2;
const near=picked&&(t.id===picked||a===picked),bend=Math.min(x1+8,x2-6)>x1?x1+8:x1+8;
s.append(svg('path',{d:x2>=x1+14?`M${x1} ${y1}H${bend}V${y2}H${x2-2}`:`M${x1} ${y1}h8V${(y1+y2)/2}H${x2-10}V${y2}H${x2-2}`,fill:'none',stroke:crit?'var(--late)':'var(--pk-muted)','stroke-width':near?1.8:1.2,
opacity:picked?(near?1:.12):.45,'marker-end':`url(#${crit?'arrc':'arr'})`}))}});
list.forEach((r,i)=>{if(r.phase){const ph=r.phase,g=svg('g',{class:'phase',tabindex:0,role:'button','aria-expanded':!closed.has(ph.name)});
const x1=xs(ph.start),x2=xs(ph.finish)+W,c=ph.late?'var(--late)':'var(--pk-text)';
s.append(svg('rect',{x:x1,y:y(i)+H/2-4,width:x2-x1,height:8,rx:4,fill:`color-mix(in srgb,${c} 16%,transparent)`}),svg('rect',{x:x1,y:y(i)+H/2-4,width:(x2-x1)*(ph.percent_done??0)/100,height:8,rx:4,fill:`color-mix(in srgb,${c} 45%,transparent)`}));
const label=svg('text',{x:8,y:y(i)+H/2+4});label.textContent=(closed.has(ph.name)?'▸ ':'▾ ')+ph.name;const pc=svg('text',{x:LW-10,y:y(i)+H/2+4,'text-anchor':'end',class:'dim small'});pc.textContent=(ph.percent_done??0)+'%';
if(ph.late)label.style.fill='var(--late)';g.append(svg('rect',{x:0,y:y(i),width:LW,height:H,fill:'transparent'}),label,pc);g.onclick=()=>toggle(ph);g.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();toggle(ph)}};lab.append(g);
if(narrow()){const nl=svg('text',{x:x1,y:y(i)+H/2-7,class:'small'});nl.textContent=ph.name;nl.style.fontWeight=600;s.append(nl)}return}
const t=r.task,color=colorOf(t),edit=view.edit&&!t.milestone&&t.status!=='canceled';
const lg=svg('g',{class:'row'+(t.id===picked?' on':'')});lg.append(svg('rect',{class:'hit',x:0,y:y(i),width:LW,height:H,fill:'transparent'}));
const room=Math.floor((LW-44)/6.6),id=svg('text',{x:18,y:y(i)+H/2+4,class:'dim small'});id.textContent=t.id;const nm=svg('text',{x:46,y:y(i)+H/2+4});
nm.textContent=t.text.length>room?t.text.slice(0,room-1)+'…':t.text;if(t.status==='done')nm.style.opacity=.55;lg.append(id,nm);lg.onclick=()=>select(t.id);lab.append(lg);
// A thin line under the bar where the baseline put the task; it stays when the bar is dragged.
if(t.base&&t.status!=='canceled'){const gx=xs(t.base[0])+1,gy=y(i)+H-6.5;s.append(t.milestone?svg('path',{d:`M${xs(t.base[1])+W/2} ${gy-3}l3 3l-3 3l-3 -3z`,fill:'var(--pk-muted)',opacity:.7})
:svg('rect',{x:gx,y:gy,width:Math.max(3,xs(t.base[1])+W-gx-1),height:3,rx:1.5,fill:'var(--pk-muted)',opacity:.55}))}
const g=svg('g',{class:'bar'+(edit?' edit':''),'data-task':t.id,tabindex:0,role:'button','aria-label':`${t.id} ${t.text}, ${t.start_date} to ${t.finish_date}`});
g.onpointerenter=e=>showTip(e,t);g.onpointermove=e=>{if(!busy)moveTip(e)};g.onpointerleave=hideTip;
if(t.milestone){const cx=xs(t.start_date)+W/2,cy=y(i)+H/2;g.append(svg('path',{class:'base',d:`M${cx} ${cy-8}l8 8l-8 8l-8 -8z`,fill:color,stroke:crit(t)&&colorBy!=='critical'?'var(--late)':'none','stroke-width':1.5}));
const ml=svg('text',{x:cx+13,y:cy+4,class:'small'});ml.textContent=(narrow()?t.text+' · ':'')+short(t.start_date);g.append(ml);g.onclick=()=>select(t.id);g.onkeydown=e=>{if(e.key==='Enter'){select(t.id)}};s.append(g);return}
const x=xs(t.start_date)+1,w=Math.max(4,xs(t.finish_date)+W-x-1),by=y(i)+7,bh=H-14;
const base=svg('rect',{class:'base',x,y:by,width:w,height:bh,rx:6,fill:`color-mix(in srgb,${color} 24%,var(--pk-panel))`,stroke:`color-mix(in srgb,${color} 55%,transparent)`,'stroke-width':1});
const fill=svg('rect',{x,y:by,width:w*t.progress/100,height:bh,rx:6,fill:`color-mix(in srgb,${color} 62%,var(--pk-panel))`});g.append(base,fill);
if(crit(t)&&colorBy!=='critical')g.append(svg('rect',{x:x+4,y:by-1,width:Math.max(0,w-8),height:2.5,rx:1.25,fill:'var(--late)'}));
const label=t.text,fits=w>label.length*6.6+16,ln=svg('text',{x:fits?x+8:x+w+(t.people.length?18*Math.min(t.people.length,3)+22:22),y:by+bh/2+4,class:fits?'':'dim'});
ln.textContent=fits||narrow()?label:'';if(t.status==='done')ln.style.opacity=.6;if(t.status==='canceled'){ln.style.textDecoration='line-through';g.setAttribute('opacity',.5)}
t.people.slice(0,3).forEach((n,k)=>{const cx=x+w+20+k*15,c=svg('circle',{cx,cy:by+bh/2,r:8,fill:hue(n),stroke:'var(--pk-panel)','stroke-width':1.5}),tx=svg('text',{x:cx,y:by+bh/2+3,'text-anchor':'middle',style:'fill:#fff;font-size:8px;font-weight:700'});tx.textContent=initials(n);g.append(c,tx)});
g.append(ln);
if(edit){const size=svg('rect',{class:'size',x:x+w-7,y:by,width:8,height:bh,fill:'transparent'}),handle=svg('circle',{class:'handle',cx:x+w+8,cy:by+bh/2,r:4.5,fill:'var(--pk-panel)',stroke:'var(--pk-accent)','stroke-width':2});
const ht=svg('title',{});ht.textContent='Drag to another task to make it wait for this one';handle.append(ht);g.append(size,handle);
base.onpointerdown=fill.onpointerdown=ln.onpointerdown=e=>drag(e,t,'move',g,{x,w,W});size.onpointerdown=e=>drag(e,t,'size',g,{x,w,W,base,fill,size,handle});
handle.onpointerdown=e=>drag(e,t,'link',g,{x:x+w+8,yc:by+bh/2,svg:s})}else g.onclick=()=>select(t.id);
g.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();select(t.id)}else if(edit&&(e.key==='ArrowRight'||e.key==='ArrowLeft')){e.preventDefault();const step=e.key==='ArrowRight'?1:-1;
if(e.shiftKey)change(t,{days:Math.max(1,t.days+step)});else{let d=day(t.start_date)+step;while(!workday(d))d+=step;moveTo(t,d)}}};s.append(g)});
const box=put('div');box.id='chart';box.dataset.today=tx;box.append(s);const gantt=put('div',null,'gantt card');if(LW)gantt.append(lab);gantt.append(box);wrap.append(gantt);
const legend=put('p',null,'hint');legend.textContent=view.edit?'Drag a bar to move it, its right edge to change its days, or its dot to another bar to make that task wait for it. Arrow keys move a selected bar; Shift changes its days.':'View only.';
if(colorBy==='critical')legend.textContent='Red: the critical path. A delay to it moves the finish date. '+legend.textContent;
if(p.baseline)legend.textContent='The thin grey line under a bar is where the baseline put it. '+legend.textContent;wrap.append(legend);return wrap}
// A row for each person, a cell for each week, with the working days of their open tasks in all plans.
function load_view(){const w=view.workload,card=put('div',null,'card');if(!w||!w.weeks.length){card.append(put('div','No open task has a person yet. Add a name in the Who column.','empty'));return card}
const wrap=put('div',null,'tw'),t=put('table',null,'load'),head=put('tr'),now=iso(day(view.today)-(new Date(day(view.today)*864e5).getUTCDay()+6)%7);head.append(put('th','Person'));
for(const k of w.weeks){const h=put('th',short(k),k===now?'now':'');h.title='Week of '+short(k);head.append(h)}t.append(head);
for(const[n,cells]of Object.entries(w.people)){const r=put('tr'),who=put('td',null,'who');who.append(avatar(n),'@'+n);r.append(who);
cells.forEach((c,k)=>{const d=put('td',c.days?String(c.days):'·',[c.days>w.limit?'over':c.days?'':'zero',w.weeks[k]===now?'now':''].join(' ').trim());
if(c.days)d.title=`${c.days} working day${c.days===1?'':'s'} in the week of ${short(w.weeks[k])}: ${c.tasks.join(', ')}`;r.append(d)});t.append(r)}
wrap.append(t);card.append(wrap);const over=Object.keys(w.over||{});
const hint=put('p',`Working days of open tasks in each week, from every plan. Red: more than ${w.limit} days, more than one person can do.`+(over.length?' Over in some week: @'+over.join(' @')+'.':''),'hint');hint.style.padding='0 .7rem .7rem';card.append(hint);return card}
// A drop before the tasks it waits for are finished saves no start date: the task starts when they finish.
async function moveTo(t,d){const date=iso(nextWork(d)),ready=Math.max(day(current.start),...t.after.map(a=>{const o=find(a);return o?(o.milestone?day(o.start_date):nextWork(day(o.finish_date)+1)):0}));
const early=date<=iso(ready)&&t.after.length,why=`${t.id} waits for ${t.after.join(', ')}, so it cannot start before ${short(iso(ready))}.`;
if(early&&!t.start){note.textContent=why;draw();return}const ok=await send('change',{plan:current.name,task:t.id,digest:t.digest,start:early?'none':date});if(ok&&early)note.textContent=why}
function drag(e,t,kind,g,geo){if(e.button!==0)return;e.preventDefault();e.stopPropagation();busy=true;hideTip();const sx=e.clientX;let moved=false,line;document.body.classList.add('dragging');
if(kind==='link'){const pt=geo.svg.createSVGPoint();line=svg('path',{fill:'none',stroke:'var(--pk-accent)','stroke-width':2,'stroke-dasharray':'4 3'});geo.svg.append(line);
geo.at=ev=>{pt.x=ev.clientX;pt.y=ev.clientY;return pt.matrixTransform(geo.svg.getScreenCTM().inverse())}}
const move=ev=>{const dx=ev.clientX-sx;if(Math.abs(dx)>3||kind==='link')moved=true;const days=Math.round(dx/geo.W);
if(kind==='move'){g.setAttribute('transform',`translate(${days*geo.W} 0)`);tip.replaceChildren(put('b',t.id+' starts '+short(iso(nextWork(day(t.start_date)+days)))));moveTip(ev);tip.hidden=!moved}
else if(kind==='size'){const w=Math.max(geo.W-2,geo.w+days*geo.W);geo.base.setAttribute('width',w);geo.fill.setAttribute('width',w*t.progress/100);geo.size.setAttribute('x',geo.x+w-7);geo.handle.setAttribute('cx',geo.x+w+8);
const n=Math.max(1,workdays(day(t.start_date),day(t.finish_date)+days));tip.replaceChildren(put('b',`${t.id}: ${n} working day${n===1?'':'s'}`));moveTip(ev);tip.hidden=!moved}
else{const p=geo.at(ev);line.setAttribute('d',`M${geo.x} ${geo.yc}L${p.x} ${p.y}`)}};
const up=async ev=>{removeEventListener('pointermove',move);removeEventListener('pointerup',up);document.body.classList.remove('dragging');tip.hidden=true;
const days=Math.round((ev.clientX-sx)/geo.W);if(line)line.remove();busy=false;
if(!moved){g.removeAttribute('transform');select(t.id);return}
if(kind==='move'){if(!days){g.removeAttribute('transform');return}await moveTo(t,day(t.start_date)+days)}
else if(kind==='size'){const n=Math.max(1,workdays(day(t.start_date),day(t.finish_date)+days));if(n!==t.days)await change(t,{days:n});else draw()}
else{const to=document.elementFromPoint(ev.clientX,ev.clientY)?.closest('[data-task]');const other=to&&find(to.dataset.task);
if(other&&other.id!==t.id)await link(other,t.id);else note.textContent='Drop the dot on the bar of the task that waits for '+t.id+'.'}};
addEventListener('pointermove',move);addEventListener('pointerup',up)}
function field(t,key,type,extra){const i=put('input');i.type=type;i.value=t[key]??'';i.setAttribute('aria-label',key+' of '+t.id);Object.assign(i,extra||{});
i.onchange=()=>{let v=i.value.trim();if(type==='number')v=Number(v);if(key==='people')v=v?v.split(/[\s,@]+/).filter(Boolean):[];if(v===''&&(key==='start'||key==='due'))v='none';change(t,{[key]:v})};return i}
function status(k){const st=put('select',null,'pill');st.setAttribute('aria-label','Status of '+k.id);for(const[v,l]of[['open','Open'],['in_progress','In progress'],['done','Done'],['canceled','Canceled']]){const o=put('option',l);o.value=v;st.append(o)}
st.value=k.status;st.style.background=STATE[stateOf(k)][1];st.onchange=()=>change(k,{status:st.value});return st}
function table(p){const card=put('div',null,'card'),wrap=put('div',null,'tw'),t=put('table'),head=put('tr');for(const h of['Task','Who','Days','Start','Finish','Due','Done %','Status','Waits for'])head.append(put('th',h));t.append(head);
for(const r of rows(p)){if(r.phase){const ph=r.phase,g=put('tr',null,'group'),c=put('td',(closed.has(ph.name)?'▸ ':'▾ ')+ph.name+` · ${short(ph.start)} – ${short(ph.finish)} · ${ph.percent_done??0}%`);c.colSpan=9;if(ph.late)c.classList.add('warn');g.append(c);g.tabIndex=0;
g.setAttribute('aria-expanded',!closed.has(ph.name));g.onclick=()=>toggle(ph);g.onkeydown=e=>{if(e.key==='Enter')toggle(ph)};t.append(g);continue}
const k=r.task,row=put('tr',null,'task '+k.status+(k.id===picked?' on':'')),name=put('td',null,'name');name.append(put('span',k.id,'id'),put('span',k.text,'label'));name.tabIndex=0;name.onclick=()=>select(k.id);name.onkeydown=e=>{if(e.key==='Enter')select(k.id)};
const f=flags(k);if(f.length)name.append(put('br'),put('small',f.join(', '),trouble(k)?'warn':''));
const who=put('td');k.people.forEach(n=>who.append(avatar(n)));who.append(' ',field({...k,people:k.people.join(' ')},'people','text',{style:'max-width:6rem'}));
const cells=[name,who,k.milestone?put('td','—'):field(k,'days','number',{min:1}),field(k,'start','date'),put('td',short(k.finish_date)),field(k,'due','date'),k.milestone?put('td','—'):field(k,'progress','number',{min:0,max:100,step:5}),status(k),put('td',k.after.join(', '))];
for(const c of cells){if(c.tagName==='TD')row.append(c);else{const td=put('td');td.append(c);row.append(td)}}t.append(row)}
wrap.append(t);card.append(wrap);if(!p.tasks.length)card.append(put('p','No tasks yet. Add the first one below.','empty'));
const f=put('form');f.id='new';f.innerHTML='<input class="text" name="text" maxlength="300" placeholder="Add a task" aria-label="New task" required><input name="days" type="number" min="1" value="1" aria-label="Working days" style="width:4.5rem"><input name="phase" placeholder="Phase" aria-label="Phase" list="phases"><input name="after" placeholder="Waits for, such as T1" aria-label="Waits for"><input name="person" placeholder="Who" aria-label="Who"><input name="due" type="date" aria-label="Due date"><label><input name="milestone" type="checkbox"> Milestone</label><button>Add</button>';
const dl=put('datalist');dl.id='phases';for(const ph of p.phases)if(ph.name){const o=put('option');o.value=ph.name;dl.append(o)}f.append(dl);
f.onsubmit=e=>{e.preventDefault();const d=new FormData(f),ms=d.get('milestone')==='on';send('add',{plan:p.name,text:d.get('text'),days:ms?null:Number(d.get('days')),milestone:ms,phase:String(d.get('phase')).trim()||null,after:String(d.get('after')).split(/[\s,]+/).filter(Boolean),person:String(d.get('person')).split(/[\s,@]+/).filter(Boolean),due:d.get('due')||null})};
card.append(f);return card}
function people(){const box=put('div',null,'people'),names=Object.keys(view.people);if(!names.length)box.append(put('div','Nobody has an open task. Add a name in the Who column.','card empty'));
for(const n of names){const e=view.people[n],d=put('div',null,'card person'),h=put('h3');h.append(avatar(n),'@'+n);d.append(h);
for(const[k,l]of[['now','Working on'],['next','Next'],['late','Late or behind']]){if(!e[k].length)continue;d.append(put('h4',l));const u=put('ul');
for(const t of e[k]){const li=put('li',`${t.id} ${t.text}`,k==='late'?'warn':'');li.append(put('small',`${t.plan} · ${short(t.start)} – ${short(t.finish)} · ${t.progress}%`));u.append(li)}d.append(u)}box.append(d)}return box}
function panel(){const box=$('#panel');box.replaceChildren();const t=picked&&current&&!current.problems&&find(picked);if(!t){picked=null;return}
const top=put('div',null,'top'),h=put('h2',t.id+' '+t.text),x=put('button','×','close');x.type='button';x.setAttribute('aria-label','Close');x.onclick=()=>{picked=null;draw()};top.append(h,x);box.append(top);
box.append(put('div',t.milestone?`Milestone · ${short(t.start_date)}`:`${short(t.start_date)} – ${short(t.finish_date)} · ${t.days} working day${t.days===1?'':'s'}`,'meta'));
const f=flags(t);if(f.length)box.append(put('div',f.join(' · '),'meta'+(trouble(t)?' warn':'')));if(t.base)box.append(put('div',based(t),'meta'+(t.slip>0?' warn':'')));
const row=(label,input)=>{const l=put('label',label);box.append(l,input);return input};
row('Name',field(t,'text','text',{maxLength:300}));row('Who',field({...t,people:t.people.join(' ')},'people','text',{placeholder:'dana lee'}));
const two=put('div',null,'two');const cell=(label,input)=>{const d=put('div');d.append(put('label',label),input);two.append(d)};
if(!t.milestone)cell('Working days',field(t,'days','number',{min:1}));cell('Earliest start',field(t,'start','date'));cell('Due',field(t,'due','date'));if(!t.milestone)cell('Done %',field(t,'progress','number',{min:0,max:100,step:5}));box.append(two);
row('Status',status(t)).style.width='auto';
box.append(put('label','Waits for'));const deps=put('div',null,'deps');for(const a of t.after){const o=find(a),c=put('span',null,'dep');c.append(a+(o?' '+o.text.slice(0,22):''));
if(view.edit){const b=put('button','×');b.type='button';b.setAttribute('aria-label','Stop waiting for '+a);b.onclick=()=>link(t,a,true);c.append(b)}deps.append(c)}
if(!t.after.length)deps.append(put('small','Nothing. It starts when the plan starts.'));box.append(deps);
if(view.edit){const add=put('select');add.setAttribute('aria-label','Add a task to wait for');add.append(put('option','Wait for another task…'));
for(const o of current.tasks)if(o.id!==t.id&&!t.after.includes(o.id)){const op=put('option',o.id+' '+o.text);op.value=o.id;add.append(op)}add.onchange=()=>{if(add.value)link(t,add.value)};box.append(add)}
const notes=put('textarea');notes.rows=4;notes.value=t.notes.join('\n');notes.placeholder='One note on each line';notes.setAttribute('aria-label','Notes of '+t.id);
notes.onchange=()=>change(t,{notes:notes.value.split('\n')});box.append(put('label','Notes'),notes);
// The member confirms on the page: a task that waited for the deleted one then waits for what it waited for.
if(view.edit){const del=put('button','Delete task','delete');del.type='button';del.onclick=()=>{const sure=put('div',null,'sure'),next=current.tasks.filter(o=>o.after.includes(t.id)).map(o=>o.id);
sure.append(put('span',`Delete ${t.id} and its notes?`+(next.length?` ${next.join(', ')} will wait for ${t.after.join(', ')||'nothing'} instead.`:'')));
const yes=put('button','Delete','delete'),no=put('button','Keep');yes.type=no.type='button';yes.onclick=()=>change(t,{delete:true});no.onclick=()=>sure.replaceWith(del);sure.append(yes,no);del.replaceWith(sure);no.focus()};box.append(del)}
if(!view.edit)for(const e of box.querySelectorAll('input,select,textarea'))e.disabled=true}
function draw(){const kept=$('#chart')?.scrollLeft;const pick=$('#plan');pick.replaceChildren();for(const p of view.plans){const o=put('option',p.title);o.value=p.name;pick.append(o)}
current=view.plans.find(p=>p.name===(current&&current.name))||view.plans[0];const main=$('#main');main.replaceChildren();const v=$('#views');v.replaceChildren();
for(const[k,l]of[['chart','Gantt'],['table','Tasks'],['people','People'],['load','Workload']]){const b=put('button',l);b.type='button';b.setAttribute('aria-pressed',mode===k);b.onclick=()=>{mode=k;if(k==='load'||k==='people')picked=null;draw()};v.append(b)}
const facts=$('#facts');facts.textContent='';if(!current){main.append(put('div','No plans yet. Ask your agent to make one.','card empty'));panel();return}pick.value=current.name;
if(current.problems){main.append(put('p','This plan needs a fix. Ask your agent to repair it.','warn'));for(const x of current.problems)main.append(put('div',x.problem+' '+x.text,'warn'));panel();return}
const b=current.baseline,n=b&&Math.abs(b.slip);
// The saved baseline's finish next to the planned one, in working days.
facts.textContent=current.tasks.length?`${short(current.start)} → finish ${short(current.finish)}`+(b?(b.slip?`, was ${short(b.finish)} (${b.slip>0?'+':'−'}${n} working day${n===1?'':'s'})`:', on the baseline'):'')
+` · ${current.working_days} working days · ${current.percent_done??0}% done`:'Starts '+short(current.start);
const own=mode==='chart'||mode==='table';if(own&&current.tasks.length)main.append(summary(current),tools(current));main.append(mode==='chart'?chart(current):mode==='table'?table(current):mode==='load'?load_view():people());
if(!view.edit){facts.textContent='View only · '+facts.textContent;main.querySelector('#new')?.remove();for(const e of main.querySelectorAll('td input,td select'))e.disabled=true}
panel();const c=$('#chart');if(mode==='chart'&&c){if(!draw.scrolled){draw.scrolled=true;c.scrollLeft=Number(c.dataset.today)-120}else if(kept!==undefined)c.scrollLeft=kept}}
let seen='';
/* The agent changes the plan in chat too: read it again every few seconds while the page is seen,
   and draw only when it changed and the member is not typing in a field or dragging a bar. */
async function load(){const r=await fetch('./api/state');const text=await r.text();if(!r.ok)throw new Error((JSON.parse(text||'{}').error)||'The request failed.');if(text===seen)return;seen=text;view=JSON.parse(text);draw()}
const typing=()=>{const a=document.activeElement;return !!a&&!!a.closest('#main,#panel')&&/^(INPUT|SELECT|TEXTAREA)$/.test(a.tagName)};
setInterval(()=>{if(document.visibilityState==='visible'&&!typing()&&!busy)load().catch(()=>{})},4000);
$('#plan').onchange=e=>{current=view.plans.find(p=>p.name===e.target.value);only='all';picked=null;draw()};
addEventListener('keydown',e=>{if(e.key==='Escape'&&picked){picked=null;draw()}});let width=innerWidth;addEventListener('resize',()=>{if((innerWidth<600)!==(width<600)){width=innerWidth;view&&draw()}});
load().catch(e=>note.textContent=e.message);
</script></html>"""


def state(folder, today=None):
    today = datetime.date.fromisoformat(today) if today else datetime.date.today()
    plans = []
    for plan in helper.plans_of(folder):
        plans.append({'name': plan['name'], 'title': plan['title'], 'problems': plan['problems']} if plan['problems']
                     else helper.schedule(plan, today))
    facts = helper.summary(folder, today.isoformat())
    return {'today': today.isoformat(), 'plans': plans, 'people': facts['people'], 'workload': facts['workload']}


def change(folder, value):
    fields = {'text', 'days', 'progress', 'status', 'start', 'due', 'people', 'link', 'unlink', 'notes', 'delete'}
    if type(value) is not dict or not set(value) <= {'plan', 'task', 'digest', *fields}:
        raise ValueError('The change is not valid.')
    changes = {key: value[key] for key in fields if key in value}
    if len(changes) != 1:
        raise ValueError('Make one change at a time.')
    # A line drawn from one bar to another makes that task wait for the first one.
    for key in ('link', 'unlink'):
        if key in changes:
            if type(changes[key]) is not str:
                raise ValueError('Give the task to wait for by its ID.')
            return helper.link(folder, value.get('plan'), value.get('task'), changes[key], remove=key == 'unlink')
    if 'delete' in changes:
        if changes['delete'] is not True:
            raise ValueError('The change is not valid.')
        return helper.remove(folder, value.get('plan'), value.get('task'), expected=value.get('digest'))
    for key in ('people', 'notes'):
        if key in changes and (type(changes[key]) is not list or not all(type(item) is str for item in changes[key])):
            raise ValueError('Give each person as a name.' if key == 'people' else 'Give the notes as lines of text.')
    helper.edit(folder, value.get('plan'), value.get('task'), expected=value.get('digest'), **changes)


def add(folder, value):
    if type(value) is not dict or not set(value) <= {'plan', 'text', 'days', 'milestone', 'after', 'person', 'due', 'phase'}:
        raise ValueError('The task is not valid.')
    after, people = value.get('after') or [], value.get('person') or []
    if type(after) is not list or type(people) is not list or not all(type(item) is str for item in after + people):
        raise ValueError('The task is not valid.')
    days = value.get('days')
    if days is not None and type(days) is not int:
        raise ValueError('Days is a whole number.')
    helper.add(folder, value.get('plan'), value.get('text'), days=days, milestone=value.get('milestone') is True,
               after=after, due=value.get('due'), people=people, phase=value.get('phase'))


def server(port, folder):
    folder = Path(folder).resolve()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Do not log request content.

        def reply(self, code, value, html=False):
            data = value.encode() if html else json.dumps(value, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'text/html; charset=utf-8' if html else 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)

        def level(self):
            return 'edit' if self.headers.get(OWNER) == '1' else self.headers.get(ACCESS)

        def allowed(self, change=False):
            if self.level() == 'edit' or self.level() == 'view' and not change:
                return True
            self.reply(403, {'error': 'You can view these plans, not change them.' if self.level() == 'view'
                             else 'Only the owner of these plans can open this app.'})
            return False

        def do_GET(self):
            if not self.allowed():
                return
            path = urlsplit(self.path).path
            if path == '/':
                return self.reply(200, PAGE, html=True)
            if path == '/api/state':
                try:
                    return self.reply(200, {**state(folder), 'edit': self.level() == 'edit'})
                except (OSError, UnicodeError, ValueError):
                    return self.reply(500, {'error': 'The plans could not be read.'})
            self.reply(404, {'error': 'Not found.'})

        def do_POST(self):
            if not self.allowed(True):
                return
            path = urlsplit(self.path).path
            if path not in ('/api/change', '/api/add') or self.headers.get('X-Plan-Request') != '1':
                return self.reply(404, {'error': 'Not found.'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 1 <= length <= BODY_LIMIT:
                    return self.reply(413, {'error': 'The change is too long.'})
                (change if path == '/api/change' else add)(folder, json.loads(self.rfile.read(length)))
                self.reply(200, {'saved': True})
            except LookupError as error:
                self.reply(409, {'error': str(error)})
            except (ValueError, OSError, UnicodeError) as error:
                self.reply(400, {'error': str(error) if type(error) is ValueError else 'The change was not saved.'})

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def reload_when_replaced(paths, interval=5.0):
    """Restart with the same arguments once an agent replaces these helper files.

    An agent copies a new skill revision's helpers over the old ones, but a running app keeps
    the code it loaded. Restart only when the copies stay unchanged for one more interval and
    compile, so a half-written or broken copy leaves the running app as it is."""
    import os
    import sys
    import threading

    def stamp():
        return tuple((path.stat().st_mtime_ns, path.stat().st_size) for path in paths)

    stop = threading.Event()

    def watch():
        seen = stamp()
        while not stop.wait(interval):
            try:
                now = stamp()
                if now == seen:
                    continue
                if stop.wait(interval) or stamp() != now:
                    continue
                for path in paths:
                    compile(path.read_bytes(), str(path), 'exec')
            except (OSError, SyntaxError, ValueError):
                continue
            seen = now
            os.execv(sys.executable, [sys.executable, *sys.argv])

    threading.Thread(target=watch, daemon=True).start()
    return stop


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--folder', required=True)
    arguments = parser.parse_args()
    here = Path(__file__).resolve().parent
    reload_when_replaced([Path(__file__).resolve(), here / 'plan.py'])
    server(arguments.port, arguments.folder).serve_forever()
