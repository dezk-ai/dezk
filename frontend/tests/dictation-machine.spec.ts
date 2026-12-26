import {expect, test} from '@playwright/test';
import {
  VOICE_MODE_TRANSITIONS,
  createVoiceMachineState,
  deriveCapturePhase,
  isModeTransitionAllowed,
  planReconcile,
  voiceReducer,
  type ActiveHandles,
  type ReconcileCapabilities,
} from '../src/dictation/machine';
import type {VoiceHostContext, VoiceSnapshot} from '../src/dictation/types';

const makeSnap = (overrides: Partial<VoiceSnapshot> = {}): VoiceSnapshot => ({
  enabled: true,
  wakeAllowed: true,
  mode: 'off',
  returnToWake: false,
  ui: {phase: 'idle'},
  wake: {loading: false, stage: '', progress: null, suspended: false},
  enrollStatus: '',
  ended: '',
  ...overrides,
});

const makeHost = (overrides: Partial<VoiceHostContext> = {}): VoiceHostContext => ({
  draft: 1,
  text: '',
  attached: null,
  disabled: false,
  turnRunning: false,
  voiceSpeaking: false,
  interrupt: true,
  sends: true,
  onText: () => {},
  onSend: () => {},
  ...overrides,
});

const makeCaps = (overrides: Partial<ReconcileCapabilities> = {}): ReconcileCapabilities => ({
  available: true,
  hidden: false,
  wakeWordSupported: true,
  bargeInSupported: true,
  ...overrides,
});

const makeHandles = (overrides: Partial<ActiveHandles> = {}): ActiveHandles => ({
  hasRecorder: false,
  hasBarge: false,
  bargeCapturing: false,
  hasWake: false,
  wakeCapturing: false,
  ...overrides,
});

test('VOICE_MODE_TRANSITIONS allows explicit transitions across off, standby, handsfree, and enrolling', () => {
  expect(VOICE_MODE_TRANSITIONS.off).toEqual(['standby', 'handsfree', 'enrolling']);
  expect(VOICE_MODE_TRANSITIONS.standby).toEqual(['off', 'handsfree', 'enrolling']);
  expect(VOICE_MODE_TRANSITIONS.handsfree).toEqual(['off', 'standby', 'enrolling']);
  expect(VOICE_MODE_TRANSITIONS.enrolling).toEqual(['off', 'standby', 'handsfree']);
  expect(isModeTransitionAllowed('off', 'handsfree')).toBe(true);
  expect(isModeTransitionAllowed('handsfree', 'handsfree')).toBe(true);
});

test('deriveCapturePhase maps every UI phase cleanly', () => {
  expect(deriveCapturePhase({phase: 'idle'})).toBe('idle');
  expect(deriveCapturePhase({phase: 'notice', text: 'ok', error: false})).toBe('idle');
  expect(deriveCapturePhase({phase: 'opening', source: 'ptt'})).toBe('opening');
  expect(deriveCapturePhase({phase: 'recording', source: 'auto', seconds: 3, heard: true})).toBe('recording');
  expect(deriveCapturePhase({phase: 'sending'})).toBe('sending');
  expect(deriveCapturePhase({phase: 'pending', text: 'hello', seconds: 2})).toBe('pending-send');
});

