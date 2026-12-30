// ADR 0209: the built-in Admin assistant rail entry.
// The Admin assistant runs as a built-in bot in the normal agent chat UI (frontend/src/assistant-bots.tsx).
// Its rail entry selects the admin_assistant bot, and deep links (#assistant=admin, #assistant=admin&routine=<id>)
// open the bot and its inline routine results inside Agent settings.
import {useEffect, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import {createRoot} from 'react-dom/client';
import {NavIcon} from './nav-icons';
import {chooseAssistantBot, useAssistantBot} from './assistant-about';
import {firstHash, linkedAssistant, linkedRoutine, type Listing} from './assistant-routines';
import {slotText, useSlot} from './slots';

export type AdminAssistantMeta = {areas: AdminArea[]; model: string; routineCost?: Listing['cost']};
let latestAdminMeta: AdminAssistantMeta = {areas: [], model: ''};
if (typeof window !== 'undefined') {
  window.addEventListener('platform:admin-assistant-meta', event => {
    const detail = (event as CustomEvent<Partial<AdminAssistantMeta>>).detail;
    if (detail) latestAdminMeta = {...latestAdminMeta, ...detail};
  });
}
export function useAdminAssistantMeta() {
  const [meta, setMeta] = useState<AdminAssistantMeta>(() => latestAdminMeta);
  useEffect(() => {
    const onMeta = (event: Event) => {
      const detail = (event as CustomEvent<Partial<AdminAssistantMeta>>).detail;
      if (detail) setMeta(prev => ({...prev, ...detail}));
    };
    window.addEventListener('platform:admin-assistant-meta', onMeta);
    return () => window.removeEventListener('platform:admin-assistant-meta', onMeta);
  }, []);
  return meta;
}

// The areas the server says the administrator's current capabilities admit, for the starter prompts.
// docs/editions.md (amendment of 2026-11-26): an area of an extension comes from its `assistant.starter` entry, with its starter and its name.
export type AdminArea = 'people' | 'groups' | 'company_model' | 'catalog' | 'network' | 'models' | 'access' | 'computer_sizes'
  | 'security' | 'announcements' | (string & {});

export type AdminStarter = {area: AdminArea; label: string; prompt: string};

export const ADMIN_NAME = 'Admin assistant';
// The rail subtitle, the intro, and the About details: fixed text, never from the model or the client.
export const ADMIN_SUBTITLE = 'Helps you manage your company. Proposes changes for you to confirm.';
export const ADMIN_INTRO = 'The Admin assistant helps you manage your company and proposes changes for you to confirm.';
export const ADMIN_ONBOARDING_GREETING = 'Welcome! I can help you set up your company one step at a time, and nothing changes until you confirm each proposal.';
export const ADMIN_ONBOARDING_STARTER: readonly [string, string] = [
  'Set up my company',
  'Help me set up my company. Check what is already configured, tell me what is missing, and walk me through it one step at a time.',
];
export const adminOnboardingGreeting = () => slotText('assistant.onboarding-greeting', ADMIN_ONBOARDING_GREETING);
export const adminOnboardingStarter = (): readonly [string, string] => [
  ADMIN_ONBOARDING_STARTER[0],
  slotText('assistant.onboarding-prompt', ADMIN_ONBOARDING_STARTER[1]),
];
const SETUP_AREAS: readonly AdminArea[] = ['people', 'groups', 'company_model', 'models', 'catalog', 'network'];
export const canSetupCompany = (areas: readonly AdminArea[]) => areas.some(area => SETUP_AREAS.includes(area));
// tenancy/admin_assistant.py RETENTION: a conversation is deleted 30 days after its last change.
export const ADMIN_RETENTION_DAYS = 30;

/** docs/editions.md (amendment of 2026-11-26): the starters of the areas of an extension, each with the plain name of its area. */
const extensionStarters = () => useSlot('assistant.starter')
  .flatMap(entry => entry.data ? [entry.data as AdminStarter & {name: string}] : []);

// One starter prompt for each area in scope. A chip fills the composer and never sends.
export const adminStarters = (): AdminStarter[] => [
  {area: 'people', label: 'Pending invitations', prompt: 'Who has a pending invitation?'},
  {area: 'people', label: 'Invite people', prompt: 'Invite these people as members: '},
  {area: 'groups', label: 'Groups and their models', prompt: 'List our groups and the models each group can use.'},
  {area: 'company_model', label: 'Company model', prompt: 'Which model does the company use, and what are the choices?'},
  // docs/editions.md (amendment of 2026-11-26): the starter prompts of the areas of an extension.
  ...extensionStarters(),
  {area: 'catalog', label: 'Connectors, plugins, and skills', prompt: 'Which connectors, plugins, and skills are enabled, and who can use them?'},
  {area: 'network', label: 'Network access', prompt: 'Summarize our network access policy.'},
  {area: 'models', label: 'Models and keys', prompt: 'Which models are registered, which key does each use, and which groups can use them?'},
  {area: 'access', label: 'Who has access', prompt: 'Who can use the connector '},
  {area: 'computer_sizes', label: 'Computer sizes', prompt: 'What is the default computer size, and who has a different size?'},
  // docs/editions.md: an extension that adds more company settings names them in this starter.
  {area: 'security', label: 'Security settings', prompt: slotText('assistant.settings-prompt', 'How are sign-in, retention, and the company security settings set?')},
  {area: 'announcements', label: 'Announcements', prompt: 'Which announcements are active or upcoming?'},
  {area: 'announcements', label: 'Post a banner', prompt: 'Draft an announcement banner for everyone: '},
];

export const adminAreaNames = (): Partial<Record<AdminArea, string>> => ({
  ...Object.fromEntries(extensionStarters().map(starter => [starter.area, starter.name])),
  people: 'people and invitations', groups: 'groups', company_model: 'the company model',
  catalog: 'connectors, plugins, and skills', network: 'network access',
  models: 'registered models and keys', access: 'who has access', computer_sizes: 'computer sizes',
  security: 'security settings', announcements: 'announcements',
});

/** The empty-state hint: the areas this administrator can ask about, in plain words. */
export function adminHint(areas: AdminArea[]) {
  const names = areas.map(area => adminAreaNames()[area]).filter((name): name is string => Boolean(name));
  if (!names.length) return 'Ask what you can do here.';
  const list = names.length > 1 ? `${names.slice(0, -1).join(', ')}, and ${names[names.length - 1]}` : names[0];
  return `Ask about ${list}. You can also ask what you can do here.`;
}

type Targets = {rail: HTMLElement};

function AssistantShell({targets}: {targets: Targets}) {
  const bot = useAssistantBot('admin');
  const followedInitial = useRef(false);
  useEffect(() => {
    if (!bot.id) return;
    const follow = (hash: string) => {
      const routine = linkedRoutine('admin', hash);
      if (routine) {
        chooseAssistantBot(bot.id!);
        window.dispatchEvent(new CustomEvent('platform:assistant-routine-results', {detail: {assistant: 'admin', id: routine}}));
        location.hash = '#drawer=agent-settings&section=routines';
      } else if (linkedAssistant('admin', hash)) {
        chooseAssistantBot(bot.id!);
      }
    };
    if (!followedInitial.current) {
      followedInitial.current = true;
      follow(firstHash('admin'));
    }
    const changed = (event: HashChangeEvent) => follow(new URL(event.newURL).hash);
    window.addEventListener('hashchange', changed);
    return () => window.removeEventListener('hashchange', changed);
  }, [bot.id]);

  if (!bot.id) return null;

  return createPortal(
    <ul className="bot-list assistant-rail-list" aria-label={ADMIN_NAME}>
      <li className="bot-rail-row" data-current={bot.current ? 'true' : undefined}>
        <button id="admin-assistant-entry" className={'bot-item' + (bot.current ? ' active' : '')} type="button" aria-pressed={bot.current}
          data-rail-tooltip={ADMIN_NAME} onClick={() => {
            if (document.getElementById('navigation-rail')?.closest('dialog[open]')) document.getElementById('close-navigation')?.click();
            chooseAssistantBot(bot.id!);
          }}>
          <span className="bot-avatar-shell"><span className="avatar small assistant-avatar" aria-hidden="true"><NavIcon name="settings"/></span></span>
          <span className="bot-text"><span className="bot-name"><span className="bot-title">{ADMIN_NAME}</span><span className="bot-tag">Admin</span></span>
            <span className="bot-preview">{ADMIN_SUBTITLE}</span></span>
        </button>
      </li>
    </ul>,
    targets.rail,
  );
}

/** Mount the Admin assistant's rail entry. */
export function mountAssistantShell(targets: Targets) {
  const host = document.createElement('div');
  host.hidden = true;
  document.body.appendChild(host);
  const root = createRoot(host);
  root.render(<AssistantShell targets={targets}/>);
  return {clear() { root.unmount(); host.remove(); }};
}
