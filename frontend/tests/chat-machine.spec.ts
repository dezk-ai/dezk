import {expect, test} from '@playwright/test';
import {
  chatMachineReducer,
  createChatMachineState,
  currentBotId,
  isAdmittingRequest,
  isBotAvailable,
  isBotMissing,
  isChoiceActive,
  isComputerOnDemand,
  isConversationEpochActive,
  isEpochActive,
  isFollowedActive,
  isStartupSuperseded,
  isStreamReconciling,
  isStreamResubscribing,
} from '../src/chat/machine';

test('bot availability is mutually exclusive and eliminates available+missing impossible states', () => {
  let s = createChatMachineState();
  expect(s.bot).toEqual({status: 'loading', hintBotId: null});
  expect(isBotAvailable(s)).toBe(false);
  expect(isBotMissing(s)).toBe(false);
  expect(isComputerOnDemand(s)).toBe(false);
  expect(currentBotId(s)).toBeNull();

  // Loading with a hint bot exposes the hint ID without claiming availability.
  s = chatMachineReducer(s, {type: 'BOT_LOADING', hintBotId: 'bot-hint'});
  expect(isBotAvailable(s)).toBe(false);
  expect(isBotMissing(s)).toBe(false);
  expect(currentBotId(s)).toBe('bot-hint');

  // Available carries botId and computerOnDemand.
  s = chatMachineReducer(s, {type: 'BOT_AVAILABLE', botId: 'bot-1', computerOnDemand: true});
  expect(isBotAvailable(s)).toBe(true);
  expect(isBotMissing(s)).toBe(false);
  expect(isComputerOnDemand(s)).toBe(true);
  expect(currentBotId(s)).toBe('bot-1');

  // Missing clears availability, on-demand, and currentBotId atomically.
  s = chatMachineReducer(s, {type: 'BOT_MISSING'});
  expect(isBotAvailable(s)).toBe(false);
  expect(isBotMissing(s)).toBe(true);
  expect(isComputerOnDemand(s)).toBe(false);
  expect(currentBotId(s)).toBeNull();

  // Failed open returns to clean loading state.
  s = chatMachineReducer(s, {type: 'CONVERSATION_OPEN_FAILED'});
  expect(s.bot).toEqual({status: 'loading', hintBotId: null});
  expect(isBotMissing(s)).toBe(false);
});

test('startup transitions respect superseded, ready, and unavailable terminal states', () => {
  let s = createChatMachineState();
  expect(s.startup).toBe('idle');

  s = chatMachineReducer(s, {type: 'STARTUP_AUTHORIZING'});
  expect(s.startup).toBe('authorizing');

  s = chatMachineReducer(s, {type: 'STARTUP_LOADING'});
  expect(s.startup).toBe('loading');

  s = chatMachineReducer(s, {type: 'STARTUP_RETRYING'});
  expect(s.startup).toBe('retrying');

  // Superseding startup prevents subsequent STARTUP_READY or STARTUP_RETRYING from overwriting it.
  s = chatMachineReducer(s, {type: 'STARTUP_SUPERSEDE'});
  expect(isStartupSuperseded(s)).toBe(true);
  expect(chatMachineReducer(s, {type: 'STARTUP_READY'})).toBe(s);
  expect(chatMachineReducer(s, {type: 'STARTUP_RETRYING'})).toBe(s);
  expect(chatMachineReducer(s, {type: 'STARTUP_UNAVAILABLE'})).toBe(s);

  // Normal ready path locks startup against later supersede.
  let ready = createChatMachineState();
  ready = chatMachineReducer(ready, {type: 'STARTUP_AUTHORIZING'});
  ready = chatMachineReducer(ready, {type: 'STARTUP_READY'});
  expect(ready.startup).toBe('ready');
  expect(chatMachineReducer(ready, {type: 'STARTUP_SUPERSEDE'}).startup).toBe('ready');
  expect(chatMachineReducer(ready, {type: 'STARTUP_UNAVAILABLE'}).startup).toBe('ready');
});

