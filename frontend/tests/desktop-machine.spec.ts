import {expect, test} from '@playwright/test';
import {
  canTransition,
  createInitialDesktopMachine,
  currentBoundCsrf,
  currentEpoch,
  currentSharedRun,
  deriveDesktopControls,
  desktopReducer,
  isClosing,
  isOpening,
  isTicketIssued,
  isWatching,
} from '../src/desktop/machine';

const init = (available = true) => createInitialDesktopMachine({
  available,
  caption: 'Computer',
  status: available ? 'Computer off' : 'Unavailable',
  note: '',
});

test('transition table enforces legal lifecycle transitions and rejects illegal jumps', () => {
  expect(canTransition('off', 'starting')).toBe(true);
  expect(canTransition('starting', 'connecting')).toBe(true);
  expect(canTransition('connecting', 'ready')).toBe(true);
  expect(canTransition('connecting', 'watching')).toBe(true);
  expect(canTransition('ready', 'releasing')).toBe(true);
  expect(canTransition('releasing', 'off')).toBe(true);

  expect(canTransition('off', 'ready')).toBe(false);
  expect(canTransition('off', 'watching')).toBe(false);
  expect(canTransition('starting', 'ready')).toBe(false);
  expect(canTransition('ready', 'starting')).toBe(false);
  expect(canTransition('watching', 'ready')).toBe(false);
  expect(canTransition('releasing', 'connecting')).toBe(false);

  const s = init();
  const staleReady = desktopReducer(s, {type: 'TRANSPORT_READY', epoch: 0, status: 'You have control', note: ''});
  expect(staleReady).toBe(s);

  // ANNOUNCE with a rejected phase transition still updates status text without altering session phase.
  const rejectedAnnounce = desktopReducer(s, {type: 'ANNOUNCE', status: 'Status updated', phase: 'ready'});
  expect(rejectedAnnounce.session.phase).toBe('off');
  expect(rejectedAnnounce.status).toBe('Status updated');
});

test('interactive open, connect, input-lock, and release cycle derives accurate controls', () => {
  let s = init(true);
  expect(deriveDesktopControls(s)).toMatchObject({phase: 'off', canOpen: true, canWatch: false, canHide: false, shortcuts: false});

  s = desktopReducer(s, {type: 'OPEN_START'});
  const epoch = currentEpoch(s);
  expect(isOpening(s)).toBe(true);
  expect(isTicketIssued(s)).toBe(false);
  expect(deriveDesktopControls(s)).toMatchObject({phase: 'starting', canOpen: false, botAvailable: false, canTake: false, canUse: false});

  s = desktopReducer(s, {type: 'OPEN_AUTHORIZED', epoch, csrf: 'desk-csrf'});
  expect(currentBoundCsrf(s)).toBe('desk-csrf');

  s = desktopReducer(s, {type: 'OPEN_TICKET_ISSUED', epoch});
  expect(isTicketIssued(s)).toBe(true);

  s = desktopReducer(s, {type: 'OPEN_DISPLAY_CONNECTING', epoch});
  expect(s.session.phase).toBe('connecting');
  expect(deriveDesktopControls(s)).toMatchObject({phase: 'connecting', canOpen: false, status: 'Connecting display…'});

  // Stale epoch transport ready is ignored.
  expect(desktopReducer(s, {type: 'TRANSPORT_READY', epoch: epoch - 1, status: 'bad', note: ''})).toBe(s);

  // Early INPUT_LOCK arriving while interactive connecting is preserved across TRANSPORT_READY.
  const earlyLocked = desktopReducer(s, {
    type: 'INPUT_LOCK',
    epoch,
    held: true,
    run: '22222222-2222-2222-2222-222222222222',
    status: 'The agent is using the browser',
    note: 'Waiting',
  });
  const readyFromEarly = desktopReducer(earlyLocked, {type: 'TRANSPORT_READY', epoch, status: 'You have control', note: 'Clipboard note'});
  expect(currentSharedRun(readyFromEarly)).toBe('22222222-2222-2222-2222-222222222222');
  expect(deriveDesktopControls(readyFromEarly).canTake).toBe(true);

  s = desktopReducer(s, {type: 'TRANSPORT_READY', epoch, status: 'You have control', note: 'Clipboard note'});
  expect(deriveDesktopControls(s)).toMatchObject({phase: 'ready', shortcuts: true, canTake: false, canOpen: false});

  s = desktopReducer(s, {
    type: 'INPUT_LOCK',
    epoch,
    held: true,
    run: '11111111-1111-1111-1111-111111111111',
    status: 'The agent is using the browser',
    note: 'Waiting',
  });
  expect(currentSharedRun(s)).toBe('11111111-1111-1111-1111-111111111111');
  expect(deriveDesktopControls(s).canTake).toBe(true);

  s = desktopReducer(s, {type: 'TAKE_START', run: '11111111-1111-1111-1111-111111111111', status: 'Taking control…'});
  expect(deriveDesktopControls(s).canTake).toBe(false);
  s = desktopReducer(s, {type: 'TAKE_END', run: '11111111-1111-1111-1111-111111111111'});
  expect(deriveDesktopControls(s).canTake).toBe(true);

  s = desktopReducer(s, {type: 'RELEASE_START', status: 'Releasing'});
  expect(isClosing(s)).toBe(true);
  expect(deriveDesktopControls(s)).toMatchObject({phase: 'releasing', canOpen: false, shortcuts: false});

  s = desktopReducer(s, {type: 'RELEASE_FINISHED', epoch: currentEpoch(s), reason: 'Computer released', outcome: 'off'});
  expect(isClosing(s)).toBe(false);
  expect(deriveDesktopControls(s)).toMatchObject({phase: 'off', canOpen: true, status: 'Computer released'});
});

