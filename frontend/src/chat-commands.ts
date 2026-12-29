/* ADR 0202: the chat commands the browser runs from the composer.
 *
 * Only the member's own send from the composer reads a command. A proposed next
 * step, a retry, a queued message, a restored draft, and any text from the server
 * go through the composer's other submit path and are never read here. Each
 * command calls the same function as its control on the page, so the server
 * checks are the same; this parser is an application guard, not an authority. */

import {useSlot} from './slots';

export type CommandArgument = 'none' | 'required' | 'optional';
/* `skill` marks a skill command (ADR 0202 note 2026-10-21): `personal` or `catalog`.
 * `attaches` marks a personal skill that the bot does not use yet: its command first
 * attaches the skill to this conversation (ADR 0202 note 2026-10-21, all personal skills). */
export type CommandSpec = {name: string; aliases?: string[]; argument: CommandArgument; summary: string; usage?: string;
  skill?: 'personal' | 'catalog'; attaches?: boolean;
  /** ADR 0290: sent as an ordinary message, which the host reads. */
  message?: boolean;
  /** Listed only while its feature is on (offerCommand); typed, it still answers. */
  optional?: boolean};

/* The first set (ADR 0202). /rename has the header's Rename control (2026-10-21); /search has the
 * search box of the conversation list (ADR 0204).
 * /learn (personal skills, 2026-10-21) asks the bot for a draft; only the member's Save keeps it. */
export const COMMANDS: CommandSpec[] = [
  {name: 'help', argument: 'none', summary: 'List the commands.'},
  {name: 'new', aliases: ['reset', 'clear'], argument: 'none', summary: 'Start a new conversation with this agent.'},
  {name: 'stop', argument: 'none', summary: 'Stop the running reply.'},
  {name: 'retry', argument: 'none', summary: 'Send the last message again after a reply failed or stopped.'},
  // An internal issue, as Hermes `/skills search` and `/skills install`: search, add and remove Platform and
  // Company skills for this bot; with no word it opens the bot's skills.
  {name: 'skills', argument: 'optional', usage: '/skills [search text | add name | remove name]',
    summary: 'Open, search, add or remove the skills of this agent.'},
  {name: 'model', argument: 'none', summary: 'Choose the model for this agent.'},
  // /agent, with /bot kept as an alias for members who learned it.
  {name: 'agent', aliases: ['bot'], argument: 'required', usage: '/agent name', summary: 'Switch to another of your agents.'},
  {name: 'rename', argument: 'required', usage: '/rename title', summary: 'Rename this conversation.'},
  {name: 'search', argument: 'required', usage: '/search text', summary: 'Search your conversations.'},
  // The agent's Past conversations, as its ⋯ menu entry opens them.
  {name: 'resume', argument: 'none', summary: 'Reopen an earlier conversation with this agent.'},
  {name: 'recap', argument: 'none', summary: 'Show what happened here since you were away, and what waits for you.'},
  {name: 'link', argument: 'none', summary: 'Copy the link to this conversation.'},
  {name: 'files', argument: 'none', summary: 'Open your files.'},
  {name: 'computer', argument: 'none', summary: 'Show the computer of this agent.'},
  {name: 'attach', argument: 'none', summary: 'Attach a file to your next message.'},
  {name: 'artifact', argument: 'optional', usage: '/artifact [diagram | dashboard | explainer] topic', message: true,
    summary: 'Ask this agent to create an interactive artifact, diagram or document beside the chat.'},
  // ADR 0305 (owner 2026-12-06): voice mode listens, puts the words in the message box and reads each reply aloud.
  {name: 'voice', argument: 'optional',
    usage: '/voice [on | off | style | wake on|off | read on|off | interrupt on|off | stop | replay | send on|off | speed | pause | delay | timeout | status]',
    optional: true, summary: 'Toggle voice mode, wake-word standby, read-back, talk-back interruption, playback, auto-send, speed and voice timers.'},
  {name: 'settings', argument: 'none', summary: 'Edit this agent.'},
  {name: 'routine', argument: 'none', summary: 'Start a routine from this conversation.'},
  {name: 'room', argument: 'none', summary: 'Open your rooms.'},
  {name: 'learn', argument: 'optional', usage: '/learn topic', summary: 'Ask this agent to draft a skill from this conversation.'},
  // ADR 0202 amendment of 2026-10-22: the workspace notes, without a model turn.
  {name: 'remember', argument: 'required', usage: '/remember text', summary: 'Save a note for this agent. Start with shared to save it for all your agents.'},
  {name: 'memory', argument: 'none', summary: 'Open the notes of this agent to read and edit them.'},
  // ADR 0290 section 6: an ordinary message; the host summarizes the earlier messages before the agent answers.
  {name: 'compact', argument: 'optional', usage: '/compact [focus]', message: true,
    summary: 'Summarize the earlier messages of this conversation, keeping more detail on an optional focus.'},
];