test('MODE_TRANSITION respects skip-initial-arm and cleans up prior sessions', () => {
  // Bare wake sets skip-initial-arm so entering handsfree does not immediately re-record over the greeting.
  const s = createVoiceMachineState();
  const wakeOnly = voiceReducer(s, {type: 'WAKE_ONLY_DETECTED', canEnterVoiceMode: true});
  expect(wakeOnly.state.arm).toBe('skip-initial-arm');
  expect(wakeOnly.effects.some(e => e.type === 'SET_MODE' && e.enabled)).toBe(true);
  expect(wakeOnly.effects.some(e => e.type === 'SPEAK_WAKE_GREETING')).toBe(true);

  const entered = voiceReducer(wakeOnly.state, {
    type: 'MODE_TRANSITION',
    prev: 'standby',
    next: 'handsfree',
    ui: {phase: 'idle'},
    hasWake: true,
    wakeCapturing: false,
    hasRecorder: false,
    hasBarge: false,
  });
  expect(entered.state.arm).toBe('disarmed');
  expect(entered.effects.some(e => e.type === 'CANCEL_WAKE' && !e.terminate)).toBe(true);

  // If the greeting was not spoken, handsfree arms immediately.
  const greetingFallback = voiceReducer(entered.state, {type: 'GREETING_NOT_SPOKEN', mode: 'handsfree'});
  expect(greetingFallback.state.arm).toBe('armed');
  expect(greetingFallback.effects).toEqual([{type: 'RECONCILE'}]);

  // Normal entry into handsfree arms automatically.
  const normalEnter = voiceReducer(createVoiceMachineState(), {
    type: 'MODE_TRANSITION',
    prev: 'off',
    next: 'handsfree',
    ui: {phase: 'idle'},
    hasWake: false,
    wakeCapturing: false,
    hasRecorder: false,
    hasBarge: false,
  });
  expect(normalEnter.state.arm).toBe('armed');
  expect(normalEnter.state.mode).toBe('handsfree');

  // Entering enrolling cancels wake, barge, and discards hands-free capture.
  const enroll = voiceReducer(normalEnter.state, {
    type: 'MODE_TRANSITION',
    prev: 'handsfree',
    next: 'enrolling',
    ui: {phase: 'recording', source: 'auto', seconds: 1, heard: false},
    hasWake: true,
    wakeCapturing: true,
    hasRecorder: true,
    hasBarge: true,
  });
  expect(enroll.state.arm).toBe('disarmed');
  expect(enroll.state.drop).toBe(true);
  expect(enroll.effects.map(e => e.type)).toEqual(
    expect.arrayContaining(['CANCEL_WAKE', 'CANCEL_BARGE', 'DISCARD_HANDS_FREE', 'RECONCILE']),
  );

  // Turning off terminates VAD worker when no capture handles remain.
  const off = voiceReducer(createVoiceMachineState(), {
    type: 'MODE_TRANSITION',
    prev: 'handsfree',
    next: 'off',
    ui: {phase: 'idle'},
    hasWake: false,
    wakeCapturing: false,
    hasRecorder: false,
    hasBarge: false,
  });
  expect(off.effects.map(e => e.type)).toContain('TERMINATE_VAD');
});