test('idle watch poll preserves canOpen and watch lifecycle toggles canWatch/canHide/canUse', () => {
  let s = init(true);
  s = desktopReducer(s, {type: 'WATCH_SET_CSRF', csrf: 'watch-csrf'});
  s = desktopReducer(s, {
    type: 'WATCH_POLLED',
    watchState: 'idle',
    activeRun: null,
    mode: null,
    generation: null,
    status: 'No desktop connected here',
    note: '',
    phase: 'off',
  });
  expect(deriveDesktopControls(s)).toMatchObject({phase: 'off', canOpen: true, canWatch: false, canUse: false, botAvailable: false});

  s = desktopReducer(s, {
    type: 'WATCH_POLLED',
    watchState: 'available',
    activeRun: null,
    mode: 'automated',
    generation: 2,
    status: 'Computer on',
    note: 'Ready',
  });
  expect(deriveDesktopControls(s)).toMatchObject({canOpen: true, canWatch: true, canUse: true, canTake: false, botAvailable: true});

  s = desktopReducer(s, {type: 'WATCH_START'});
  expect(isWatching(s)).toBe(true);
  expect(deriveDesktopControls(s)).toMatchObject({phase: 'connecting', canWatch: false, canOpen: false, canHide: false});

  // WATCH_POLLED must not promote connecting -> watching before TRANSPORT_READY.
  s = desktopReducer(s, {
    type: 'WATCH_POLLED',
    watchState: 'available',
    activeRun: null,
    mode: 'automated',
    generation: 2,
    phase: 'watching',
  });
  expect(s.session.phase).toBe('connecting');
  expect(deriveDesktopControls(s)).toMatchObject({phase: 'connecting', canHide: false});

  s = desktopReducer(s, {type: 'TRANSPORT_READY', epoch: currentEpoch(s), status: 'Watching the agent', note: 'Watch note'});
  expect(deriveDesktopControls(s)).toMatchObject({phase: 'watching', canHide: true, canWatch: false, canUse: true});

  // FAILURE on a live session preserves boundCsrf, epoch, and watching mode.
  const watchEpoch = currentEpoch(s);
  s = desktopReducer(s, {type: 'FAILURE', error: 'Connection lost'});
  expect(s.session.phase).toBe('watching');
  expect(currentEpoch(s)).toBe(watchEpoch);
  expect(currentBoundCsrf(s)).toBe('watch-csrf');
  expect(isWatching(s)).toBe(true);
  expect(deriveDesktopControls(s)).toMatchObject({phase: 'failed', error: 'Connection lost', canOpen: false, canWatch: false});

  s = desktopReducer(s, {type: 'WATCH_POLL_FAILED'});
  expect(deriveDesktopControls(s)).toMatchObject({canWatch: false, canTake: false, canUse: false, botAvailable: false});
});

test('unconfirmed best-effort release keeps releasing status and restores canOpen and reopen', () => {
  let s = init(true);
  s = desktopReducer(s, {type: 'WATCH_SET_CSRF', csrf: 'watch-csrf'});
  s = desktopReducer(s, {
    type: 'WATCH_POLLED',
    watchState: 'available',
    activeRun: null,
    mode: 'automated',
    generation: 1,
  });
  s = desktopReducer(s, {type: 'OPEN_START'});
  s = desktopReducer(s, {type: 'OPEN_AUTHORIZED', epoch: currentEpoch(s), csrf: 'bound'});
  s = desktopReducer(s, {type: 'RELEASE_START', status: 'Releasing'});
  expect(currentBoundCsrf(s)).toBeNull();
  // Active in-flight release must not allow reopening or watching.
  expect(deriveDesktopControls(s)).toMatchObject({phase: 'releasing', canOpen: false, canWatch: false});
  expect(desktopReducer(s, {type: 'OPEN_START'})).toBe(s);
  expect(desktopReducer(s, {type: 'WATCH_START'})).toBe(s);

  const releasingEpoch = currentEpoch(s);
  s = desktopReducer(s, {type: 'RELEASE_UNCONFIRMED', epoch: releasingEpoch, status: 'Release not confirmed'});
  expect(isClosing(s)).toBe(false);
  expect(deriveDesktopControls(s)).toMatchObject({phase: 'releasing', status: 'Release not confirmed', canOpen: true, canWatch: true});

  const reopened = desktopReducer(s, {type: 'OPEN_START'});
  expect(reopened.session.phase).toBe('starting');
  expect(currentEpoch(reopened)).toBe(releasingEpoch + 1);
  expect(deriveDesktopControls(reopened)).toMatchObject({phase: 'starting', canOpen: false, canWatch: false});

  const rewatched = desktopReducer(s, {type: 'WATCH_START'});
  expect(rewatched.session).toMatchObject({phase: 'connecting', mode: 'watching'});
  expect(currentEpoch(rewatched)).toBe(releasingEpoch + 1);

  // RELEASE_UNCONFIRMED -> FAILURE -> WATCH_POLLED(off) clears displayFailed and reports 'off'.
  const failedRelease = desktopReducer(s, {type: 'FAILURE', error: 'Release failed'});
  expect(deriveDesktopControls(failedRelease).phase).toBe('failed');
  const polledOff = desktopReducer(failedRelease, {
    type: 'WATCH_POLLED',
    watchState: 'idle',
    activeRun: null,
    mode: null,
    generation: null,
    status: 'No desktop connected here',
    note: '',
    phase: 'off',
  });
  expect(polledOff.displayFailed).toBe(false);
  expect(deriveDesktopControls(polledOff).phase).toBe('off');
});
