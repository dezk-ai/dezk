// Browser test fake: actual pane rendering and turn publication, no service authority.
import {createRoot} from 'react-dom/client';
import {Panes, publishTurns} from '../../src/panes';
export {publishTurns};
export function mount(node: HTMLElement) {
  const root = createRoot(node);
  const panes = [{kind: 'activity'}];
  const state = {panes, shown: panes, popout: false, popped: [], room: 1, weights: [1, 1],
    look() {}, replace() {}, popOut() {}, close() {}};
  root.render(<Panes state={state as any} csrf="fixture" choices={{rooms: [], activity: true}}/>);
  return {clear: () => root.unmount()};
}
