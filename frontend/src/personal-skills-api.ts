/* ADR 0202: Files-edge client, failure messages, session listing cache, and /learn draft
 * bridge for personal skills. Kept in a leaf module so the skill pane and skill draft card
 * share these calls without importing the Your skills panel (personal-skills.tsx).
 * The page grants nothing: the edge, the guest, and the content service check every call. */
import {filesToken, readComputer} from './computer-state';

export type PersonalSkill = {name: string; description: string; size: number; digest: string;
  state: 'ok' | 'too-large' | 'invalid'};
export type PersonalSelection = {name: string; description: string; selected?: number};
export type PersonalActions = {
  list: (bot: string) => Promise<PersonalSelection[]>;
  select: (bot: string, name: string, description: string) => Promise<{refused?: string}>;
  remove: (bot: string, name: string) => Promise<void>;
  forget: (name: string) => Promise<void>;
  /** The bot's name for the save message. */
  botName?: (bot: string) => string;
};
export type PersonalSkillListing = {skills: PersonalSkill[]; count: number; limit: number};
/* `use`: a new skill is also selected for the drawer's bot (ADR 0202 note 2026-10-21). */
export type PersonalSkillDraft = {name: string; text: string; digest: string; source: 'panel' | 'learn'; fixed: boolean; use?: boolean};

export const SKILL_NAME = /^[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,63}$/;
export const template = (name: string, description = '', body = '') =>
  `---\nname: ${name}\ndescription: ${description}\n---\n\n${body}`;
export const SKILL_REFUSALS: Record<string, string> = {
  exists: 'A skill with this name is already on your computer. Choose another name.',
  limit: 'You have 32 skills. Delete one before you add another.',
  changed: 'This skill changed on your computer after you opened it. Refresh, then edit it again.',
  'too-large': 'This skill is larger than 256 KiB. Make it shorter.',
  'not-found': 'This skill is no longer on your computer. Refresh.',
  'invalid-request': 'The skill could not be saved. Check the name and the text.',
};
export const SKILL_UNCONFIRMED = 'The change was not confirmed. Refresh before trying again.';
/* Each failure class has its own plain message; SKILL_UNCONFIRMED stays only for an outcome
 * that the page cannot know (a write whose reply was lost). */
export const SKILL_MESSAGES = {
  restart: 'Personal skills need a computer restart. Open Manage computer under the computer screen, choose Restart computer, then save again.',
  off: 'Your computer is not on. Start it to change your skills.',
  filter: 'Your session or a security filter refused the save. Reload the page and try again.',
  size: 'This skill is too large to send. SKILL.md can be at most 64 KiB.',
  busy: 'Files is busy with another change. Try again in a moment.',
  unreachable: 'Files could not reach your computer. Try again.',
  unconfirmed: SKILL_UNCONFIRMED,
} as const;
export type SkillFailure = keyof typeof SKILL_MESSAGES | 'refused';
const FILTER_REQUEST = 'Your session or a security filter refused the request. Reload the page and try again.';
const TEXT_LIMIT = 64 * 1024;

/* /learn (ADR 0202) opens a drafted skill in the Skills panel form before a save. */
const draftListeners = new Set<(draft: PersonalSkillDraft) => void>();
let pendingDraft: PersonalSkillDraft | null = null;
export function editPersonalSkillDraft(name: string, text: string) {
  const draft: PersonalSkillDraft = {name, text, digest: '', source: 'learn', fixed: false, use: true};
  if (draftListeners.size) for (const listener of draftListeners) listener(draft);
  else pendingDraft = draft;
}
export function subscribePersonalSkillDraft(listener: (draft: PersonalSkillDraft) => void) {
  draftListeners.add(listener);
  if (pendingDraft) { const next = pendingDraft; pendingDraft = null; listener(next); }
  return () => { draftListeners.delete(listener); };
}

export class SkillsError extends Error {
  constructor(message: string, readonly status: number, readonly code = '', readonly reason: SkillFailure = 'unconfirmed') {super(message);}
}
/* The console line names the route, the failure class, the HTTP status, and the edge's
 * error code. It never holds the skill name or text. */
