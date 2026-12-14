/* Zero-dependency frontend architecture guard for frontend/src.
 * Checks all .ts/.tsx modules under frontend/src (excluding .d.ts) for:
 *   1. Circular imports (Tarjan SCC across static import/export-from, side-effect import, and dynamic import).
 *   2. Direct Open -> Enterprise imports (any import specifier or resolved path naming dezk_enterprise).
 * Claim discipline: this is a static build/packaging guard, not a security boundary. */
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const ROOT = path.dirname(fileURLToPath(import.meta.url));
const SRC_DIR = path.join(ROOT, 'src');

function collectModules(dir) {
  const files = [];
  for (const entry of fs.readdirSync(dir, {withFileTypes: true})) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      files.push(...collectModules(full));
    } else if (/\.tsx?$/.test(entry.name) && !entry.name.endsWith('.d.ts')) {
      files.push(full);
    }
  }
  return files.sort();
}

/* Strip block and line comments in a single string-aware pass (preserving line numbers).
 * Tracks single-quoted strings, double-quoted strings (capped at newline so JSX text
 * apostrophes never swallow later lines), and template literals (including `${...}`
 * interpolations) before recognizing `/*` or `//` comment starts. */
function stripComments(source) {
  let out = '';
  let i = 0;
  const n = source.length;
  // Stack of brace depths for nested `${...}` expressions inside template literals.
  const templateBraceDepths = [];

  while (i < n) {
    const ch = source[i];
    const next = i + 1 < n ? source[i + 1] : '';

    // Single- or double-quoted string literal (single-line; resets on unescaped newline for JSX text safety).
    if (ch === '\'' || ch === '"') {
      const quote = ch;
      out += ch;
      i++;
      while (i < n) {
        const c = source[i];
        out += c;
        i++;
        if (c === '\\' && i < n) {
          out += source[i];
          i++;
        } else if (c === quote || c === '\n') {
          break;
        }
      }
      continue;
    }

    // Template literal or continuation after `}` closing a `${...}` interpolation.
    if (ch === '`') {
      out += ch;
      i++;
      while (i < n) {
        const c = source[i];
        if (c === '\\' && i + 1 < n) {
          out += c + source[i + 1];
          i += 2;
        } else if (c === '$' && source[i + 1] === '{') {
          out += '${';
          i += 2;
          templateBraceDepths.push(0);
          break;
        } else if (c === '`') {
          out += c;
          i++;
          break;
        } else {
          out += c;
          i++;
        }
      }
      continue;
    }

    // Track braces when inside a template literal `${...}` expression.
    if (templateBraceDepths.length > 0) {
      if (ch === '{') {
        templateBraceDepths[templateBraceDepths.length - 1]++;
        out += ch;
        i++;
        continue;
      }
      if (ch === '}') {
        const depth = templateBraceDepths[templateBraceDepths.length - 1];
        out += ch;
        i++;
        if (depth === 0) {
          templateBraceDepths.pop();
          // Resume scanning the enclosing template literal.
          while (i < n) {
            const c = source[i];
            if (c === '\\' && i + 1 < n) {
              out += c + source[i + 1];
              i += 2;
            } else if (c === '$' && source[i + 1] === '{') {
              out += '${';
              i += 2;
              templateBraceDepths.push(0);
              break;
            } else if (c === '`') {
              out += c;
              i++;
              break;
            } else {
              out += c;
              i++;
            }
          }
        } else {
          templateBraceDepths[templateBraceDepths.length - 1] = depth - 1;
        }
        continue;
      }
    }

    // Block comment `/* ... */` (preserve newlines).
    if (ch === '/' && next === '*') {
      out += '  ';
      i += 2;
      while (i < n) {
        if (source[i] === '*' && source[i + 1] === '/') {
          out += '  ';
          i += 2;
          break;
        }
        out += source[i] === '\n' ? '\n' : ' ';
        i++;
      }
      continue;
    }

    // Line comment `// ...` (ignore escaped slash in regex like `\/` or URL scheme `://`).
    if (ch === '/' && next === '/') {
      const prev = i > 0 ? source[i - 1] : '';
      if (prev !== '\\' && prev !== ':') {
        while (i < n && source[i] !== '\n') {
          out += ' ';
          i++;
        }
        continue;
      }
    }

    out += ch;
    i++;
  }
  return out;
}

