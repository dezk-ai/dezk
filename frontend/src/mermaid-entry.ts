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
  line: string; accent: string; onAccent: string; dark: boolean;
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
  mermaid.initialize({
    startOnLoad: false, securityLevel: 'strict', htmlLabels: false, flowchart: {htmlLabels: false},
    suppressErrorRendering: true, maxTextSize: MAX_SOURCE, maxEdges: 500, secure: SECURE,
    // Mermaid 12 lays out with ELK by default, a 1.4 MB chunk; dagre draws the same diagrams from a smaller one.
    layout: 'dagre', theme: 'base', darkMode: p.dark, fontFamily: FONT,
    themeVariables: {
      darkMode: p.dark, fontFamily: FONT, fontSize: '14px', background: p.background,
      primaryColor: p.surface, primaryTextColor: p.text, primaryBorderColor: p.accent,
      secondaryColor: p.surfaceActive, secondaryTextColor: p.text, secondaryBorderColor: p.line,
      tertiaryColor: p.background, tertiaryTextColor: p.text, tertiaryBorderColor: p.line,
      mainBkg: p.surface, nodeBorder: p.accent, nodeTextColor: p.text, textColor: p.text, titleColor: p.text,
      lineColor: p.muted, defaultLinkColor: p.muted, edgeLabelBackground: p.background,
      clusterBkg: p.background, clusterBorder: p.line,
      actorBkg: p.surface, actorBorder: p.accent, actorTextColor: p.text, actorLineColor: p.muted,
      signalColor: p.text, signalTextColor: p.text, labelBoxBkgColor: p.surface, labelBoxBorderColor: p.line,
      labelTextColor: p.text, loopTextColor: p.text, noteBkgColor: p.surfaceActive, noteTextColor: p.text,
      noteBorderColor: p.line, activationBkgColor: p.surfaceActive, activationBorderColor: p.accent,
      sequenceNumberColor: p.onAccent, errorBkgColor: p.surface, errorTextColor: p.text,
      // Pie slices alternate the accent with quieter tokens, so neighbours differ in every scheme.
      pie1: p.accent, pie2: p.muted, pie3: p.surfaceActive, pie4: p.line, pieStrokeColor: p.background, pieOuterStrokeColor: p.line,
      pieTitleTextColor: p.text, pieSectionTextColor: p.text, pieLegendTextColor: p.text,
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