function failed(url: string, reason: SkillFailure, status: number, code = '', message: string = SKILL_MESSAGES[reason as keyof typeof SKILL_MESSAGES]) {
  console.warn(`[personal-skills] ${url.split('/').slice(-2).join('/')} failed: ${reason}, HTTP ${status || 'none'}${code ? `, error ${code}` : ''}`);
  return new SkillsError(message, status, code, reason);
}

/* One authorized Files-edge client: its token is the Files token of the computer controller,
 * from the desktop authorization, as Files does. Status reads and starts go through that controller. */
async function call<T>(url: string, body: unknown = {}, retried = false): Promise<T> {
  const write = /\/workspace\/skills\/(save|delete)$/.test(url);
  let csrf: string;
  try {csrf = await filesToken(retried);} catch {throw failed(url, 'filter', 0, 'authorize', FILTER_REQUEST);}
  let response: Response;
  try {
    response = await fetch(url, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf}, body: JSON.stringify(body)});
  } catch {
    // No reply: a write may or may not have reached the computer, and a repeated save
    // is refused as `exists` or `changed`, so asking the member to try again is safe.
    throw failed(url, 'unreachable', 0);
  }
  // The edge answers 403 before any effect; one retry takes a fresh Files token.
  if (response.status === 403 && !retried) return call<T>(url, body, true);
  const json = (response.headers.get('Content-Type') || '').includes('application/json');
  const value = json ? await response.json().catch(() => null) : null;
  if (response.ok && value !== null) return value as T;
  const code = value && typeof value.error === 'string' ? value.error.slice(0, 32) : '';
  if (response.status === 422 && code) {
    throw failed(url, 'refused', 422, code, code === 'invalid-skill' && typeof value.message === 'string' ? value.message
      : SKILL_REFUSALS[code] || SKILL_UNCONFIRMED);
  }
  if (response.status === 409) throw failed(url, 'off', 409);
  if (response.status === 403) {
    // A firewall or other filter page is HTML; the edge's own refusal is plain text.
    throw failed(url, 'filter', 403, (response.headers.get('Content-Type') || '').includes('text/html') ? 'html' : 'edge', url.endsWith('/save') ? SKILL_MESSAGES.filter
      : FILTER_REQUEST);
  }
  if (response.status === 413 || response.status === 400 && url.endsWith('/save')) throw failed(url, 'size', response.status);
  if (response.status === 429) throw failed(url, 'busy', 429);
  if (response.status === 404) {
    // The edge answers 404 for every other failure, also when the computer's image has
    // no workspace-skills-v1. That check comes before any guest call.
    const status = await readComputer();
    if (status.state === 'awake' && status.skills === false) throw failed(url, 'restart', 404, 'no-skills-feature');
    if (status.state === 'asleep') throw failed(url, 'off', 404);
    throw failed(url, write ? 'unconfirmed' : 'unreachable', 404);
  }
  if (response.status >= 500) throw failed(url, 'unreachable', response.status);
  throw failed(url, 'unconfirmed', response.status);
}

/* ADR 0202 note 2026-10-21: the last skills list that this page read from the member's
 * computer, kept in memory for the page session. The skill commands use it to offer every
 * personal skill. It is null until a list answers, and it is not cleared when the computer
 * goes to sleep: the names stay true until the member changes the folder. A later list
 * replaces it. It is never stored in the browser, and it grants nothing. */
let lastListing: PersonalSkill[] | null = null;
const listingListeners = new Set<() => void>();
function remember(listed: PersonalSkillListing | null | undefined) {
  if (!listed || !Array.isArray(listed.skills)) return;
  lastListing = listed.skills.filter(item => item && typeof item.name === 'string');
  for (const listener of listingListeners) listener();
}
/** The personal skills from the last list this page read, or null when none was read. */
export function knownPersonalSkills(): PersonalSkill[] | null { return lastListing; }
export function subscribePersonalSkills(listener: () => void) {
  listingListeners.add(listener); return () => { listingListeners.delete(listener); };
}

