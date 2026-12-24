/* Mermaid diagrams for the Markdown file preview (owner, 2026-10-20; ADR 0145 amendment).
 * This module is built as its own chunk by vite.workers.config.ts (--mode mermaid), and the page loads it only
 * when a previewed document has a `mermaid` block. The diagram source is untrusted: a bot, a web
 * page it read, or another person may have written it. Mermaid runs in strict mode with text
 * labels, its own sanitiser, and no click callbacks; a diagram may not change those settings.
 * The returned SVG is checked again here and shown only as an image (a data URL in an <img>),
 * so it never becomes part of the page's DOM and the browser loads nothing it names.
 * These are application guards in the page; the image rule is the browser's own control. */
import mermaid from 'mermaid';

export type Palette = {
  background: string; surface: string; surfaceActive: string; text: string; muted: string;
  line: string; lineSoft?: string; accent: string; accentBg?: string; onAccent: string; dark: boolean;
  series?: string[]; seriesBg?: string[];
};
export type Drawing = {url: string; width: number; height: number; alt: string};

export const MAX_SOURCE = 50000;
// Text that the page measures and the image draws with the same local fonts: a web font of the
// page is not available inside an image, so a page font would leave labels the wrong width.
const FONT = 'ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif';
// Keys a `%%{init}%%` directive or front matter in the source may not change.
const SECURE = ['secure', 'securityLevel', 'startOnLoad', 'maxTextSize', 'maxEdges', 'suppressErrorRendering',
  'htmlLabels', 'theme', 'themeVariables', 'themeCSS', 'fontFamily', 'altFontFamily', 'darkMode', 'dompurifyConfig',
  'layout', 'elk', 'look', 'handDrawnSeed', 'deterministicIds', 'deterministicIDSeed', 'arrowMarkerAbsolute',
  'legacyMathML', 'forceLegacyMathML', 'fontSize'];

function configure(palette: Palette) {
  const p = palette;
  const s = p.series?.length === 6 ? p.series : [p.accent, p.muted, p.line, p.accent, p.muted, p.line];
  const bg = p.seriesBg?.length === 6 ? p.seriesBg : [p.surface, p.surfaceActive, p.surface, p.surfaceActive, p.surface, p.surfaceActive];
  mermaid.initialize({
    startOnLoad: false, securityLevel: 'strict', htmlLabels: false,
    flowchart: {htmlLabels: false, curve: 'basis', nodeSpacing: 44, rankSpacing: 52, padding: 14},
    sequence: {actorMargin: 48, boxMargin: 10, messageMargin: 36, mirrorActors: false},
    suppressErrorRendering: true, maxTextSize: MAX_SOURCE, maxEdges: 500, secure: SECURE,
    // Mermaid 12 lays out with ELK by default, a 1.4 MB chunk; dagre draws the same diagrams from a smaller one.
    layout: 'dagre', theme: 'base', darkMode: p.dark, fontFamily: FONT,
    themeCSS: [
      '.node rect, .node polygon, .actor { stroke-width: 1.4px; }',
      '.node rect { rx: 8px; ry: 8px; }',
      '.cluster rect { rx: 10px; ry: 10px; stroke-dasharray: 4 3; }',
      '.edgePath .path { stroke-width: 1.5px; }',
    ].join(' '),
    themeVariables: {
      darkMode: p.dark, fontFamily: FONT, fontSize: '14px', background: p.background,
      primaryColor: p.surface, primaryTextColor: p.text, primaryBorderColor: p.accent,
      secondaryColor: bg[1], secondaryTextColor: p.text, secondaryBorderColor: s[1],
      tertiaryColor: bg[2], tertiaryTextColor: p.text, tertiaryBorderColor: s[2],
      mainBkg: p.surface, nodeBorder: p.accent, nodeTextColor: p.text, textColor: p.text, titleColor: p.text,
      lineColor: p.muted, defaultLinkColor: p.muted, edgeLabelBackground: p.background,
      clusterBkg: p.accentBg || p.surfaceActive, clusterBorder: p.line,
      actorBkg: p.surface, actorBorder: p.accent, actorTextColor: p.text, actorLineColor: p.muted,
      signalColor: p.text, signalTextColor: p.text, labelBoxBkgColor: p.surface, labelBoxBorderColor: p.line,
      labelTextColor: p.text, loopTextColor: p.text, noteBkgColor: bg[1], noteTextColor: p.text,
      noteBorderColor: s[1], activationBkgColor: p.surfaceActive, activationBorderColor: p.accent,
      sequenceNumberColor: p.onAccent, errorBkgColor: p.surface, errorTextColor: p.text,
      cScale0: bg[0], cScale1: bg[1], cScale2: bg[2], cScale3: bg[3], cScale4: bg[4], cScale5: bg[5],
      cScalePeer0: s[0], cScalePeer1: s[1], cScalePeer2: s[2], cScalePeer3: s[3], cScalePeer4: s[4], cScalePeer5: s[5],
      cScaleLabel0: p.text, cScaleLabel1: p.text, cScaleLabel2: p.text, cScaleLabel3: p.text, cScaleLabel4: p.text, cScaleLabel5: p.text,
      pie1: s[0], pie2: s[1], pie3: s[2], pie4: s[3], pie5: s[4], pie6: s[5],
      pieStrokeColor: p.background, pieOuterStrokeColor: p.line,
      pieTitleTextColor: p.text, pieSectionTextColor: p.text, pieLegendTextColor: p.text,
      git0: s[0], git1: s[1], git2: s[2], git3: s[3], git4: s[4], git5: s[5],
    },
  });
}

