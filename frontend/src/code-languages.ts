/* The languages that a source-code preview highlights, and its bounds. The page and
 * the highlighter worker share this file. A file's language comes from its name only; a name
 * that is not listed, or an ambiguous one, shows as plain text. */

export type Language = {id: string; label: string};

// Prism grammar names. Each one is bundled into the worker (code-worker.ts).
const L = {
  python: {id: 'python', label: 'Python'}, javascript: {id: 'javascript', label: 'JavaScript'},
  typescript: {id: 'typescript', label: 'TypeScript'}, java: {id: 'java', label: 'Java'}, c: {id: 'c', label: 'C'},
  cpp: {id: 'cpp', label: 'C++'}, csharp: {id: 'csharp', label: 'C#'}, go: {id: 'go', label: 'Go'},
  rust: {id: 'rust', label: 'Rust'}, ruby: {id: 'ruby', label: 'Ruby'}, php: {id: 'php', label: 'PHP'},
  swift: {id: 'swift', label: 'Swift'}, kotlin: {id: 'kotlin', label: 'Kotlin'}, sql: {id: 'sql', label: 'SQL'},
  bash: {id: 'bash', label: 'Shell'}, html: {id: 'markup', label: 'HTML'}, xml: {id: 'xml', label: 'XML'},
  css: {id: 'css', label: 'CSS'}, json: {id: 'json', label: 'JSON'}, yaml: {id: 'yaml', label: 'YAML'},
  markdown: {id: 'markdown', label: 'Markdown'},
} satisfies Record<string, Language>;

export const GRAMMARS = [...new Set(Object.values(L).map(language => language.id))];

const EXTENSIONS: Record<string, Language> = {
  py: L.python, pyw: L.python, pyi: L.python,
  js: L.javascript, mjs: L.javascript, cjs: L.javascript, jsx: L.javascript,
  ts: L.typescript, mts: L.typescript, cts: L.typescript, tsx: L.typescript,
  java: L.java, c: L.c, h: L.c,
  cpp: L.cpp, cc: L.cpp, cxx: L.cpp, 'c++': L.cpp, hpp: L.cpp, hh: L.cpp, hxx: L.cpp, ipp: L.cpp,
  cs: L.csharp, go: L.go, rs: L.rust, rb: L.ruby, rake: L.ruby, gemspec: L.ruby, php: L.php, phtml: L.php,
  swift: L.swift, kt: L.kotlin, kts: L.kotlin, sql: L.sql,
  sh: L.bash, bash: L.bash, zsh: L.bash, ksh: L.bash,
  html: L.html, htm: L.html, xhtml: L.html,
  xml: L.xml, xsd: L.xml, xsl: L.xml, xslt: L.xml, svg: L.xml, plist: L.xml, rss: L.xml, atom: L.xml, wsdl: L.xml,
  xaml: L.xml, resx: L.xml, csproj: L.xml, vbproj: L.xml, fsproj: L.xml, props: L.xml, targets: L.xml, nuspec: L.xml,
  css: L.css, json: L.json, jsonc: L.json, geojson: L.json, webmanifest: L.json, yaml: L.yaml, yml: L.yaml,
  md: L.markdown, markdown: L.markdown,
};
const NAMES: Record<string, Language> = {
  gemfile: L.ruby, rakefile: L.ruby, '.bashrc': L.bash, '.bash_profile': L.bash, '.profile': L.bash, '.zshrc': L.bash,
  'pom.xml': L.xml,
};

/** The language of a file from its name, or null for plain text. */
export function languageOf(name: string): Language | null {
  const base = (name || '').replace(/\\/g, '/').split('/').pop()!.toLowerCase();
  if (Object.hasOwn(NAMES, base)) return NAMES[base];
  const dot = base.lastIndexOf('.');
  if (dot < 0) return null;
  const extension = base.slice(dot + 1);
  return Object.hasOwn(EXTENSIONS, extension) ? EXTENSIONS[extension] : null;
}

/** The language of a Markdown code fence from its info word, such as `python`, `ts` or `shell`. */
export function languageOfFence(word: string): Language | null {
  const name = (word || '').toLowerCase();
  if (Object.hasOwn(L, name)) return L[name as keyof typeof L];
  if (name === 'shell' || name === 'console' || name === 'shellsession') return L.bash;
  return Object.hasOwn(EXTENSIONS, name) ? EXTENSIONS[name] : null;
}

/* The colour roles of a token. The page maps each to one fixed class; the worker answers with
 * role numbers, never with class names or markup. */
export const ROLES = ['', 'comment', 'keyword', 'string', 'number', 'title', 'tag', 'attr', 'meta'] as const;
export type Part = [role: number, text: string];

// Bounds. The text itself is already at most the preview text limit (256 KiB).
export const HIGHLIGHT_TIME_LIMIT = 3000;   // Milliseconds the loaded worker has for one text.
export const WORKER_LOAD_LIMIT = 10_000;    // Milliseconds the worker has to load.
export const PART_LIMIT = 100_000;          // Tokens in one answer; more shows plain text.
export const LONG_LINE = 5_000;             // A longer line (a minified file) shows plain text: one long
                                            // line of many coloured pieces is slow to lay out.
export const LINE_LIMIT = 20_000;           // Lines drawn; the rest needs the download.
export const CHAR_LIMIT = 512 * 1024;       // Characters of formatted JSON; a longer result shows as written.
export const FORMAT_DEPTH = 32;             // Deeper JSON shows as written, not formatted.

export type CodeAnswer = {ok: true; parts: Part[]} | {ok: false; reason: 'large' | 'malformed'};

/** A worker answer is used only when it is well formed and its text is the input text exactly. */
export function checkedParts(answer: unknown, text: string): Part[] | null {
  if (!answer || typeof answer !== 'object' || (answer as CodeAnswer).ok !== true) return null;
  const parts = (answer as {parts: unknown}).parts;
  if (!Array.isArray(parts) || parts.length > PART_LIMIT) return null;
  let joined = '';
  for (const part of parts) {
    if (!Array.isArray(part) || part.length !== 2 || !Number.isInteger(part[0]) || part[0] < 0 || part[0] >= ROLES.length
      || typeof part[1] !== 'string') return null;
    joined += part[1];
  }
  return joined === text ? parts as Part[] : null;
}