export async function listPersonalSkills(): Promise<PersonalSkillListing> {
  const listed = await call<PersonalSkillListing>('/workspace/skills/list');
  remember(listed);
  return listed;
}
export async function deletePersonalSkill(name: string, digest: string) {
  await call('/workspace/skills/delete', {name, digest});
}

/** ADR 0202 /learn: the draft card's reads and its Save, through the same Files edge routes. */
/** The digest of an existing skill of that name from the list, or null when the list has none. */
export async function listedSkillDigest(name: string): Promise<string | null> {
  const listed = await listPersonalSkills();
  const found = Array.isArray(listed.skills) ? listed.skills.find(item => item.name === name) : undefined;
  return found && found.digest ? found.digest : null;
}
export async function personalSkillDigest(name: string): Promise<string> {
  const value = await call<{name: string; digest: string}>('/workspace/skills/read', {name});
  if (typeof value.digest !== 'string' || !/^[0-9a-f]{64}$/.test(value.digest)) throw failed('/workspace/skills/read', 'unreachable', 200, 'digest');
  return value.digest;
}
/** One personal skill's SKILL.md and digest, for the skill pane. */
export async function readPersonalSkill(name: string) {
  const value = await call<{name: string; text: string; digest: string}>('/workspace/skills/read', {name});
  if (typeof value.text !== 'string') throw failed('/workspace/skills/read', 'unreachable', 200, 'text');
  return value;
}
export function skillTextTooLarge(text: string) {
  return new TextEncoder().encode(text).length > TEXT_LIMIT;
}
export async function savePersonalSkill(name: string, text: string, digest: string, source: 'panel' | 'learn') {
  if (skillTextTooLarge(text)) throw failed('/workspace/skills/save', 'size', 0, 'local', 'SKILL.md is larger than 64 KiB. Make it shorter.');
  await call('/workspace/skills/save', {name, text, digest, source});
}
export const skillErrorText = (error: unknown) => error instanceof SkillsError ? error.message : SKILL_UNCONFIRMED;
export const skillFailure = (error: unknown): {reason: SkillFailure; code: string} =>
  error instanceof SkillsError ? {reason: error.reason, code: error.code} : {reason: 'unconfirmed', code: ''};

/* ADR 0209 phase 1: the answer this page gives an assistant's personal skill read. The page
 * reads the member's own computer through the Files edge skills routes with its own Files token,
 * so the control plane never calls into the data plane; the server checks the closed shape. It
 * never starts the computer and never throws. */
export type AssistantSkillAnswer = {rows: unknown[]} | {computer: 'off' | 'restart' | 'unavailable'} | {missing: true};
export async function assistantSkillAnswer(kind: 'skills_list' | 'skill_read', name?: string | null): Promise<AssistantSkillAnswer> {
  const status = await readComputer();
  if (status.state === 'asleep') return {computer: 'off'};
  if (status.state !== 'awake') return {computer: 'unavailable'};
  if (!status.skills) return {computer: 'restart'};
  try {
    if (kind === 'skills_list') {
      const listed = await listPersonalSkills();
      if (!Array.isArray(listed.skills)) return {computer: 'unavailable'};
      return {rows: listed.skills.slice(0, 48).map(item => ({name: String(item.name),
        description: typeof item.description === 'string' ? item.description.slice(0, 800) : ''}))};
    }
    if (typeof name !== 'string' || !name) return {missing: true};
    const value = await call<{name: string; text: string}>('/workspace/skills/read', {name});
    if (typeof value.text !== 'string') return {computer: 'unavailable'};
    return {rows: [{name: value.name, text: value.text.slice(0, 16000)}]};
  } catch (error) {
    const {reason, code} = skillFailure(error);
    if (code === 'not-found') return {missing: true};
    if (reason === 'off') return {computer: 'off'};
    if (reason === 'restart') return {computer: 'restart'};
    return {computer: 'unavailable'};
  }
}