test('stream phase transitions are strictly epoch-guarded across conversation switches', () => {
  let s = createChatMachineState();
  s = chatMachineReducer(s, {type: 'CONVERSATION_OPEN_START'});
  const epoch1 = s.epoch;
  expect(epoch1).toBe(1);
  expect(isEpochActive(s, epoch1)).toBe(true);
  expect(isConversationEpochActive(s, epoch1, 'conv-1', 'conv-1')).toBe(true);
  expect(isConversationEpochActive(s, epoch1, 'conv-2', 'conv-1')).toBe(false);

  s = chatMachineReducer(s, {type: 'STREAM_CONNECTING', epoch: epoch1});
  expect(s.stream.phase).toBe('connecting');

  s = chatMachineReducer(s, {type: 'STREAM_BACKOFF', epoch: epoch1, failures: 3});
  expect(s.stream).toMatchObject({phase: 'backoff', failures: 3});

  // Streaming clears failure counter.
  s = chatMachineReducer(s, {type: 'STREAM_STREAMING', epoch: epoch1});
  expect(s.stream).toMatchObject({phase: 'streaming', failures: 0});

  // Resubscribe and consume.
  s = chatMachineReducer(s, {type: 'STREAM_RESUBSCRIBE'});
  expect(isStreamResubscribing(s)).toBe(true);
  s = chatMachineReducer(s, {type: 'STREAM_RESUBSCRIBE_CONSUMED', epoch: epoch1});
  expect(s.stream.phase).toBe('connecting');

  // Reconcile (non-stalled vs stalled). Non-stalled preserves the underlying stream phase.
  s = chatMachineReducer(s, {type: 'STREAM_RECONCILE_START', epoch: epoch1, stalled: false});
  expect(isStreamReconciling(s)).toBe(true);
  expect(s.stream.phase).toBe('connecting');
  s = chatMachineReducer(s, {type: 'STREAM_RECONCILE_END', epoch: epoch1});
  expect(isStreamReconciling(s)).toBe(false);
  expect(s.stream.phase).toBe('connecting');

  s = chatMachineReducer(s, {type: 'STREAM_RECONCILE_START', epoch: epoch1, stalled: true});
  expect(isStreamReconciling(s)).toBe(true);
  expect(isStreamResubscribing(s)).toBe(true);

  // A non-stalled reconcile while resubscribing must keep the resubscribe marker intact.
  s = chatMachineReducer(s, {type: 'STREAM_RECONCILE_START', epoch: epoch1, stalled: false});
  expect(isStreamReconciling(s)).toBe(true);
  expect(isStreamResubscribing(s)).toBe(true);
  s = chatMachineReducer(s, {type: 'STREAM_RECONCILE_END', epoch: epoch1});
  expect(isStreamReconciling(s)).toBe(false);
  expect(isStreamResubscribing(s)).toBe(true);
  expect(s.stream.phase).toBe('resubscribing');

  // Reconciling guard still engages even when stream phase is stopped.
  s = chatMachineReducer(s, {type: 'STREAM_STOPPED', epoch: epoch1});
  expect(isStreamResubscribing(s)).toBe(false);
  s = chatMachineReducer(s, {type: 'STREAM_RECONCILE_START', epoch: epoch1, stalled: false});
  expect(isStreamReconciling(s)).toBe(true);
  expect(isStreamResubscribing(s)).toBe(false);
  expect(s.stream.phase).toBe('stopped');

  // Opening a new conversation bumps epoch, keeps in-flight reconciling until finally, and ignores stale events from epoch1.
  s = chatMachineReducer(s, {type: 'CONVERSATION_OPEN_START'});
  expect(s.epoch).toBe(2);
  expect(isEpochActive(s, epoch1)).toBe(false);
  expect(s.stream).toEqual({phase: 'idle', epoch: 2, failures: 0, reconciling: true, resubscribing: false});
  // The original reconcile's finally clears reconciling even after epoch changed.
  s = chatMachineReducer(s, {type: 'STREAM_RECONCILE_END', epoch: epoch1});
  expect(isStreamReconciling(s)).toBe(false);

  expect(chatMachineReducer(s, {type: 'STREAM_STREAMING', epoch: epoch1})).toBe(s);
  expect(chatMachineReducer(s, {type: 'STREAM_BACKOFF', epoch: epoch1, failures: 5})).toBe(s);
  expect(chatMachineReducer(s, {type: 'STREAM_RECONCILE_START', epoch: epoch1, stalled: true})).toBe(s);
  expect(chatMachineReducer(s, {type: 'STREAM_STOPPED', epoch: epoch1})).toBe(s);
});

