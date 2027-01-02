/* Hash routes (ADR 0084 standalone entry). The fragment is a query string:
 * `#conversation=<uuid>`, optionally with `drawer=<name>`, `tab=<name>` and
 * `room=<uuid>` for an open room (GUI sweep), and `section=<name>` for a
 * Security or Network tab section, and `pane=<spec>` once for each pane beside the chat (ADR 0178),
 * and `at=<seconds>` for the timeline's moment (ADR 0178); no `at` is live.
 * A route selects what to show and grants nothing: the chat edge answers "not
 * found" for a foreign or unknown conversation. Unknown names open nothing. */
import {registeredEntries} from './slots';

/* docs/editions.md: the open drawers and Admin tabs. An extension adds a Company page (slot `shell.drawer`) or an Admin
 * tab (slot `settings.tab`) under the identifier of its entry, and an Account page (slot `account.page`) may name the old
 * drawers that open it; the open edition has no such name. */
export const DRAWERS = ['connectors', 'account', 'agent-settings', 'apps', 'library', 'routines', 'alerts', 'chat-bots', 'settings', 'activity'] as const;
export const TABS = ['overview', 'models', 'voice', 'connectors', 'skills', 'network', 'people', 'groups', 'activity', 'security'] as const;
export type Drawer = typeof DRAWERS[number] | (string & {});
export type Tab = typeof TABS[number] | (string & {});
const NAME = /^[a-z][a-z-]{0,31}$/;
const names = (open: readonly string[], added: () => string[], value: string | null | undefined) =>
  !!value && (open.includes(value) || NAME.test(value) && added().includes(value));
/** Whether a drawer or an Admin tab has this name in this edition. */
export const isDrawer = (value: string | null | undefined): value is Drawer => names(DRAWERS, () => [
  ...registeredEntries('shell.drawer').map(entry => entry.id),
  ...registeredEntries('account.page').flatMap(entry => (entry.data as {drawers?: string[]} | undefined)?.drawers ?? [])], value);
export const isTab = (value: string | null | undefined): value is Tab =>
  names(TABS, () => registeredEntries('settings.tab').map(entry => entry.id), value);
// ADR 0178: the panes beside the chat, each a closed spec that panes.tsx parses; at most four.
export type Route = {conversation: string | null; drawer: Drawer | null; tab: Tab | null; room: string | null; section: string | null; panes: string[]; popout?: boolean; at?: number | null; editConnector?:string};

const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const SECTION = /^[a-z][a-z-]{0,31}$/;
const PANE = /^(empty|activity|desktop|files|diagram:d\d{1,6}|(room|app|page):[0-9a-f-]{36}|steps(:[0-9a-f-]{36})?|(version|attachment):[0-9a-f-]{36}:[0-9a-f-]{36}|file:[^\u0000-\u001f\u007f]{1,600}|roomfile:[0-9a-f-]{36}:[^\u0000-\u001f\u007f/\\]{1,120})$/;
// A moment is Unix seconds with at most three decimals, from 2001 to 2286.
const AT = /^[1-9][0-9]{8,9}(\.[0-9]{1,3})?$/;
const momentOf = (value: string | null) => value && AT.test(value) ? Number(value) : null;
const panesOf = (values: string[]) => values.filter(value => PANE.test(value)).slice(0, 4);

export function parseRoute(hash: string): Route {
  const values = new URLSearchParams(hash.replace(/^#/, ''));
  const conversation = values.get('conversation');
  const drawer = values.get('drawer') as Drawer | null;
  const tab = values.get('tab') as Tab | null;
  const room = values.get('room');
  const section = values.get('section');
  const at = momentOf(values.get('at'));
  return {
    conversation: conversation && UUID.test(conversation) ? conversation : null,
    drawer: isDrawer(drawer) ? drawer : null,
    tab: isTab(tab) ? tab : null,
    room: room && UUID.test(room) ? room : null,
    section: section && SECTION.test(section) ? section : null,
    panes: panesOf(values.getAll('pane')),
    ...(drawer==='settings'&&tab==='connectors'&&/^[a-z][a-z0-9_-]{0,31}$/.test(values.get('edit_connector')||'')
      ? {editConnector:values.get('edit_connector')!}:{}),
    // ADR 0178: a window that holds one popped-out pane.
    popout: values.get('popout') === '1',
    // No moment is live; the key is left out so a live route keeps its shape.
    ...(at === null ? {} : {at}),
  };
}

export function formatRoute(route: Partial<Route>): string {
  const values = new URLSearchParams();
  if (route.conversation && UUID.test(route.conversation)) values.set('conversation', route.conversation);
  if (isDrawer(route.drawer)) values.set('drawer', route.drawer);
  if (isTab(route.tab)) values.set('tab', route.tab);
  if (route.room && UUID.test(route.room)) values.set('room', route.room);
  if (route.section && SECTION.test(route.section)) values.set('section', route.section);
  if (route.drawer==='settings'&&route.tab==='connectors'&&route.editConnector&&/^[a-z][a-z0-9_-]{0,31}$/.test(route.editConnector))
    values.set('edit_connector',route.editConnector);
  for (const pane of panesOf(route.panes || [])) values.append('pane', pane);
  if (route.popout) values.set('popout', '1');
  if (typeof route.at === 'number' && momentOf(String(route.at)) !== null) values.set('at', String(route.at));
  return values.toString();
}
