/* Generated-only transport for the actual global pill callers.
 * Scheduling, component bodies and identity guards are the product code. */
// docs/editions.md (amendment of 2026-11-26): the extension registers its slot entries first, and the page offers them.
import '@extensions/chat';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {StatusPills} from '../src/status-pills';
import {ModelPill, BotModelField, setCurrentBot} from '../src/model-pill';
import {offerSlots, type Offered} from '../src/slots';

export const bot = '30000000-0000-4000-8000-000000000001';
let root: ReturnType<typeof createRoot>;
(window as any).pillFixture = {
  mount(kind: 'status' | 'model', offered: Offered = {}) {
    offerSlots(offered);
    setCurrentBot(kind === 'model' ? bot : null);
    root = createRoot(document.getElementById('fixture')!);
    flushSync(() => root.render(kind === 'status' ? <StatusPills onOpen={() => {}}/>
      : <><ModelPill/><BotModelField bot={bot} draft={{}} change={() => {}} disabled={false}/></>));
  },
  unmount() {flushSync(() => root.unmount());},
};