test('submission tracks foreground phase while preserving background admittingRequests across switches', () => {
  let s = createChatMachineState();
  s = chatMachineReducer(s, {type: 'SUBMISSION_UPLOAD_START'});
  expect(s.submission.phase).toBe('uploading');
  s = chatMachineReducer(s, {type: 'SUBMISSION_UPLOAD_END'});
  expect(s.submission.phase).toBe('idle');

  s = chatMachineReducer(s, {type: 'ADMISSION_START', request: 'req-1'});
  expect(s.submission.phase).toBe('admitting');
  expect(s.submission.activeRequest).toBe('req-1');
  expect(isAdmittingRequest(s, 'req-1')).toBe(true);

  // Switching conversations leaves the foreground wait but keeps req-1 in admittingRequests.
  s = chatMachineReducer(s, {type: 'CONVERSATION_OPEN_START'});
  expect(s.submission.phase).toBe('idle');
  expect(s.submission.activeRequest).toBeNull();
  expect(isAdmittingRequest(s, 'req-1')).toBe(true);

  // Starting a second request keeps both tracked until each finishes.
  s = chatMachineReducer(s, {type: 'ADMISSION_START', request: 'req-2'});
  s = chatMachineReducer(s, {type: 'ADMISSION_LEFT'});
  expect(s.submission.phase).toBe('idle');
  expect(isAdmittingRequest(s, 'req-1')).toBe(true);
  expect(isAdmittingRequest(s, 'req-2')).toBe(true);

  s = chatMachineReducer(s, {type: 'ADMISSION_FINISH', request: 'req-1'});
  expect(isAdmittingRequest(s, 'req-1')).toBe(false);
  expect(isAdmittingRequest(s, 'req-2')).toBe(true);

  s = chatMachineReducer(s, {type: 'ADMISSION_FINISH', request: 'req-2'});
  expect(isAdmittingRequest(s, 'req-2')).toBe(false);

  // STOP_RUN_START / STOP_RUN_END track stopping per run without clobbering active admission phase.
  s = chatMachineReducer(s, {type: 'ADMISSION_START', request: 'req-stop'});
  s = chatMachineReducer(s, {type: 'STOP_RUN_START', run: 'run-a'});
  expect(s.submission.phase).toBe('admitting');
  expect(s.submission.activeRequest).toBe('req-stop');
  expect(s.submission.stoppingRuns.has('run-a')).toBe(true);
  expect(s.submission.stoppingRuns.has('run-b')).toBe(false);
  s = chatMachineReducer(s, {type: 'STOP_RUN_START', run: 'run-b'});
  expect(s.submission.stoppingRuns.has('run-a')).toBe(true);
  expect(s.submission.stoppingRuns.has('run-b')).toBe(true);
  s = chatMachineReducer(s, {type: 'STOP_RUN_END', run: 'run-a'});
  expect(s.submission.stoppingRuns.has('run-a')).toBe(false);
  expect(s.submission.stoppingRuns.has('run-b')).toBe(true);
  s = chatMachineReducer(s, {type: 'STOP_RUN_END', run: 'run-b'});
  expect(s.submission.stoppingRuns.size).toBe(0);
  expect(s.submission.phase).toBe('admitting');
  expect(s.submission.activeRequest).toBe('req-stop');
  s = chatMachineReducer(s, {type: 'ADMISSION_FINISH', request: 'req-stop'});
  expect(s.submission.phase).toBe('idle');
  expect(s.submission.activeRequest).toBeNull();
  expect(s.submission.stoppingRuns.size).toBe(0);
});

test('choice and followed guards plus irreversible SHUTDOWN', () => {
  let s = createChatMachineState();
  s = chatMachineReducer(s, {type: 'BOT_CHOICE_START', botId: 'bot-a'});
  expect(isChoiceActive(s, 1)).toBe(true);
  expect(s.selectingBot).toBeNull();
  expect(isStartupSuperseded(s)).toBe(true);

  // Only BOT_SELECT_START / BOT_SELECT_END own selectingBot.
  s = chatMachineReducer(s, {type: 'BOT_SELECT_START', botId: 'bot-a'});
  expect(s.selectingBot).toBe('bot-a');
  // Mismatched BOT_SELECT_END keeps selectingBot; matching clears it.
  s = chatMachineReducer(s, {type: 'BOT_SELECT_END', botId: 'bot-b'});
  expect(s.selectingBot).toBe('bot-a');
  s = chatMachineReducer(s, {type: 'BOT_SELECT_END', botId: 'bot-a'});
  expect(s.selectingBot).toBeNull();

  s = chatMachineReducer(s, {type: 'LINK_FOLLOWED'});
  expect(isFollowedActive(s, 1)).toBe(true);

  s = chatMachineReducer(s, {type: 'ADMISSION_START', request: 'req-x'});
  const prevEpoch = s.epoch;
  s = chatMachineReducer(s, {type: 'SHUTDOWN'});
  expect(s.stopped).toBe(true);
  expect(s.epoch).toBe(prevEpoch + 1);
  expect(s.stream.phase).toBe('stopped');
  expect(s.submission.admittingRequests.size).toBe(0);
  expect(isChoiceActive(s, 1)).toBe(false);
  expect(isFollowedActive(s, 1)).toBe(false);

  // Terminal state ignores further events.
  expect(chatMachineReducer(s, {type: 'CONVERSATION_OPEN_START'})).toBe(s);
  expect(chatMachineReducer(s, {type: 'BOT_AVAILABLE', botId: 'bot-a', computerOnDemand: false})).toBe(s);
  expect(chatMachineReducer(s, {type: 'SHUTDOWN'})).toBe(s);
});