test('HOST_SYNC draft change discards active non-PTT capture and returns to wake standby when enabled', () => {
  const s = {...createVoiceMachineState(), originDraft: 1, shownDraft: 1, mode: 'handsfree' as const};
  const res = voiceReducer(s, {
    type: 'HOST_SYNC',
    draft: 2,
    draftChanged: true,
    text: '',
    attachedChanged: false,
    disabled: false,
    sends: true,
    available: true,
    hidden: false,
    turnRunning: false,
    prevTurnRunning: false,
    voiceSpeaking: false,
    prevVoiceSpeaking: false,
    snap: makeSnap({mode: 'handsfree', ui: {phase: 'recording', source: 'auto', seconds: 2, heard: true}}),
    hasRecorder: true,
    bargeCapturing: false,
    wakeCapturing: false,
    hasReturnToWake: true,
  });
  expect(res.state.shownDraft).toBe(2);
  expect(res.state.drop).toBe(false);
  expect(res.effects).toEqual(expect.arrayContaining([
    {type: 'STOP_RECORDER', discard: true, resume: true},
    {type: 'RETURN_TO_WAKE_STANDBY'},
    {type: 'RECONCILE'},
  ]));

  // Draft change during opening without recorder bumps pressSeq and releases hold.
  const openingDraft = voiceReducer(
    {...createVoiceMachineState(), pressSeq: 2, held: true, capture: 'opening'},
    {
      type: 'HOST_SYNC',
      draft: 3,
      draftChanged: true,
      text: '',
      attachedChanged: false,
      disabled: false,
      sends: true,
      available: true,
      hidden: false,
      turnRunning: false,
      prevTurnRunning: false,
      voiceSpeaking: false,
      prevVoiceSpeaking: false,
      snap: makeSnap({mode: 'off', ui: {phase: 'opening', source: 'ptt'}}),
      hasRecorder: false,
      bargeCapturing: false,
      wakeCapturing: false,
      hasReturnToWake: false,
    },
  );
  expect(openingDraft.state.pressSeq).toBe(3);
  expect(openingDraft.effects.some(e => e.type === 'HOLD_READING' && !e.held && e.resume)).toBe(true);
  expect(openingDraft.effects.some(e => e.type === 'SET_UI' && typeof e.updater === 'object' && e.updater.phase === 'idle')).toBe(true);

  // Non-draft HOST_SYNC with changed pending text resets pending UI phase back to idle.
  const pendingCleared = voiceReducer(
    {...createVoiceMachineState(), capture: 'pending-send'},
    {
      type: 'HOST_SYNC',
      draft: 2,
      draftChanged: false,
      text: 'edited',
      attachedChanged: false,
      disabled: false,
      sends: true,
      available: true,
      hidden: false,
      turnRunning: false,
      prevTurnRunning: false,
      voiceSpeaking: false,
      prevVoiceSpeaking: false,
      snap: makeSnap({mode: 'handsfree', ui: {phase: 'pending', text: 'original', seconds: 2}}),
      hasRecorder: false,
      bargeCapturing: false,
      wakeCapturing: false,
      hasReturnToWake: false,
    },
  );
  expect(pendingCleared.effects.some(e => e.type === 'STOP_WAITING_TIMER')).toBe(true);
  const uiUpdater = pendingCleared.effects.find(e => e.type === 'SET_UI' && typeof e.updater === 'function');
  expect(uiUpdater && uiUpdater.type === 'SET_UI' && typeof uiUpdater.updater === 'function'
    ? uiUpdater.updater({phase: 'pending', text: 'original', seconds: 2})
    : null).toEqual({phase: 'idle'});

  // VISIBILITY_HIDDEN during opening without recorder bumps pressSeq and turns off standby fallback.
  const hiddenOpening = voiceReducer(
    {...createVoiceMachineState(), pressSeq: 4, held: true, capture: 'opening'},
    {
      type: 'VISIBILITY_HIDDEN',
      snap: makeSnap({mode: 'handsfree', ui: {phase: 'opening', source: 'ptt'}}),
      wakeEnabled: true,
      shouldReturnStandby: true,
      wakeCapturing: false,
      hasRecorder: false,
    },
  );
  expect(hiddenOpening.state.pressSeq).toBe(5);
  expect(hiddenOpening.effects.some(e => e.type === 'SET_WAKE_STANDBY' && !e.enabled && e.onlyIfStandby)).toBe(true);
  expect(hiddenOpening.effects.some(e => e.type === 'HOLD_READING' && !e.held && e.resume)).toBe(true);

  // Auto opening without recorder does not emit HOLD_READING resume on draft change or hide.
  const autoHiddenOpening = voiceReducer(
    {...createVoiceMachineState(), pressSeq: 6, held: true, capture: 'opening'},
    {
      type: 'VISIBILITY_HIDDEN',
      snap: makeSnap({mode: 'handsfree', ui: {phase: 'opening', source: 'auto'}}),
      wakeEnabled: true,
      shouldReturnStandby: false,
      wakeCapturing: false,
      hasRecorder: false,
    },
  );
  expect(autoHiddenOpening.state.pressSeq).toBe(7);
  expect(autoHiddenOpening.effects.some(e => e.type === 'HOLD_READING')).toBe(false);

  // HOST_DETACH during opening without recorder invalidates pressSeq and resets UI to idle.
  const detachedOpening = voiceReducer(
    {...createVoiceMachineState(), pressSeq: 8, held: true, capture: 'opening'},
    {type: 'HOST_DETACH', hasRecorder: false, ui: {phase: 'opening', source: 'ptt'}},
  );
  expect(detachedOpening.state.pressSeq).toBe(9);
  expect(detachedOpening.effects.some(e => e.type === 'SET_UI' && typeof e.updater === 'object' && e.updater.phase === 'idle')).toBe(true);
});