const offered = new Set<string>();
/** Lists an optional command while its feature is on, as dictation.tsx does for /voice. */
export function offerCommand(name: string, on: boolean) {
  if (offered.has(name) === on) return;
  if (on) offered.add(name); else offered.delete(name);
}
const isOffered = (spec: CommandSpec) => !spec.optional || offered.has(spec.name);
const NAMES = new Map<string, CommandSpec>();
for (const spec of COMMANDS) for (const name of [spec.name, ...(spec.aliases || [])]) NAMES.set(name, spec);

/* docs/editions.md: an extension's Account page may add a command that opens it (the `command` of its `account.page`
 * entry, app.tsx). The command joins the list after the built-in command that it names. The open edition adds none, so
 * such a name is ordinary text there. A built-in name always wins. */
type PageCommand = {name: string; summary: string; after: string};
let listed: CommandSpec[] | null = null;
/** The built-in commands and the commands of the offered extension pages, in the order of the list. */
export function commands(): CommandSpec[] {
  const added = useSlot('account.page').map(entry => (entry.data as {command?: PageCommand} | undefined)?.command)
    .filter((command): command is PageCommand => !!command && !NAMES.has(command.name));
  if (!added.length) return COMMANDS.filter(isOffered);
  if (!listed) {
    listed = [...COMMANDS];
    for (const command of added) {
      const at = listed.findIndex(spec => spec.name === command.after);
      listed.splice(at < 0 ? listed.length : at + 1, 0, {name: command.name, argument: 'none', summary: command.summary});
    }
  }
  return listed.filter(isOffered);
}
const named = (name: string) => NAMES.get(name) ?? commands().find(spec => spec.name === name);

/* ADR 0202 note 2026-10-21 (skill commands): `/<skill-name>` for each skill that the
 * current bot can use in this conversation. The page gives the names from the same reads
 * as the Skills tab: conversation attachments, the owner's personal selections, and the
 * bot's catalog selections, in that order; an earlier name hides a later one. A built-in
 * command or alias always wins, so a skill with that name gets no command. A skill command
 * only sends an ordinary message (`skillMessage`); it grants no tool and no permission. */
export type SkillCommand = {name: string; description: string; kind: 'personal' | 'catalog'; attaches?: boolean};
const SKILL_NAME = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
let skillList: CommandSpec[] = [];
const SKILLS = new Map<string, CommandSpec>();
const listeners = new Set<() => void>();

/** Replace the skill commands. Names that break the skill-name rule or clash with a built-in are left out. */
export function setSkillCommands(skills: SkillCommand[]) {
  const next: CommandSpec[] = [], seen = new Set<string>();
  for (const skill of skills) {
    const name = skill.name;
    if (typeof name !== 'string' || name.length > 64 || !SKILL_NAME.test(name) || named(name) || seen.has(name)) continue;
    seen.add(name);
    const about = String(skill.description || '').replace(/\s+/g, ' ').trim();
    next.push({name, argument: 'optional', skill: skill.kind, ...(skill.kind === 'personal' && skill.attaches ? {attaches: true} : {}),
      summary: about ? (about.length > 120 ? about.slice(0, 119) + '…' : about) : 'No description.'});
  }
  if (next.length === skillList.length && next.every((spec, index) => spec.name === skillList[index].name
      && spec.summary === skillList[index].summary && spec.skill === skillList[index].skill
      && !!spec.attaches === !!skillList[index].attaches)) return;
  skillList = next;
  SKILLS.clear();
  for (const spec of next) SKILLS.set(spec.name, spec);
  for (const listener of listeners) listener();
}
export function skillCommands(): CommandSpec[] { return skillList; }
export function subscribeSkillCommands(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener); }; }

