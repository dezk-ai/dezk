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
  search_files: 'Searched files', execute_code: 'Ran code', 'browser.navigate': 'Opened a web page',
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
const ARGUMENT_KEYS = ['path', 'file', 'query', 'q', 'url', 'command', 'prompt', 'name'];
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
  web_search: 'Searching the web', 'file.show': 'Showing a file', 'page.publish': 'Asking you to share a page', 'app.run': 'Starting an app', todo_list: 'Updating the plan', skill_view: 'Reading a skill'};
export function liveStep(action: {name: string; text: string}) {
  const [key, preview] = argumentOf(action.text, [...ARGUMENT_KEYS, 'code'], 40);
  const name = LIVE_NAMES[action.name] || actionName(action.name);
  return !preview ? name : ['query', 'q'].includes(key) ? `${name} for “${preview}”` : `${name} · ${preview}`;
}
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
    const items = (value.todos as {content?: unknown; status?: unknown}[])
      .filter(item => item && typeof item.content === 'string' && item.status !== 'cancelled');
    if (!items.length) return null;
    const next = items.find(item => item.status === 'in_progress') || items.find(item => item.status === 'pending');
    return {done: items.filter(item => item.status === 'completed').length, total: items.length, current: (next?.content as string) || ''};
  }
  return null;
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