test('START_REQUESTED and STOP_REQUESTED manage pressSeq, held, drop, and monitor finish/cancel', () => {
  const s = createVoiceMachineState();
  const started = voiceReducer(s, {
    type: 'START_REQUESTED',
    auto: false,
    disabled: false,
    uiPhase: 'idle',
    hasActiveCapture: false,
    draft: 3,
  });
  expect(started.state).toMatchObject({pressSeq: 1, held: true, drop: false, originDraft: 3, capture: 'opening'});
  expect(started.effects).toEqual(expect.arrayContaining([
    {type: 'CANCEL_BARGE', resume: true},
    {type: 'CANCEL_WAKE', terminate: false, resume: true},
    {type: 'START_RECORDING_SESSION', auto: false, disabled: false, mine: 1},
  ]));

  // Duplicate start while opening is ignored.
  const ignored = voiceReducer(started.state, {
    type: 'START_REQUESTED',
    auto: false,
    disabled: false,
    uiPhase: 'opening',
    hasActiveCapture: false,
    draft: 3,
  });
  expect(ignored.effects).toEqual([]);

  // Stopping while opening increments pressSeq to invalidate the pending open and releases reading hold for PTT.
  const stoppedOpening = voiceReducer(started.state, {
    type: 'STOP_REQUESTED',
    discard: false,
    resume: true,
    ui: {phase: 'opening', source: 'ptt'},
    hasRecorder: false,
    recorderRecording: false,
    bargeCapturing: true,
    wakeCapturing: false,
  });
  expect(stoppedOpening.state).toMatchObject({pressSeq: 2, held: false, capture: 'idle'});
  expect(stoppedOpening.effects).toEqual(expect.arrayContaining([
    {type: 'FINISH_BARGE'},
    {type: 'HOLD_READING', held: false, immediate: false, resume: true},
  ]));
});

test('TRANSCRIPT_DELIVERED and CLIP_SUBMIT_ERROR handle auto-send delay, local voice commands, empty clip floor learning, and submit errors', () => {
  const base = {...createVoiceMachineState(), originDraft: 1, shownDraft: 1, lastClipFloor: 0.05, ambientFloor: 0.01};

  // Auto-send with delay enters pending-send and starts waiting timer.
  const delayed = voiceReducer(base, {
    type: 'TRANSCRIPT_DELIVERED',
    transcript: 'Hello world',
    auto: true,
    stripWake: false,
    fromWake: false,
    fromBarge: false,
    snap: makeSnap({mode: 'handsfree'}),
    currentText: '',
    wakePhrase: 'Hey Dezk',
    sendsDictation: true,
    commandShaped: false,
    turnRunning: false,
    voiceSpeaking: false,
    canReturnStandby: false,
    canEnterVoiceMode: false,
    voiceModeSupported: true,
    maxNoiseFloor: 0.12,
    sendDelayMs: 1500,
  });
  expect(delayed.state.capture).toBe('pending-send');
  expect(delayed.state.lastClipFloor).toBe(0);
  expect(delayed.effects).toEqual(expect.arrayContaining([
    {type: 'DELIVER_TEXT', text: 'Hello world', autoSend: true},
    {type: 'START_WAITING_TIMER', words: 'Hello world', delayMs: 1500},
  ]));

  // Local voice command "turn off voice mode" exits handsfree instead of delivering text.
  const cmd = voiceReducer(base, {
    type: 'TRANSCRIPT_DELIVERED',
    transcript: 'turn off voice mode',
    auto: true,
    stripWake: false,
    fromWake: false,
    fromBarge: false,
    snap: makeSnap({mode: 'handsfree'}),
    currentText: '',
    wakePhrase: 'Hey Dezk',
    sendsDictation: true,
    commandShaped: false,
    turnRunning: false,
    voiceSpeaking: false,
    canReturnStandby: false,
    canEnterVoiceMode: false,
    voiceModeSupported: true,
    maxNoiseFloor: 0.12,
    sendDelayMs: 0,
  });
  expect(cmd.effects.some(e => e.type === 'DELIVER_TEXT')).toBe(false);
  expect(cmd.effects.some(e => e.type === 'SET_MODE' && !e.enabled)).toBe(true);

  // Empty auto clip learns capped ambient noise floor and re-arms.
  const empty = voiceReducer(base, {
    type: 'TRANSCRIPT_DELIVERED',
    transcript: '',
    auto: true,
    stripWake: false,
    fromWake: false,
    fromBarge: false,
    snap: makeSnap({mode: 'handsfree'}),
    currentText: '',
    wakePhrase: 'Hey Dezk',
    sendsDictation: true,
    commandShaped: false,
    turnRunning: false,
    voiceSpeaking: false,
    canReturnStandby: false,
    canEnterVoiceMode: false,
    voiceModeSupported: true,
    maxNoiseFloor: 0.12,
    sendDelayMs: 0,
  });
  expect(empty.state.ambientFloor).toBe(0.05);
  expect(empty.state.lastClipFloor).toBe(0);
  expect(empty.state.arm).toBe('armed');

  const s = createVoiceMachineState();
  const nonStandbyErr = voiceReducer(s, {type: 'CLIP_SUBMIT_ERROR', message: '424 refused', standby: false});
  expect(nonStandbyErr.effects[0]).toEqual({type: 'SET_UI', updater: {phase: 'idle'}});
  const standbyErr = voiceReducer(s, {type: 'CLIP_SUBMIT_ERROR', message: '424 refused', standby: true});
  expect(standbyErr.effects[0]).toEqual({type: 'SET_UI', updater: {phase: 'notice', error: true, text: '424 refused'}});
});

