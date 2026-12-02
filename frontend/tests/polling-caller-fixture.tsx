/* Synthetic adapter for the real callers. Private names are
 * exported only by the measurement build plugin; no caller body is replaced. */
// docs/editions.md (amendment of 2026-11-26): first, so the extension registers its slot entries, as in the chat bundle.
import '@extensions/chat';
import {createRoot} from 'react-dom/client';
import {offerSlots, Slot, type Offered} from '../src/slots';
import {flushSync} from 'react-dom';
// @ts-expect-error The isolated measurement build exposes these private symbols.
import {measuredUseRelay, MeasuredCards} from '../src/assistant-bots';
import {AlertCenter} from '../src/alert-center';
import {Announcements} from '../src/announcements';
import {UpdateNotices} from '../src/update-notice';
import {useApps} from '../src/app-pane';
import {useApprovals} from '../src/approvals';
// @ts-expect-error The isolated measurement build exposes this private symbol.
import {MeasuredRooms} from '../src/rooms';
import {ReviewQueue} from '../src/console-frame';
// @ts-expect-error The isolated measurement build exposes this private symbol.
import {MeasuredComputer} from '../src/computers';

const id = '20000000-0000-4000-8000-000000000001';
const noop = () => {};
const rooms = {rooms: [], colleagues: [], viewer: id, chat: true, sources: []};
function Relay() { measuredUseRelay(true, false); return null; }
function Apps() { useApps(true); return null; }
function Approvals() { useApprovals(id); return null; }

/** The mount options of a fixture. docs/editions.md: an extension's spec names a slot entry of its own with its props. */
type MountOptions = {slot?: {name: string; props: Record<string, unknown>}};

const fixtures: Record<string, (options: MountOptions) => React.ReactNode> = {
  relay: () => <Relay/>,
  cards: () => <MeasuredCards kind="admin_assistant" conversation={id}/>,
  alerts: () => <AlertCenter csrf="synthetic" onUnreadChange={noop}/>,
  announcements: () => <Announcements csrf="synthetic" config={{feed_url: '/fixture/feed', dismiss_url: '/fixture/dismiss', context: 'synthetic'}}/>,
  release: () => <UpdateNotices/>,
  apps: () => <Apps/>,
  approvals: () => <Approvals/>,
  rooms: () => <MeasuredRooms initial={rooms} csrf="synthetic" targets={{rail: document.getElementById('rail')!, main: document.getElementById('main')!, panel: document.getElementById('panel')!}}/>,
  reviews: () => <ReviewQueue/>,
  slot: ({slot}) => <Slot name={slot!.name as any} props={slot!.props}/>,
  maintenance: () => <MeasuredComputer csrf="synthetic" open={true} desktop={{configured: true, provisioned: true, locked_down: false, state: 'running'}} recovery={null}/>,
};

let root: ReturnType<typeof createRoot>;
(window as any).callerFixture = {
  mount(name: string, offered: Offered, options: MountOptions = {}) {
    offerSlots(offered);
    root = createRoot(document.getElementById('fixture')!);
    flushSync(() => root.render(fixtures[name](options)));
    if (name === 'maintenance') flushSync(() => window.dispatchEvent(new CustomEvent('platform-computer-maintenance', {detail: {mode: 'restart'}})));
  },
  unmount() { flushSync(() => root.unmount()); },
};
