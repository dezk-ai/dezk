/* The highlighter of source-code previews, in a module Web Worker. The page shares
 * one worker among its previews and sends it one text and language at a time (code-preview.tsx).
 * The page ends the worker when a text takes too long or the worker fails. The worker has no DOM,
 * no page state and no network use. It runs no code from the file: Prism matches the text with
 * regular expressions and returns tokens. The worker answers with plain text pieces and fixed role
 * numbers, never with HTML. The page checks that the pieces join to the exact input text before it
 * uses them. These are application guards; the browser's worker is what keeps a slow pattern from
 * freezing the page. */
import './code-worker-setup';
import 'prismjs/components/prism-core';
import 'prismjs/components/prism-markup';
import 'prismjs/components/prism-css';
import 'prismjs/components/prism-clike';
import 'prismjs/components/prism-javascript';
import 'prismjs/components/prism-markup-templating';
import 'prismjs/components/prism-python';
import 'prismjs/components/prism-typescript';
import 'prismjs/components/prism-java';
import 'prismjs/components/prism-c';
import 'prismjs/components/prism-cpp';
import 'prismjs/components/prism-csharp';
import 'prismjs/components/prism-go';
import 'prismjs/components/prism-rust';
import 'prismjs/components/prism-ruby';
import 'prismjs/components/prism-php';
import 'prismjs/components/prism-swift';
import 'prismjs/components/prism-kotlin';
import 'prismjs/components/prism-sql';
import 'prismjs/components/prism-bash';
import 'prismjs/components/prism-json';
import 'prismjs/components/prism-yaml';
import 'prismjs/components/prism-markdown';
import {GRAMMARS, PART_LIMIT, ROLES, type CodeAnswer, type Part} from './code-languages';

type Token = {type: string; alias?: string | string[]; content: string | Token | (string | Token)[]};
const Prism = (self as any).Prism as {languages: Record<string, unknown>; tokenize: (text: string, grammar: unknown) => (string | Token)[];
  hooks: {run: (name: string, env: Record<string, unknown>) => void}};

const role = (name: string) => ROLES.indexOf(name as typeof ROLES[number]);
// Prism token types and aliases to colour roles. -1 keeps the enclosing token's role.
const TYPES: Record<string, number> = {
  comment: role('comment'),
  keyword: role('keyword'), rule: role('keyword'), atrule: role('keyword'), important: role('keyword'), title: role('keyword'),
  'control-flow': role('keyword'), module: role('keyword'),
  string: role('string'), char: role('string'), 'attr-value': role('string'), 'template-string': role('string'),
  regex: role('string'), url: role('string'), code: role('string'), 'string-literal': role('string'), heredoc: role('string'),
  number: role('number'), boolean: role('number'), constant: role('number'), symbol: role('number'), null: role('number'),
  function: role('title'), 'function-definition': role('title'), 'class-name': role('title'), builtin: role('title'),
  tag: role('tag'), selector: role('tag'),
  'attr-name': role('attr'), property: role('attr'), key: role('attr'), variable: role('attr'), parameter: role('attr'),
  prolog: role('meta'), doctype: role('meta'), cdata: role('meta'), namespace: role('meta'), entity: role('meta'),
  annotation: role('meta'), decorator: role('meta'), macro: role('meta'), directive: role('meta'), shebang: role('meta'),
  delimiter: role('meta'), 'important-comment': role('comment'),
  punctuation: 0, operator: 0,
};

function roleOf(token: Token, inherited: number): number {
  const names = [token.type, ...(Array.isArray(token.alias) ? token.alias : token.alias ? [token.alias] : [])];
  for (const name of names) if (Object.hasOwn(TYPES, name)) return TYPES[name];
  return inherited;
}

class TooMany extends Error {}

function flatten(tokens: string | Token | (string | Token)[], inherited: number, parts: Part[]) {
  if (typeof tokens === 'string') {
    if (!tokens) return;
    const last = parts[parts.length - 1];
    if (last && last[0] === inherited) last[1] += tokens;
    else if (parts.push([inherited, tokens]) > PART_LIMIT) throw new TooMany();
    return;
  }
  if (Array.isArray(tokens)) { for (const token of tokens) flatten(token, inherited, parts); return; }
  flatten(tokens.content, roleOf(tokens, inherited), parts);
}

export function highlight(text: string, language: string): CodeAnswer {
  if (!GRAMMARS.includes(language) || !Prism.languages[language]) return {ok: false, reason: 'malformed'};
  // Prism.highlight without its HTML step: the tokenize hooks let PHP inside HTML keep its tokens.
  const env: Record<string, unknown> = {code: text, grammar: Prism.languages[language], language};
  Prism.hooks.run('before-tokenize', env);
  env.tokens = Prism.tokenize(env.code as string, env.grammar);
  Prism.hooks.run('after-tokenize', env);
  const parts: Part[] = [];
  try { flatten(env.tokens as (string | Token)[], 0, parts); }
  catch (error) { if (error instanceof TooMany) return {ok: false, reason: 'large'}; throw error; }
  return {ok: true, parts};
}

self.onmessage = (event: MessageEvent) => {
  const {text, language} = (event.data || {}) as {text?: unknown; language?: unknown};
  let answer: CodeAnswer;
  try {
    answer = typeof text === 'string' && typeof language === 'string' ? highlight(text, language) : {ok: false, reason: 'malformed'};
  } catch (_) {
    answer = {ok: false, reason: 'malformed'};
  }
  (self as unknown as Worker).postMessage(answer);
};

// The page starts a job's time limit only when the worker has loaded and says so.
(self as unknown as Worker).postMessage({ready: true});
