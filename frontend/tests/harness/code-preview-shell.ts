/* docs/editions.md: the chat file cards of code-preview.spec.ts. The specs of an extension
 * package use them too, and import test and expect from this file. */
import {type Page} from '@playwright/test';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {offerSlots} from './app-shell';
export {test, expect, type Page} from '@playwright/test';

export const root = resolve(import.meta.dirname, '../../..');
export const assets = resolve(root, 'tenancy/static/tenancy/chat-assets');
export const bundle = readFileSync(resolve(root, 'tenancy/templates/tenancy/chat_assets.html'), 'utf8').match(/chat-assets\/([^']+)/)![1];
export type File = {name: string; type?: string; text?: string; data?: Buffer; size?: number};
export const turn = {message: '00000000-0000-4000-8000-000000000001', cursor: 1, run: '10000000-0000-4000-8000-000000000001',
  text: 'Show me the files', chunks: ['Here they are.'], state: 'completed', outcome: 'completed', actions: []};

const textAssetCache = new Map<string, string>();
const bufferAssetCache = new Map<string, Buffer>();
const readTextAsset = (path: string) => {
  let cached = textAssetCache.get(path);
  if (cached === undefined) {
    cached = readFileSync(path, 'utf8');
    textAssetCache.set(path, cached);
  }
  return cached;
};
const readBufferAsset = (path: string) => {
  let cached = bufferAssetCache.get(path);
  if (cached === undefined) {
    cached = readFileSync(path);
    bufferAssetCache.set(path, cached);
  }
  return cached;
};

/** A chat whose one answer shows each file. The chat bundle loads the highlighter worker from the static chat assets. */
export async function chatFiles(page: Page, files: File[], {width = 1280, theme = 'graphite', stallWorker = false, fakeWorker = '', pages = false, silentFirstPage = false} = {}) {
  await page.setViewportSize({width, height: 900});
  if (stallWorker || fakeWorker) await page.clock.install();
  const outside: string[] = [], chunks: string[] = [];
  // A page that the test opened before can still send requests, which are not requests of this view.
  await page.goto('about:blank');
  page.context().on('request', request => { if (!request.url().startsWith('https://chat.test/') && !/^(data|blob):/.test(request.url())) outside.push(request.url()); });
  await page.context().route(/^https:\/\/(?!chat\.test\/)/, route => { outside.push(route.request().url()); return route.abort(); });
  await page.route('https://chat.test/**', route => route.fulfill({contentType: 'text/html', body: `<!doctype html><html data-theme="${theme}"><head>
    <meta name="viewport" content="width=device-width, initial-scale=1"></head><body><div id="app" class="app"><main class="chat">
    <section id="bots" class="thread"><div id="chat-history"></div></section></main></div></body></html>`}));
  await page.route('https://chat.test/static/tenancy/chat-assets/**', route => {
    const path = decodeURIComponent(new URL(route.request().url()).pathname).slice('/static/tenancy/chat-assets/'.length);
    const local = resolve(assets, path);
    if (!local.startsWith(assets + '/')) return route.fulfill({status: 404});
    chunks.push(path);
    // ADR 0224: the page frame has an opaque origin, so its modules need the edge's CORS answer.
    try { return route.fulfill({contentType: path.endsWith('.css') ? 'text/css' : 'text/javascript', body: readBufferAsset(local),
      headers: {'Access-Control-Allow-Origin': '*'}}); }
    catch (_) { return route.fulfill({status: 404}); }
  });
  // A worker script that never arrives while stalled: the request stays open.
  let stalled = stallWorker;
  if (stallWorker) await page.route(/\/chat-assets\/code\/worker-/, route => stalled ? new Promise(() => {}) : route.fallback());
  let frames = 0;
  await page.route('https://chat.test/pages/frame/', route => route.fulfill(
    silentFirstPage && ++frames === 1 ? {...pageFrame(), body: '<div id="page"></div>'} : pageFrame()));
  await page.route('https://chat.test/files/run-frame/', route => route.fulfill(htmlFrame()));
  await page.goto('https://chat.test/');
  for (const sheet of ['home.css', 'appearance.css']) await page.addStyleTag({content: readTextAsset(resolve(root, 'tenancy/static/tenancy', sheet))});
  // The bare page has no rail or panes; the chat column takes the window's width, as the chat does.
  await page.addStyleTag({content: '.app{display:block}'});
  // Count the highlighter workers that the page starts.
  await page.evaluate(() => {
    const w = window as any, Base = w.Worker;
    w.codeWorkers = 0; w.codeWorkersAlive = 0; w.codeWorkersAtOnce = 0;
    w.Worker = class extends Base {
      code: boolean;
      constructor(url: string, options?: WorkerOptions) {
        super(url, options);
        this.code = options?.name === 'code-preview';
        if (this.code) { w.codeWorkers++; w.codeWorkersAtOnce = Math.max(w.codeWorkersAtOnce, ++w.codeWorkersAlive); }
      }
      postMessage(message: unknown, transfer?: any) { if (this.code) w.codeJobs = (w.codeJobs || 0) + 1; super.postMessage(message, transfer); }
      terminate() { if (this.code) { this.code = false; w.codeWorkersAlive--; } super.terminate(); }
    };
  });
  // A stand-in highlighter that loads and then fails on each job, or never answers.
  if (fakeWorker) await page.evaluate(mode => {
    const w = window as any, Real = w.Worker;
    w.fakeMode = mode;
    w.Worker = function (url: string, options?: WorkerOptions) {
      if (options?.name !== 'code-preview') return new Real(url, options);
      w.codeWorkers++;
      const fake: any = {terminate() {}, postMessage(job: {text: string}) {
        w.codeJobs = (w.codeJobs || 0) + 1;
        if (w.fakeMode === 'crash') queueMicrotask(() => fake.onerror?.(new ErrorEvent('error')));
        if (w.fakeMode === 'ok') queueMicrotask(() => fake.onmessage?.({data: {ok: true, parts: [[2, job.text]]}}));
      }};
      if (w.fakeMode !== 'noload') queueMicrotask(() => fake.onmessage?.({data: {ready: true}}));
      return fake;
    };
  }, fakeWorker);
  await page.addScriptTag({content: readTextAsset(resolve(assets, bundle))});
  // docs/editions.md (amendment of 2026-11-26): the page offers the slot entries of the server, as the standalone shell does.
  await offerSlots(page);
  // ADR 0224: the shell's answer on interactive pages, as app.tsx sets it.
  if (pages) await page.evaluate(() => (window as any).PlatformChatView.setPagesAllowed(true));
  // Every file the answer shows, with a running id; showAll mounts the view once and updates it after.
  const shown: ReturnType<typeof toShown> = [];
  const toShown = (list: File[], offset: number) => list.map((file, i) => {
    const data = file.data ?? Buffer.from(file.text ?? '', 'utf8');
    return {id: `40000000-0000-4000-8000-${String(offset + i).padStart(12, '0')}`, name: file.name, type: file.type ?? 'text/plain',
      size: file.size ?? data.length, data: data.toString('base64')};
  });
  const showAll = async (list: File[]) => {
    shown.push(...toShown(list, shown.length));
    await page.evaluate(([t, shown]) => {
      const w = window as any;
      const bytes = Object.fromEntries(shown.map(file => [file.id, Uint8Array.from(atob(file.data), c => c.charCodeAt(0))]));
      const byId = Object.fromEntries(shown.map(file => [file.id, file]));
      w.platformFileRead = async (source: {file: string}) => ({data: bytes[source.file].buffer.slice(0), type: byId[source.file].type, name: byId[source.file].name});
      w.view ??= w.PlatformChatView.mount(document.querySelector('#chat-history'), {actions: {retry() {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}}, loadOlder: async () => {}});
      w.view.update('one', [{...t, shown: shown.map(({data, ...file}) => ({...file, title: file.name}))}], false);
    }, [turn, shown] as const);
  };
  await showAll(files);
  // More shown files in the same answer, read like the first ones.
  const more = showAll;
  // The held worker script request is served from now on.
  const release = () => { stalled = false; };
  return {card: (name: string) => page.getByRole('region', {name: `File ${name}`}), outside, chunks, more, release};
}

/** ADR 0224: the page frame document from its Django templates, with the view's policy for this origin. */
export function pageFrame() {
  const template = (name: string) => readFileSync(resolve(root, 'tenancy/templates/tenancy', name), 'utf8')
    .replace('{% load static %}', '').replace(/\{% static '([^']+)' %\}/g, 'https://chat.test/static/$1');
  const importmap = template('page_runtime.html').trim();
  const body = template('page_frame.html').replace('{{ importmap|safe }}', importmap)
    .replace('{% include "tenancy/page_frame_assets.html" %}', template('page_frame_assets.html'));
  const hash = createHash('sha256').update(importmap).digest('base64');
  return {contentType: 'text/html', body, headers: {'Content-Security-Policy': `sandbox allow-scripts; default-src 'none'; `
    + `script-src 'self' https://chat.test blob: 'sha256-${hash}'; style-src 'self' https://chat.test 'unsafe-inline'; img-src data: blob:; `
    + `font-src data:; connect-src 'none'; frame-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'`}};
}

// ADR 0224: a kept page package. The modules are what the host's compiler writes for a TSX page.
export const PAGE = 'application/vnd.agent-platform.page+json';
export const REVENUE = `import { jsx as _jsx, jsxs as _jsxs } from "react/jsx-runtime";
import { useEffect, useState } from 'react';
import { AreaChart, BarChart, Button, Callout, Card, DonutChart, FlowDiagram, Grid, Heatmap, JumpNav, Page, Progress, Scatter3D, ScatterChart, Section, SegmentedControl, Select, Slider, Sparkline, Surface3D, Table, usePageData } from 'page-kit';
export default function Revenue() {
    const { rows } = usePageData();
    const [region, setRegion] = useState('All');
    const [selectedNode, setSelectedNode] = useState('ingest');
    const [threshold, setThreshold] = useState(50);
    const [mode, setMode] = useState('overview');
    const [clicks, setClicks] = useState(0);
    const [network, setNetwork] = useState('pending');
    let cookie = 'readable';
    try { void document.cookie; } catch { cookie = 'blocked'; }
    useEffect(() => { fetch('https://chat.test/chat/api/history').then(() => setNetwork('open'), () => setNetwork('blocked')); }, []);
    const webrtc = typeof RTCPeerConnection === 'undefined' ? 'none' : 'present';
    return _jsxs(Page, { title: "Revenue", children: [_jsx("p", { children: \`cookie \${cookie} · network \${network} · webrtc \${webrtc}\` }),
        _jsx(JumpNav, { items: [{ id: 'sec-pipeline', label: 'Pipeline' }, { id: 'sec-table', label: 'Table' }] }),
        _jsx(Callout, { title: "Artifact check", tone: "good", children: "Rendered with page-kit v1." }),
        _jsxs(Grid, { columns: 2, children: [
            _jsxs(Card, { title: \`Node: \${selectedNode}\`, subtitle: \`Threshold \${threshold}% · clicks \${clicks}\`,
                action: _jsx(Button, { size: "sm", variant: "secondary", onClick: () => setClicks(c => c + 1), children: "Step" }),
                children: [_jsx(Progress, { label: "Readiness", value: threshold, showValue: true, tone: "good" }),
                    _jsx(Sparkline, { label: "Trend", values: [12, 18, 15, 24] })] }),
            _jsxs(Card, { title: "Controls", children: [
                _jsx(SegmentedControl, { label: "View", value: mode, options: [{value: 'overview', label: 'Overview'}, {value: 'detail', label: 'Detail'}], onChange: setMode }),
                _jsx(Slider, { label: "Threshold", value: threshold, min: 0, max: 100, step: 10, onChange: setThreshold })] })] }),
        _jsx(Section, { id: "sec-pipeline", title: "Pipeline flow", children:
            _jsx(FlowDiagram, { title: "Pipeline", direction: "LR", selectedId: selectedNode, onSelectNode: setSelectedNode,
                groups: [{id: 'core', label: 'Core', tone: 'blue'}],
                nodes: [{id: 'ingest', label: 'Ingest', subtitle: 'CSV + API', tone: 'ink', group: 'core'},
                    {id: 'ingest', label: 'Ingest Duplicate', subtitle: 'Ignored', tone: 'neutral', group: 'core'},
                    {id: 'model', label: 'Model', subtitle: 'Scoring', tone: 'green', group: 'core', badge: 'live'}],
                edges: [{from: 'ingest', to: 'model', label: 'Street settlement'}] }) }),
        _jsxs(Section, { id: "sec-table", title: "Breakdown", children: [
            _jsx(Select, { label: "Region", value: region, options: ['All', 'EU', 'US'], onChange: setRegion }),
            _jsx(Table, { rows: region === 'All' ? rows : rows.filter(r => r.region === region), columns: [{ key: 'region' }, { key: 'revenue' }],
                wrap: true, rowTone: (r) => r.region === 'US' ? 'total' : undefined })] }),
        _jsx(BarChart, { title: "Quarter", labels: ['Q1', 'Q2'], series: [{ label: 'Actual', values: [120, 195] }, { label: 'Target', values: [100, 180] }] }),
        _jsx(AreaChart, { title: "Growth", labels: ['Q1', 'Q2'], stacked: true, series: [{ label: 'North', values: [40, 65] }, { label: 'South', values: [80, 130] }] }),
        _jsx(DonutChart, { title: "Mix", centerLabel: "Total", items: [{ label: 'EMEA', value: 195 }, { label: 'AMER', value: 340 }] }),
        _jsx(ScatterChart, { title: "Spend", xLabel: "month", series: [{ label: 'EU', x: [1, 2, 3], y: [5, 7, 6] }, { label: 'US', x: [1, 2], y: [9, 8] }] }),
        _jsx(Heatmap, { title: "Correlation", rows: ['a', 'b'], columns: ['a', 'b'], scale: 'diverging', values: [[1, -0.5], [null, 1]] }),
        _jsx(Surface3D, { title: "Plane", x: [0, 1, 2, 3], y: [0, 1, 2, 3], z: [0, 1, 2, 3].map(y => [0, 1, 2, 3].map(x => 1 + x + 2 * y)), zLabel: "z" }),
        _jsx(Scatter3D, { title: "Points", series: [{ label: 'grid', x: [0, 1, 2], y: [0, 1, 2], z: [1, 4, 7] }] })] });
}`;
export const pagePackage = (module: string) => JSON.stringify({page: 1, title: 'Revenue', runtime: 1, module,
  source: 'export default function Revenue() { const {rows} = usePageData(); }',
  data: {rows: [{region: 'EU', revenue: 120}, {region: 'US', revenue: 340}, {region: 'EU', revenue: 75}]}});

/** The frame document for a member-started HTML file, with the view's policy. */
export function htmlFrame() {
  const bootstrap = readFileSync(resolve(root, 'tenancy/static/tenancy/html-frame.js'), 'utf8');
  const body = readFileSync(resolve(root, 'tenancy/templates/tenancy/html_frame.html'), 'utf8')
    .replace('{% load static %}', '').replace(/<script src=.*?<\/script>/, () => `<script>${bootstrap}</script>`);
  return {contentType: 'text/html', body, headers: {'Content-Security-Policy': `sandbox allow-scripts; default-src 'none'; `
    + `script-src 'self' https://chat.test blob: 'unsafe-inline' 'unsafe-eval'; style-src 'self' https://chat.test 'unsafe-inline'; img-src data: blob:; `
    + `font-src data:; connect-src 'none'; frame-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'`}};
}