/** The mark of a skill row in the list and in /help. */
export function skillMark(spec: CommandSpec) {
  return spec.skill === 'personal' ? (spec.attaches ? 'Your skill · attaches to this conversation' : 'Your skill') : 'Skill';
}

/* ADR 0202 note 2026-10-21: the page gives the function that attaches a personal skill to the
 * open conversation (the chat action skill_personal_attach). It throws CommandRefused with a
 * plain message when it cannot attach, and the composer then sends nothing. */
let attacher: ((name: string) => Promise<void>) | null = null;
export function setSkillAttacher(value: ((name: string) => Promise<void>) | null) { attacher = value; }
export async function attachSkill(name: string) {
  if (!attacher) throw new CommandRefused('Your skills cannot be attached here.');
  await attacher(name);
}

/** The fixed wording that a skill command sends. The skill text is never pasted. */
export function skillMessage(name: string, text: string) {
  return `Use your skill ${name}.` + (text ? '\n' + text : '');
}

export type Parsed = {kind: 'text'; text: string} | {kind: 'command'; spec: CommandSpec; argument: string}
  | {kind: 'missing'; spec: CommandSpec} | {kind: 'skill'; spec: CommandSpec; argument: string};

/** What the member's own send does with `value`: send text, run a command, or ask for its argument. */
export function parseCommand(value: string): Parsed {
  const trimmed = value.trim();
  // A leading // sends one literal slash; the only change made to sent text.
  if (trimmed.startsWith('//')) return {kind: 'text', text: value.replace('/', '')};
  const match = /^\/([a-z0-9-]+)(?:\s+([\s\S]*))?$/.exec(trimmed);
  if (!match) return {kind: 'text', text: value};
  const argument = (match[2] || '').trim();
  const spec = named(match[1]);
  if (!spec) {
    // A built-in name never reaches here, so a built-in always wins over a skill.
    const skill = SKILLS.get(match[1]);
    return skill ? {kind: 'skill', spec: skill, argument} : {kind: 'text', text: value};
  }
  if (spec.message) return {kind: 'text', text: value};
  if (spec.argument === 'none') return argument ? {kind: 'text', text: value} : {kind: 'command', spec, argument: ''};
  if (spec.argument === 'optional') return {kind: 'command', spec, argument};
  return argument ? {kind: 'command', spec, argument} : {kind: 'missing', spec};
}

/** The commands the list offers while the member types `/` and a name with no space. */
export function suggestions(value: string): CommandSpec[] {
  const match = /^\/([a-z0-9-]*)$/.exec(value.trimStart());
  if (!match) return [];
  // Built-in commands first, then the skill commands.
  return [...commands(), ...skillList].filter(spec => [spec.name, ...(spec.aliases || [])].some(name => name.startsWith(match[1])));
}

/** A command that cannot run says why in plain words and changes nothing. It may offer one
 * control that the member chooses, such as starting the computer; that control never runs the
 * command again by itself. */
export type CommandAction = {label: string; run: () => Promise<string | CommandAnswer>};
export class CommandRefused extends Error {
  constructor(message: string, readonly action?: CommandAction) {super(message);}
}

/** 2026-10-23: a command that reports a finished change, such as a saved note
 * or a renamed conversation, answers with `done(text)`; the composer shows it in the success
 * style. A plain string is a neutral answer, such as "Skills are open". */
export type CommandTone = 'success' | 'info';
export type CommandAnswer = {text: string; tone: CommandTone};
export const done = (text: string): CommandAnswer => ({text, tone: 'success'});
export type CommandHandler = (argument: string) => Promise<string | CommandAnswer | void> | string | CommandAnswer | void;
const handlers = new Map<string, CommandHandler>();

/** The page registers the function its control calls; a later registration replaces it. */
export function setCommandHandler(name: string, handler: CommandHandler | null) {
  if (handler) handlers.set(name, handler); else handlers.delete(name);
}

/** Run one command. The answer is what a screen reader hears; a refusal throws CommandRefused. */
export async function runCommand(spec: CommandSpec, argument: string): Promise<CommandAnswer> {
  const handler = handlers.get(spec.name);
  if (!handler) throw new CommandRefused(`/${spec.name} is not available here.`);
  const answer = await handler(argument);
  if (answer && typeof answer === 'object') return answer;
  return {text: answer || `/${spec.name} done.`, tone: 'info'};
}
