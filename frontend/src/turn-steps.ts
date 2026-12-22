/* Pure turn step helpers and shared turn types. Kept in a leaf module so citation
 * evidence and tool result rows do not import turn.tsx. */

/** The service that a read names; the account name of its failed reads, and notices by outcome, where they differ. */
export type ReadService = {service: string; provider?: string; notices?: Record<string, string>};

/* Console v2: a turn's steps as a short monospaced table of number, tool and arguments,
 * one row for each recorded call or result. A step record has no time or tokens of its own, so the
 * table has no columns for them. The recorded text stays one click away on each row. */
export type StepRecord = {type?: string; round: number; name: string; origin: string; text: string; truncated?: boolean; omitted_after?: number; preload?: boolean; call_id?: string};

// Tool actions read in words; the recorded arguments stay one click away (GUI sweep).
const ACTION_NAMES: Record<string, string> = {
  'schedule.propose': 'Set up a routine', 'schedule.list': 'Checked routines', 'schedule.cancel': 'Canceled a routine',
  cronjob_manage: 'Routines',
  workspace_notes: 'Workspace notes', memory: 'Notes', project_context: 'Project context', terminal: 'Ran a command',
  'terminal.run': 'Ran a command', read_file: 'Read a file', write_file: 'Wrote a file', patch: 'Edited a file',
  search_files: 'Searched files', execute_code: 'Ran code', web_fetch: 'Read a web page',
  google_workspace: 'Used Google Workspace', microsoft_365: 'Used Microsoft 365', delegate_task: 'Ran a delegated task',
  'browser.navigate': 'Opened a web page', 'browser.click': 'Clicked on the page', browser_click: 'Clicked on the page',
  'browser.type': 'Typed on the page', browser_type: 'Typed on the page', 'browser.snapshot': 'Inspected the page',
  browser_snapshot: 'Inspected the page', browser_vision: 'Analyzed an image', vision_analyze: 'Analyzed an image',
  tool_search: 'Found a tool', tool_describe: 'Inspected a tool', file_undo: 'Undid a file edit',
  // ADR 0230 slice 10: the current name; stored turns keep the earlier one.
  browser_navigate: 'Opened a web page'};