test('planReconcile selects wake, barge, auto-recording, and idle discard deterministically', () => {
  // Standby idle starts wake monitor.
  const wakePlan = planReconcile(
    createVoiceMachineState(),
    makeSnap({mode: 'standby'}),
    makeHost(),
    makeCaps(),
    makeHandles(),
  );
  expect(wakePlan.effects).toEqual([{type: 'START_WAKE_MONITOR'}]);

  // Handsfree while speaking starts barge monitor.
  const bargePlan = planReconcile(
    createVoiceMachineState(),
    makeSnap({mode: 'handsfree'}),
    makeHost({voiceSpeaking: true}),
    makeCaps(),
    makeHandles(),
  );
  expect(bargePlan.effects).toEqual([{type: 'START_BARGE_MONITOR'}]);

  // Armed handsfree when idle starts auto recording and disarms.
  const armPlan = planReconcile(
    {...createVoiceMachineState(), arm: 'armed'},
    makeSnap({mode: 'handsfree'}),
    makeHost(),
    makeCaps(),
    makeHandles(),
  );
  expect(armPlan.state.arm).toBe('disarmed');
  expect(armPlan.effects).toEqual([{type: 'START_RECORDING_SESSION', auto: true, disabled: false, mine: -1}]);

  // Running turn discards unheard auto recording.
  const discardPlan = planReconcile(
    createVoiceMachineState(),
    makeSnap({mode: 'handsfree', ui: {phase: 'recording', source: 'auto', seconds: 1, heard: false}}),
    makeHost({turnRunning: true}),
    makeCaps(),
    makeHandles({hasRecorder: true}),
  );
  expect(discardPlan.effects).toEqual([{type: 'DISCARD_HANDS_FREE', resume: true}]);

  // Hidden tab cancels non-capturing wake and barge monitors.
  const hiddenPlan = planReconcile(
    createVoiceMachineState(),
    makeSnap({mode: 'off'}),
    makeHost(),
    makeCaps({hidden: true}),
    makeHandles({hasBarge: true, hasWake: true}),
  );
  expect(hiddenPlan.effects).toEqual([
    {type: 'CANCEL_BARGE', resume: true},
    {type: 'CANCEL_WAKE', terminate: true, resume: true},
  ]);

  // Barge suppression clears once neither speaking nor running.
  const unsuppress = planReconcile(
    {...createVoiceMachineState(), bargeSuppressed: true},
    makeSnap({mode: 'handsfree'}),
    makeHost({voiceSpeaking: false, turnRunning: false}),
    makeCaps(),
    makeHandles(),
  );
  expect(unsuppress.state.bargeSuppressed).toBe(false);
});
