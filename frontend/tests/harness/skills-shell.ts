/* Shared ADR 0202 personal skill & chat-command fixtures for app-skills.spec.ts, chat-commands.spec.ts, and agent-settings.spec.ts. */
import {expect, type Page} from '@playwright/test';
import {bot, conversation, type ChatAnswer} from './app-shell';

export type FakeSkill = {name: string; text: string; size: number};

export const skillText = (name: string, body = 'Synthetic steps.') =>
  `---\nname: ${name}\ndescription: Synthetic ${name} steps.\n---\n\n${body}\n`;

export async function routeSkills(
  page: Page,
  {
    skills = [] as FakeSkill[],
    status = {state: 'awake', generation: 3, upload: true, manage: true, skills: true} as any,
    wake = 'awake',
  } = {},
) {
  const calls: {route: string; body: any}[] = [];
  const digest = (text: string) => text.length.toString(16).padStart(64, '0');
  const description = (text: string) => (text.match(/^description:\s*(.*)$/m) || ['', ''])[1];
  await page.route('https://app.test/desktop/authorize', route =>
    route.fulfill({json: {csrf: 'runtime-files-csrf', eligibility_pending: false}}));
  await page.route('https://app.test/workspace/files/status', route => route.fulfill({json: status}));
  await page.route('https://app.test/workspace/files/start', route => {
    calls.push({route: 'start', body: {}});
    status.state = wake;
    return route.fulfill({json: status});
  });
  await page.route('https://app.test/workspace/skills/*', route => {
    const name = new URL(route.request().url()).pathname.split('/').at(-1)!;
    expect(route.request().headers()['x-csrftoken']).toBe('runtime-files-csrf');
    const body = route.request().postDataJSON();
    calls.push({route: name, body});
    const found = skills.find(item => item.name === body.name);
    if (name === 'list') return route.fulfill({json: {count: skills.length, limit: 32, skills: skills.map(item => ({
      name: item.name, description: description(item.text), size: item.size, digest: digest(item.text),
      state: item.size > 256 * 1024 ? 'too-large' : 'ok'}))}});
    if (name === 'read') return route.fulfill({json: {name: found!.name, description: description(found!.text),
      text: found!.text, digest: digest(found!.text), size: found!.size}});
    if (name === 'save') {
      if (!body.text.startsWith('---\nname: ' + body.name + '\n')) return route.fulfill({status: 422,
        json: {error: 'invalid-skill', message: `The SKILL.md name is not ${body.name}. Use one name.`}});
      if (!body.digest && found) return route.fulfill({status: 422, json: {error: 'exists'}});
      if (body.digest && (!found || digest(found.text) !== body.digest)) return route.fulfill({status: 422, json: {error: 'changed'}});
      if (found) Object.assign(found, {text: body.text, size: body.text.length});
      else skills.push({name: body.name, text: body.text, size: body.text.length});
      return route.fulfill({json: {name: body.name, digest: digest(body.text)}});
    }
    if (name === 'delete') {
      skills.splice(skills.indexOf(found!), 1);
      return route.fulfill({json: {removed: true}});
    }
    return route.fulfill({status: 404, body: ''});
  });
  return calls;
}

export const DRAFT = '95000000-0000-4000-8000-000000000001';

export function learnChat(log: [string, any][], draftText = skillText('weekly-report')) {
  let open = true;
  return (action: string, body: any): ChatAnswer => {
    if (['learn', 'learn_draft', 'learn_draft_close', 'bot_personal_select'].includes(action)) log.push([action, body]);
    if (action === 'history_page') return {json: {turns: [{message: '00000000-0000-4000-8000-000000000001', cursor: 1,
      run: '10000000-0000-4000-8000-000000000001', text: '/learn: draft one personal skill from this conversation.',
      chunks: ['I drafted the skill. It is waiting below for you to save it.'], state: 'completed', outcome: 'completed',
      actions: [{type: 'tool_result', round: 1, name: 'personal_skills.draft', origin: 'host-observed',
        text: JSON.stringify({id: DRAFT, state: 'pending', name: 'weekly-report'})}]}], next_before: null}};
    if (action === 'learn') return {json: '00000000-0000-4000-8000-000000000009'};
    if (action === 'learn_draft') return open ? {json: {id: DRAFT, name: 'weekly-report', description: 'Synthetic weekly-report steps.',
      text: draftText, created: 1}} : {status: 404, json: {}};
    if (action === 'learn_draft_close') { open = false; return {json: true}; }
    return undefined;
  };
}

export async function typeAndSend(page: Page, text: string) {
  const field = page.locator('#chat-text');
  await field.fill(text);
  await page.keyboard.press('Escape'); // close the command list, keep the text
  await field.press('Enter');
}

export const failedTurn = (text: string) => ({
  message: '00000000-0000-4000-8000-000000000001',
  cursor: 1,
  run: '10000000-0000-4000-8000-000000000001',
  text,
  chunks: [],
  state: 'retired',
  outcome: 'incomplete',
  failure: {message: 'The host stopped.', code: 'host-failure'},
  actions: [],
});

export const COMMAND_COUNT = 22;