export function actionName(name: string) {
  if (ACTION_NAMES[name]) return ACTION_NAMES[name];
  // ADR 0230: a proxy MCP tool is mcp__<server>__<tool>; it reads as "server · tool".
  const mcp = /^mcp__(.+?)__(.+)$/.exec(name);
  if (mcp) return `${mcp[1]} · ${mcp[2].replace(/_/g, ' ')}`;
  if (name.startsWith('connector.')) return 'Connector: ' + name.slice('connector.'.length).replace(/[._]/g, ' ');
  const words = name.replace(/[._]/g, ' ').trim();
  return words ? words[0].toUpperCase() + words.slice(1) : 'Tool';
}
const ARGUMENT_KEYS = ['path', 'file', 'query', 'q', 'url', 'command', 'prompt', 'name', 'action', 'operation', 'goal', 'task'];
function argumentOf(text: string, keys: string[], limit: number): [string, string] {
  let value: unknown;
  try { value = JSON.parse(text); } catch { return /^https?:\/\//.test(text) ? ['url', text.slice(0, limit)] : ['', '']; }
  if (!value || typeof value !== 'object' || Array.isArray(value)) return ['', ''];
  const record = value as Record<string, unknown>;
  const key = keys.find(item => typeof record[item] === 'string' && (record[item] as string).trim());
  if (!key) return ['', ''];
  const found = (record[key] as string).trim().replace(/\s+/g, ' ');
  return [key, found.length > limit ? found.slice(0, limit - 1) + '…' : found];
}
export function actionArgument(text: string) {
  return argumentOf(text, ARGUMENT_KEYS, 80)[1];
}
/* The running box names the step the bot is on and what it works on, in the
 * style of Hermes's tool preview (agent/display.py build_tool_preview, 40 characters). */
export const LIVE_NAMES: Record<string, string> = {
  terminal: 'Running a command', 'terminal.run': 'Running a command', read_file: 'Reading a file', write_file: 'Writing a file',
  patch: 'Editing a file', search_files: 'Searching files', execute_code: 'Running code', 'browser.navigate': 'Opening a web page',
  browser_navigate: 'Opening a web page', 'browser.extract': 'Extracting page content',
  'browser.click': 'Clicking on the page', browser_click: 'Clicking on the page',
  'browser.type': 'Typing on the page', browser_type: 'Typing on the page',
  'browser.snapshot': 'Inspecting the page', browser_snapshot: 'Inspecting the page',
  browser_vision: 'Analyzing an image', vision_analyze: 'Analyzing an image',
  web_search: 'Searching the web', web_fetch: 'Reading a web page',
  google_workspace: 'Using Google Workspace', microsoft_365: 'Using Microsoft 365',
  delegate_task: 'Running a delegated task', tool_search: 'Finding a tool', tool_describe: 'Inspecting a tool',
  file_undo: 'Undoing a file edit',
  'file.show': 'Showing a file', 'page.publish': 'Asking you to share a page', 'app.run': 'Starting an app', todo_list: 'Updating the plan', skill_view: 'Reading a skill'};
export function liveStep(action: {name: string; text: string}) {
  const [key, preview] = argumentOf(action.text, [...ARGUMENT_KEYS, 'code'], 40);
  const name = LIVE_NAMES[action.name] || actionName(action.name);
  return !preview ? name : ['query', 'q'].includes(key) ? `${name} for “${preview}”` : `${name} · ${preview}`;
}
export type PlanItem = {content: string; status: 'completed' | 'in_progress' | 'pending'};
/* A todo_list call writes the whole plan, so the latest accepted one is the plan.
 * Cancelled items do not count; a call that the guest refused is skipped. */
export function planProgress(actions: {type?: string; name: string; text: string; call_id?: string}[]) {
  const refused = new Set<string>();
  for (const action of [...actions].reverse()) {
    if (action.name !== 'todo_list') continue;
    let value: {todos?: unknown; error?: unknown} | null = null;
    try { value = JSON.parse(action.text); } catch { continue; }
    if (action.type === 'tool_result' && value?.error && action.call_id) refused.add(action.call_id);
    if (!value || !Array.isArray(value.todos) || action.call_id && refused.has(action.call_id)) continue;
    const raw = (value.todos as {content?: unknown; status?: unknown}[])
      .filter(item => item && typeof item.content === 'string' && item.status !== 'cancelled');
    if (!raw.length) return null;
    const items: PlanItem[] = raw.map(item => ({
      content: item.content as string,
      status: item.status === 'completed' || item.status === 'in_progress' ? item.status : 'pending',
    }));
    const next = items.find(item => item.status === 'in_progress') || items.find(item => item.status === 'pending');
    return {done: items.filter(item => item.status === 'completed').length, total: items.length, current: next?.content || '', items};
  }
  return null;
}

/** Context the platform loaded for the bot (and its results) is not the bot's own tool use. */
export function platformLoaded(actions: StepRecord[]) {
  const loaded = new Set(actions.filter(action => action.preload === true).map(action => action.name));
  const loadedIds = new Set(actions.filter(action => action.preload === true && action.call_id).map(action => action.call_id!));
  const chosen = new Set(actions.filter(action => action.type === 'tool_call' && action.preload !== true).map(action => action.name));
  return (action: StepRecord) => action.preload === true
    || (action.type !== 'tool_call' && (action.call_id ? loadedIds.has(action.call_id) : loaded.has(action.name) && !chosen.has(action.name)));
}

/** Open agent tool calls after the last elided-middle boundary, matched by call_id or adjacent same-name result. */
function openToolCalls(steps: StepRecord[]): StepRecord[] {
  let start = 0;
  steps.forEach((step, index) => { if (step.omitted_after) start = index + 1; });
  const tail = steps.slice(start);
  const consumed = new Set<number>();
  const open: StepRecord[] = [];
  for (let i = 0; i < tail.length; i++) {
    const step = tail[i];
    if (step.type !== 'tool_call') continue;
    let matched = -1;
    if (step.call_id) {
      for (let j = i + 1; j < tail.length; j++) {
        if (!consumed.has(j) && tail[j].type && tail[j].type !== 'tool_call' && tail[j].call_id === step.call_id) {
          matched = j; break;
        }
      }
    } else {
      for (let j = i + 1; j < tail.length; j++) {
        if (!consumed.has(j) && tail[j].type && tail[j].type !== 'tool_call' && tail[j].name === step.name && !tail[j].call_id) {
          matched = j; break;
        }
      }
    }
    if (matched >= 0) consumed.add(matched);
    else open.push(step);
  }
  return open;
}

/** Current live phase label for an in-flight turn from observed actions, streamed chunks, and active plan. */
export function livePhase(
  actions: StepRecord[] | undefined,
  chunks: string[],
  state: string | undefined,
  plan: {current: string} | null,
): string {
  if (state === 'canceling') return 'Stopping…';
  const all = actions || [];
  const fromPlatform = platformLoaded(all);
  const botSteps = all.filter(action => !fromPlatform(action));
  const open = openToolCalls(botSteps);
  if (open.length === 1) return liveStep(open[0]);
  if (open.length > 1) return `${liveStep(open[open.length - 1])} (+${open.length - 1} more)`;
  if (chunks.some(chunk => chunk.trim().length > 0)) return 'Writing reply…';
  if (botSteps.some(step => step.type === 'tool_call')) {
    return plan?.current ? `Thinking · ${plan.current}` : 'Thinking through results…';
  }
  if (all.some(fromPlatform)) return 'Loading agent context…';
  return 'Thinking…';
}
/* A workspace_notes call that saves or clears a note reads as a plain step. The
 * recorded arguments start with the action, because they are stored with sorted keys. The words
 * follow the call's own result, paired by its call id: the guest can refuse a save (2026-10-22).
 * Phase 1 adds the entry actions (add, replace, remove) and the user profile (target profile). */
type NotesStep = {type?: string; name: string; text: string; preload?: boolean; call_id?: string};
const SAVE_WORDS = ['Saving to notes…', 'Saved to notes', 'Notes save failed'];
const NOTES_WORDS = {append: SAVE_WORDS, add: SAVE_WORDS, replace: SAVE_WORDS, update: SAVE_WORDS,
  remove: ['Removing from notes…', 'Removed from notes', 'Notes remove failed'],
  clear: ['Clearing notes…', 'Cleared notes', 'Notes clear failed']};
const PROFILE_WORDS = ['Updating your profile…', 'Updated your profile', 'Profile update failed'];
const NOTES_ACTION = /^\{"action":"(add|append|replace|remove|update|clear)"/;
/* ADR 0230 slice 7: Hermes's memory tool saves this agent's note (target memory) and the
 * profile (target user); a call has one action or an operations list. */
const MEMORY_ACTION = /^\{"(?:action":"(add|patch|remove)"|operations")/;
export function notesStep(steps: NotesStep[], index: number) {
  const step = steps[index];
  const memory = step.name === 'memory';
  if (step.name !== 'workspace_notes' && !memory || step.preload || step.type && step.type !== 'tool_call') return '';
  const matched = (memory ? MEMORY_ACTION : NOTES_ACTION).exec(step.text);
  const action = (memory && matched ? (matched[1] === 'remove' ? 'remove' : 'add') : matched?.[1]) as
    keyof typeof NOTES_WORDS | undefined;
  if (!action) return '';
  // A record without a call id pairs with the next notes result that has none either.
  const result = steps.slice(index + 1).find(later => later.name === step.name && later.type === 'tool_result'
    && (step.call_id ? later.call_id === step.call_id : !later.call_id));
  const profile = memory ? /"target":"user"/ : /"target":"profile"/;
  const [pending, done, failed] = profile.test(step.text) ? PROFILE_WORDS : NOTES_WORDS[action];
  return !result ? pending : /^\{\s*"success"\s*:\s*true\s*[,}]/.test(result.text) ? done : failed;
}
/* The notes saves that the guest reported for a finished turn, in the member's words. The guest
 * reports these results; the host did not see the file change. */
export function notesSaves(turn: {actions?: {type?: string; name: string; text: string; preload?: boolean}[]}) {
  const found: string[] = [];
  for (const action of turn.actions || []) {
    if (action.name === 'memory' && action.type === 'tool_result' && /^\{\s*"success"\s*:\s*true\s*[,}]/.test(action.text)) {
      const line = /"target"\s*:\s*"user"/.test(action.text) ? 'Updated your profile' : 'Saved to this agent\'s notes';
      if (!found.includes(line)) found.push(line);
      continue;
    }
    if (action.name !== 'workspace_notes' || action.preload || action.type !== 'tool_result'
        || !/"success":true[,}]/.test(action.text)) continue;
    const done = /"action":"(add|append|replace|remove|update|clear)"/.exec(action.text)?.[1];
    if (!done) continue;
    const profile = /"scope":"user-profile-shared-by-bots"/.test(action.text);
    const scope = /"scope":"bot-own-note/.test(action.text) ? 'this agent\'s notes' : 'the shared notes';
    const line = profile ? 'Updated your profile' : done === 'clear' ? `Cleared ${scope}`
      : done === 'remove' ? `Removed from ${scope}` : `Saved to ${scope}`;
    if (!found.includes(line)) found.push(line);
  }
  return found;
}