/* Extract static import/export-from, side-effect import, and dynamic/type import('...') specifiers. */
function extractSpecifiers(source) {
  const cleaned = stripComments(source);
  const specs = new Set();

  // Static import / export ... from 'spec' (including type imports/exports and multiline braces)
  const fromRe = /(?:^|[\n;])[ \t]*(?:import|export)[ \t]+(?:type[ \t]+)?(?:\*(?:[ \t]+as[ \t]+[\w$]+)?|[\w$]+(?:[ \t]*,[ \t]*(?:\{[^;'"`]*\}|\*[ \t]+as[ \t]+[\w$]+))?|\{[^;'"`]*\})[ \t]*from[ \t]*['"]([^'"\r\n]+)['"]/g;
  for (const match of cleaned.matchAll(fromRe)) specs.add(match[1]);

  // Side-effect import: import 'spec'
  const sideEffectRe = /(?:^|[\n;])[ \t]*import[ \t]*['"]([^'"\r\n]+)['"]/g;
  for (const match of cleaned.matchAll(sideEffectRe)) specs.add(match[1]);

  // Dynamic import('spec') and TypeScript import('spec') type queries
  const dynamicRe = /(?<![.\w$])import\s*\(\s*['"]([^'"\r\n]+)['"]\s*(?:,|\))/g;
  for (const match of cleaned.matchAll(dynamicRe)) specs.add(match[1]);

  return [...specs].sort();
}

function resolveRelative(fromFile, specifier, knownFiles) {
  if (!specifier.startsWith('.')) return null;
  const base = path.resolve(path.dirname(fromFile), specifier);
  const candidates = [
    base,
    base.replace(/\.(?:[cm]?js|jsx)$/, '.ts'),
    base.replace(/\.(?:[cm]?js|jsx)$/, '.tsx'),
    `${base}.ts`,
    `${base}.tsx`,
    path.join(base, 'index.ts'),
    path.join(base, 'index.tsx'),
  ];
  for (const candidate of candidates) {
    if (knownFiles.has(candidate)) return candidate;
  }
  return null;
}

/* Tarjan's strongly connected components algorithm. */
function findCycles(nodes, edges) {
  let index = 0;
  const indices = new Map();
  const lowlink = new Map();
  const onStack = new Set();
  const stack = [];
  const cycles = [];

  function strongConnect(v) {
    indices.set(v, index);
    lowlink.set(v, index);
    index++;
    stack.push(v);
    onStack.add(v);

    for (const w of edges.get(v) ?? []) {
      if (!indices.has(w)) {
        strongConnect(w);
        lowlink.set(v, Math.min(lowlink.get(v), lowlink.get(w)));
      } else if (onStack.has(w)) {
        lowlink.set(v, Math.min(lowlink.get(v), indices.get(w)));
      }
    }

    if (lowlink.get(v) === indices.get(v)) {
      const component = [];
      for (;;) {
        const w = stack.pop();
        onStack.delete(w);
        component.push(w);
        if (w === v) break;
      }
      if (component.length > 1 || (component.length === 1 && (edges.get(v)?.has(v) ?? false))) {
        cycles.push(component.sort());
      }
    }
  }

  for (const node of nodes) {
    if (!indices.has(node)) strongConnect(node);
  }
  return cycles;
}

/* Build a readable closed loop inside an SCC for failure diagnostics. */
function sampleCyclePath(component, edges) {
  const members = new Set(component);
  const start = component[0];
  const queue = [[start]];
  const visited = new Set();
  while (queue.length > 0) {
    const chain = queue.shift();
    const last = chain[chain.length - 1];
    for (const next of edges.get(last) ?? []) {
      if (!members.has(next)) continue;
      if (next === start) return [...chain, start];
      if (!visited.has(next)) {
        visited.add(next);
        queue.push([...chain, next]);
      }
    }
  }
  return [...component, component[0]];
}

const rel = file => path.relative(ROOT, file).replaceAll(path.sep, '/');

const files = collectModules(SRC_DIR);
const knownFiles = new Set(files);
const edges = new Map(files.map(file => [file, new Set()]));
const leaks = [];

for (const file of files) {
  const source = fs.readFileSync(file, 'utf8');
  const specifiers = extractSpecifiers(source);
  for (const spec of specifiers) {
    const resolved = spec.startsWith('.') ? path.resolve(path.dirname(file), spec) : '';
    if (spec.includes('dezk_enterprise') || resolved.includes('dezk_enterprise')) {
      leaks.push({file: rel(file), specifier: spec});
      continue;
    }
    const target = resolveRelative(file, spec, knownFiles);
    if (target) edges.get(file).add(target);
  }
}

const cycles = findCycles(files, edges);

if (cycles.length > 0 || leaks.length > 0) {
  if (cycles.length > 0) {
    console.error(`check-architecture: FAIL — found ${cycles.length} circular import cycle(s):`);
    for (const component of cycles) {
      const loop = sampleCyclePath(component, edges).map(rel).join(' -> ');
      console.error(`  cycle (${component.length} module${component.length === 1 ? '' : 's'}): ${loop}`);
    }
  }
  if (leaks.length > 0) {
    console.error(`check-architecture: FAIL — found ${leaks.length} Open -> Enterprise import leak(s):`);
    for (const leak of leaks) {
      console.error(`  leak: ${leak.file} imports "${leak.specifier}"`);
    }
  }
  process.exit(1);
}

console.log(`check-architecture: OK (${files.length} files, 0 circular import cycles, 0 cross-edition leaks)`);