/* A second check of Mermaid's output. Nothing that runs, links or loads stays: scripts, frames,
 * images, links (their text stays), animation that could set an attribute, event attributes,
 * any reference that is not to the drawing itself, and style rules that import or load. */
const DROP = new Set(['script', 'iframe', 'object', 'embed', 'image', 'img', 'audio', 'video', 'source', 'link',
  'meta', 'base', 'animate', 'set', 'animatemotion', 'animatetransform', 'discard', 'handler', 'listener', 'form', 'input',
  'button', 'textarea', 'select']);
function clean(svg: SVGSVGElement) {
  for (const node of [...svg.querySelectorAll('*')]) {
    const name = node.localName.toLowerCase();
    if (DROP.has(name)) {node.remove(); continue;}
    if (name === 'a') {node.replaceWith(...node.childNodes); continue;}
    if (name === 'style') {
      node.textContent = (node.textContent || '').replace(/@import[^;]*;?/gi, '').replace(/url\(\s*(?!['"]?#)[^)]*\)/gi, 'none');
      continue;
    }
    for (const attribute of [...node.attributes]) cleanAttribute(node, attribute);
  }
  for (const attribute of [...svg.attributes]) cleanAttribute(svg, attribute);
}
function cleanAttribute(node: Element, attribute: Attr) {
  const name = attribute.name.toLowerCase(), value = attribute.value;
  if (name.startsWith('on') || /javascript:|vbscript:|data:text/i.test(value)
      || ((name === 'href' || name.endsWith(':href') || name === 'src') && !value.startsWith('#'))
      || /url\(\s*(?!['"]?#)/i.test(value)) node.removeAttribute(attribute.name);
}

function labels(svg: SVGSVGElement) {
  const seen = new Set<string>();
  for (const text of svg.querySelectorAll('text')) {
    const value = (text.textContent || '').replace(/\s+/g, ' ').trim();
    if (value) seen.add(value);
  }
  const joined = [...seen].join(', ');
  return joined.length > 400 ? joined.slice(0, 399) + '…' : joined;
}

let queue: Promise<unknown> = Promise.resolve(), serial = 0;

/** One diagram as an image. Diagrams draw one at a time, because Mermaid's settings are global. */
export function draw(source: string, palette: Palette): Promise<Drawing> {
  const run = queue.then(() => drawNow(source, palette));
  queue = run.catch(() => undefined);
  return run;
}

async function drawNow(source: string, palette: Palette): Promise<Drawing> {
  if (source.length > MAX_SOURCE) throw new Error('Diagram too long.');
  configure(palette);
  const id = `md-mermaid-${++serial}`;
  let svg: string;
  try {({svg} = await mermaid.render(id, source));}
  finally {for (const stale of [id, 'd' + id, 'i' + id]) document.getElementById(stale)?.remove();}
  // Mermaid writes its SVG as HTML markup. An inert parsed document runs and loads nothing; the
  // drawing then serialises as XML for the image.
  const parsed = new DOMParser().parseFromString(svg, 'text/html');
  const root = parsed.body.firstElementChild as SVGSVGElement | null;
  if (!root || root.localName !== 'svg' || parsed.body.childElementCount !== 1) throw new Error('Diagram output is not SVG.');
  clean(root);
  // Mermaid sizes the drawing to its container; the image takes its own size from the view box.
  const box = (root.getAttribute('viewBox') || '').trim().split(/[\s,]+/).map(Number);
  const width = Math.ceil(box[2] || 0), height = Math.ceil(box[3] || 0);
  if (!(width > 0 && height > 0)) throw new Error('Diagram has no size.');
  root.setAttribute('width', String(width));
  root.setAttribute('height', String(height));
  root.removeAttribute('style');
  const text = labels(root);
  const markup = new XMLSerializer().serializeToString(root);
  return {url: 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(markup), width, height,
    alt: text ? `Diagram: ${text}` : 'Diagram'};
}
