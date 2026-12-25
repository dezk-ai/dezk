/* Pure voice-mode and dictation state machine (ADR 0305 / ADR 0312).
 * All capture, arming, and reconciliation rules live here as pure transitions returning
 * explicit VoiceEffect[] descriptors that controller.ts executes against browser handles. */
import type {WakeStripMode} from '../wake-match';
import type {VoiceHostContext, VoiceModeKind, VoiceSnapshot, VoiceUiPhase} from './types';
import {isAmbientNoiseTranscript, isVoiceBackchannel, matchVoiceCommand} from './voice-commands';

export type CapturePhase = 'idle' | 'opening' | 'recording' | 'sending' | 'pending-send';
export type HandsFreeArmState = 'disarmed' | 'armed' | 'skip-initial-arm';

export const VOICE_MODE_TRANSITIONS: Record<VoiceModeKind, readonly VoiceModeKind[]> = {
  off: ['standby', 'handsfree', 'enrolling'],
  standby: ['off', 'handsfree', 'enrolling'],
  handsfree: ['off', 'standby', 'enrolling'],
  enrolling: ['off', 'standby', 'handsfree'],
};

export type VoiceMachineState = {
  mode: VoiceModeKind;
  capture: CapturePhase;
  arm: HandsFreeArmState;
  held: boolean;
  drop: boolean;
  pressSeq: number;
  originDraft: number;
  shownDraft: number;
  ambientFloor: number;
  noiseGateThreshold: number;
  lastClipFloor: number;
  resumeWakeOnVisible: boolean;
  restoredWake: boolean;
  bargeSuppressed: boolean;
  cancelPending: boolean;
};

export type VoiceEffect =
  | {type: 'SET_UI'; updater: VoiceUiPhase | ((current: VoiceUiPhase) => VoiceUiPhase)}
  | {type: 'SET_MODE'; enabled: boolean; notice?: string}
  | {type: 'SET_WAKE_STANDBY'; enabled: boolean; notice?: string; explicit?: boolean}
  | {type: 'RETURN_TO_WAKE_STANDBY'}
  | {type: 'CLEAR_NOTICE'}
  | {type: 'HOLD_READING'; held: boolean; immediate?: boolean; resume?: boolean}
  | {type: 'STOP_READING'; explicit?: boolean; keepAuto?: boolean}
  | {type: 'SPEAK_WAKE_GREETING'}
  | {type: 'SET_AUTO_READ'; enabled: boolean}
  | {type: 'SET_MODE_READING'; enabled: boolean}
  | {type: 'REPLAY_LAST_REPLY'}
  | {type: 'INTERRUPT_TURN'}
  | {type: 'DELIVER_TEXT'; text: string; autoSend: boolean}
  | {type: 'SEND_NOW'}
  | {type: 'START_WAITING_TIMER'; words: string; delayMs: number}
  | {type: 'STOP_WAITING_TIMER'}
  | {type: 'CLEAR_RECORD_TIMER'}
  | {type: 'CLOSE_METER'}
  | {type: 'RESET_MIC_LEVEL'}
  | {type: 'PULSE_WAKE_HIT'}
  | {type: 'PLAY_WAKE_CUE'}
  | {type: 'RESET_WAKE_LOAD'}
  | {type: 'WARMUP'}
  | {type: 'CANCEL_BARGE'; resume: boolean}
  | {type: 'FINISH_BARGE'}
  | {type: 'CANCEL_WAKE'; terminate: boolean; resume: boolean}
  | {type: 'FINISH_WAKE'}
  | {type: 'DISCARD_HANDS_FREE'; resume: boolean}
  | {type: 'STOP_RECORDER'; discard: boolean; resume: boolean}
  | {type: 'START_RECORDING_SESSION'; auto: boolean; disabled: boolean; mine: number}
  | {type: 'START_WAKE_MONITOR'}
  | {type: 'START_BARGE_MONITOR'}
  | {type: 'TERMINATE_VAD'}
  | {type: 'TEARDOWN_AEC'}
  | {type: 'RECONCILE'};

export type VoiceReducerContext = {
  available?: boolean;
  hidden?: boolean;
};

export type ReconcileCapabilities = {
  available: boolean;
  hidden: boolean;
  wakeWordSupported: boolean;
  bargeInSupported: boolean;
};

export type ActiveHandles = {
  hasRecorder: boolean;
  hasBarge: boolean;
  bargeCapturing: boolean;
  hasWake: boolean;
  wakeCapturing: boolean;
};

export type VoiceTransitionResult = {
  state: VoiceMachineState;
  effects: VoiceEffect[];
};

export type VoiceEvent =
  | {type: 'HOST_ATTACH'; draft: number}
  | {type: 'HOST_DETACH'; hasRecorder?: boolean; ui?: VoiceUiPhase}
  | {
      type: 'HOST_SYNC';
      draft: number;
      draftChanged: boolean;
      text: string;
      attachedChanged: boolean;
      disabled: boolean;
      sends: boolean;
      available: boolean;
      hidden: boolean;
      turnRunning: boolean;
      prevTurnRunning: boolean;
      voiceSpeaking: boolean;
      prevVoiceSpeaking: boolean;
      snap: VoiceSnapshot;
      hasRecorder: boolean;
      bargeCapturing: boolean;
      wakeCapturing: boolean;
      hasReturnToWake: boolean;
    }
  | {
      type: 'MODE_TRANSITION';
      prev: VoiceModeKind;
      next: VoiceModeKind;
      ui: VoiceUiPhase;
      hasWake: boolean;
      wakeCapturing: boolean;
      hasRecorder: boolean;
      hasBarge: boolean;
    }
  | {type: 'REARM'; snap: VoiceSnapshot; available: boolean; hidden: boolean}
  | {type: 'REPLY_READ_FINISHED'; mode: VoiceModeKind}
  | {
      type: 'VISIBILITY_HIDDEN';
      snap: VoiceSnapshot;
      wakeEnabled: boolean;
      shouldReturnStandby: boolean;
      wakeCapturing: boolean;
      hasRecorder?: boolean;
    }
  | {type: 'VISIBILITY_VISIBLE'; mode: VoiceModeKind; wakeEnabled: boolean}
  | {
      type: 'START_REQUESTED';
      auto: boolean;
      disabled: boolean;
      uiPhase: VoiceUiPhase['phase'];
      hasActiveCapture: boolean;
      draft: number;
    }
  | {
      type: 'STOP_REQUESTED';
      discard: boolean;
      resume: boolean;
      ui: VoiceUiPhase;
      hasRecorder: boolean;
      recorderRecording: boolean;
      bargeCapturing: boolean;
      wakeCapturing: boolean;
    }
  | {type: 'SET_HELD'; held: boolean}
  | {type: 'CLEAR_DROP'}
  | {type: 'SET_NOISE_FLOORS'; ambientFloor?: number; noiseGateThreshold?: number; lastClipFloor?: number}
  | {type: 'UI_PHASE_SYNCED'; ui: VoiceUiPhase}
  | {type: 'CLIP_SUBMIT_START'}
  | {type: 'CLIP_SUBMIT_ERROR'; message: string}
  | {type: 'PENDING_EXPIRED'; words: string; currentText: string; canSend: boolean}
  | {type: 'PENDING_CANCELLED'}
  | {type: 'WAKE_DETECTED'}
  | {type: 'WAKE_ONLY_DETECTED'; canEnterVoiceMode: boolean}
  | {type: 'WAKE_COMMAND_TIMEOUT'}
  | {type: 'WAKE_ENDED'; reason?: string}
  | {type: 'WAKE_RESTORE_FIRED'; mode: VoiceModeKind; hidden: boolean; wakeEnabled: boolean}
  | {type: 'BARGE_INTERRUPTED'}
  | {type: 'BARGE_ENDED'}
  | {type: 'GREETING_NOT_SPOKEN'; mode: VoiceModeKind}
  | {
      type: 'TRANSCRIPT_DELIVERED';
      transcript: string;
      auto: boolean;
      stripWake: boolean | WakeStripMode;
      fromWake: boolean;
      fromBarge: boolean;
      snap: VoiceSnapshot;
      currentText: string;
      wakePhrase: string;
      sendsDictation: boolean;
      commandShaped: boolean;
      turnRunning: boolean;
      voiceSpeaking: boolean;
      canReturnStandby: boolean;
      canEnterVoiceMode: boolean;
      voiceModeSupported: boolean;
      maxNoiseFloor: number;
      sendDelayMs: number;
    }
  | {type: 'MIC_BUTTON_CLICK'; snap: VoiceSnapshot}
  | {type: 'WAKE_TOGGLE_CLICK'; snap: VoiceSnapshot; wakeEnabled: boolean}
  | {
      type: 'YIELD_LISTENING';
      includeCapturing: boolean;
      snap: VoiceSnapshot;
      bargeCapturing: boolean;
      wakeCapturing: boolean;
    };

export function createVoiceMachineState(): VoiceMachineState {
  return {
    mode: 'off',
    capture: 'idle',
    arm: 'disarmed',
    held: false,
    drop: false,
    pressSeq: 0,
    originDraft: 0,
    shownDraft: 0,
    ambientFloor: 0,
    noiseGateThreshold: 0,
    lastClipFloor: 0,
    resumeWakeOnVisible: false,
    restoredWake: false,
    bargeSuppressed: false,
    cancelPending: false,
  };
}

export function deriveCapturePhase(ui: VoiceUiPhase): CapturePhase {
  switch (ui.phase) {
    case 'opening': return 'opening';
    case 'recording': return 'recording';
    case 'sending': return 'sending';
    case 'pending': return 'pending-send';
    case 'idle':
    case 'notice': return 'idle';
  }
}

export function isModeTransitionAllowed(from: VoiceModeKind, to: VoiceModeKind): boolean {
  return from === to || VOICE_MODE_TRANSITIONS[from].includes(to);
}

function handleLocalCommand(
  state: VoiceMachineState,
  event: Extract<VoiceEvent, {type: 'TRANSCRIPT_DELIVERED'}>,
): VoiceTransitionResult | null {
  const mode = event.snap.mode;
  const command = matchVoiceCommand(event.transcript, {
    turnRunning: event.turnRunning,
    reading: event.fromBarge || event.voiceSpeaking,
    inVoiceMode: mode === 'handsfree',
    wakePhrase: event.wakePhrase,
    canReturnStandby: event.canReturnStandby,
  });
  if (!command) return null;

  const effects: VoiceEffect[] = [{type: 'STOP_WAITING_TIMER'}];
  let next: VoiceMachineState = {...state, capture: 'idle'};

  if (command === 'return-standby') {
    effects.push(
      {type: 'STOP_READING', explicit: false, keepAuto: true},
      {type: 'RETURN_TO_WAKE_STANDBY'},
      {type: 'SET_UI', updater: {phase: 'idle'}},
      {type: 'RECONCILE'},
    );
    return {state: next, effects};
  }
  if (command === 'voice-off') {
    effects.push({type: 'STOP_READING', explicit: false, keepAuto: true});
    if (mode === 'handsfree') {
      effects.push(
        {type: 'SET_MODE', enabled: false, notice: 'Voice mode is off. Type /voice to start it again.'},
        {type: 'SET_UI', updater: {phase: 'idle'}},
      );
    } else if (mode === 'standby') {
      effects.push(
        {type: 'SET_WAKE_STANDBY', enabled: false, notice: 'Wake-word standby is off. Type /voice wake on to start it again.', explicit: true},
        {type: 'SET_UI', updater: {phase: 'idle'}},
      );
    } else {
      effects.push({type: 'SET_UI', updater: {phase: 'notice', error: false, text: 'Voice mode is already off.'}});
    }
    effects.push({type: 'RECONCILE'});
    return {state: next, effects};
  }
  if (command === 'wake-off') {
    const hadMode = mode === 'handsfree';
    const hadWake = mode === 'standby' || event.snap.returnToWake;
    const msg = hadMode && hadWake
      ? 'Voice mode and wake-word standby are off.'
      : hadWake
        ? 'Wake-word standby is off. Type /voice wake on to start it again.'
        : hadMode
          ? 'Voice mode is off. Type /voice to start it again.'
          : 'Voice mode and wake-word standby are already off.';
    effects.push(
      {type: 'STOP_READING', explicit: false, keepAuto: true},
      {type: 'SET_MODE', enabled: false},
      {type: 'SET_WAKE_STANDBY', enabled: false, notice: msg, explicit: true},
      {type: 'SET_UI', updater: {phase: 'idle'}},
      {type: 'RECONCILE'},
    );
    return {state: next, effects};
  }
  if (command === 'cancel-turn') {
    effects.push({type: 'STOP_READING', explicit: false, keepAuto: true});
    if (event.turnRunning) {
      next = {...next, cancelPending: true};
      effects.push(
        {type: 'INTERRUPT_TURN'},
        {type: 'SET_UI', updater: {phase: 'notice', error: false, text: 'Stopped the running turn.'}},
      );
    } else {
      effects.push(
        {type: 'STOP_READING', explicit: true},
        {type: 'SET_UI', updater: {phase: 'notice', error: false, text: 'Stopped reading.'}},
      );
    }
    effects.push({type: 'RECONCILE'});
    return {state: next, effects};
  }
  if (command === 'stop-reading') {
    effects.push(
      {type: 'STOP_READING', explicit: true},
      {type: 'SET_UI', updater: {phase: 'notice', error: false, text: 'Stopped reading.'}},
      {type: 'RECONCILE'},
    );
    return {state: next, effects};
  }
  if (command === 'read-back-off') {
    effects.push(
      {type: 'SET_AUTO_READ', enabled: false},
      {type: 'STOP_READING', explicit: true},
      {type: 'SET_UI', updater: {phase: 'notice', error: false, text: 'Read-back is off.'}},
      {type: 'RECONCILE'},
    );
    return {state: next, effects};
  }
  if (command === 'read-back-on') {
    if (mode === 'handsfree') next = {...next, arm: 'armed'};
    effects.push(
      {type: 'SET_AUTO_READ', enabled: true},
      {type: 'SET_MODE_READING', enabled: true},
      {type: 'SET_UI', updater: {phase: 'notice', error: false, text: 'Read-back is on.'}},
      {type: 'RECONCILE'},
    );
    return {state: next, effects};
  }

  // 'replay' — only arm hands-free when replayLastReply() returns false (handled by executor).
  effects.push({type: 'REPLAY_LAST_REPLY'}, {type: 'RECONCILE'});
  return {state: next, effects};
}

export function voiceReducer(
  state: VoiceMachineState,
  event: VoiceEvent,
  _ctx: VoiceReducerContext = {},
): VoiceTransitionResult {
  switch (event.type) {
    case 'HOST_ATTACH':
      return {
        state: {
          ...state,
          originDraft: event.draft,
          shownDraft: event.draft,
        },
        effects: [],
      };

    case 'HOST_DETACH': {
      const openingWithoutRecorder = !event.hasRecorder && event.ui?.phase === 'opening';
      const effects: VoiceEffect[] = [
        {type: 'STOP_WAITING_TIMER'},
        {type: 'CLEAR_RECORD_TIMER'},
        {type: 'CLOSE_METER'},
        {type: 'STOP_RECORDER', discard: true, resume: true},
        {type: 'CANCEL_BARGE', resume: true},
        {type: 'CANCEL_WAKE', terminate: true, resume: true},
      ];
      if (openingWithoutRecorder) {
        effects.push({type: 'SET_UI', updater: {phase: 'idle'}});
      }
      effects.push(
        {type: 'SET_MODE', enabled: false},
        {type: 'SET_WAKE_STANDBY', enabled: false},
        {type: 'HOLD_READING', held: false},
        {type: 'TERMINATE_VAD'},
        {type: 'TEARDOWN_AEC'},
      );
      return {
        state: {
          ...state,
          mode: 'off',
          capture: 'idle',
          arm: 'disarmed',
          held: false,
          drop: false,
          pressSeq: openingWithoutRecorder ? state.pressSeq + 1 : state.pressSeq,
          restoredWake: false,
          resumeWakeOnVisible: false,
          cancelPending: false,
        },
        effects,
      };
    }

    case 'HOST_SYNC': {
      const effects: VoiceEffect[] = [];
      let next: VoiceMachineState = {...state, shownDraft: event.draft};
      if (event.draftChanged) {
        const nonPttActive = (event.snap.ui.phase === 'recording' && event.snap.ui.source !== 'ptt')
          || (event.snap.ui.phase === 'opening' && event.snap.ui.source !== 'ptt');
        const openingWithoutRecorder = !event.hasRecorder && event.snap.ui.phase === 'opening';
        const shouldDrop = state.drop || nonPttActive || event.bargeCapturing || event.wakeCapturing;
        next = {
          ...next,
          bargeSuppressed: false,
          cancelPending: false,
          held: false,
          drop: false,
          capture: 'idle',
          ...(openingWithoutRecorder ? {pressSeq: state.pressSeq + 1} : {}),
        };
        effects.push(
          {type: 'CLOSE_METER'},
          {type: 'CLEAR_RECORD_TIMER'},
          {type: 'STOP_RECORDER', discard: shouldDrop, resume: true},
          event.bargeCapturing && !shouldDrop ? {type: 'FINISH_BARGE'} : {type: 'CANCEL_BARGE', resume: true},
          event.wakeCapturing && !shouldDrop ? {type: 'FINISH_WAKE'} : {type: 'CANCEL_WAKE', terminate: false, resume: true},
          {type: 'STOP_WAITING_TIMER'},
          {type: 'STOP_READING'},
        );
        if (openingWithoutRecorder) {
          effects.push({type: 'SET_UI', updater: {phase: 'idle'}});
          if (event.snap.ui.phase === 'opening' && event.snap.ui.source === 'ptt') {
            effects.push({type: 'HOLD_READING', held: false, resume: true});
          }
        }
        if (!(event.snap.mode === 'handsfree' && event.hasReturnToWake)) {
          effects.push({type: 'SET_MODE', enabled: false});
        } else {
          effects.push({type: 'RETURN_TO_WAKE_STANDBY'});
        }
        effects.push(
          {type: 'SET_UI', updater: current => current.phase === 'notice' || current.phase === 'pending' ? {phase: 'idle'} : current},
          {type: 'RECONCILE'},
        );
        return {state: next, effects};
      }

      if (event.snap.ui.phase === 'pending' && event.text !== event.snap.ui.text) {
        next = {...next, capture: 'idle'};
        effects.push(
          {type: 'STOP_WAITING_TIMER'},
          {type: 'SET_UI', updater: current => current.phase === 'pending' ? {phase: 'idle'} : current},
        );
      }
      if (event.attachedChanged || event.disabled || !event.sends || !event.available) {
        if (next.capture === 'pending-send') next = {...next, capture: 'idle'};
        effects.push(
          {type: 'STOP_WAITING_TIMER'},
          {type: 'SET_UI', updater: current => current.phase === 'pending' ? {phase: 'idle'} : current},
        );
      }
      const wasActive = event.prevTurnRunning || event.prevVoiceSpeaking;
      const isActive = event.turnRunning || event.voiceSpeaking;
      if (isActive && !wasActive) {
        effects.push({type: 'SET_UI', updater: current => current.phase === 'notice' && !current.error ? {phase: 'idle'} : current});
      } else if (wasActive && !isActive) {
        if (next.cancelPending) {
          next = {...next, cancelPending: false};
        } else if (event.snap.mode === 'handsfree' && !event.disabled && !event.hidden && !event.text.trim()
          && (event.snap.ui.phase === 'idle' || (event.snap.ui.phase === 'notice' && !event.snap.ui.error))
          && !event.hasRecorder && !event.bargeCapturing && !event.wakeCapturing) {
          next = {...next, arm: 'armed'};
        }
      }
      effects.push({type: 'RECONCILE'});
      return {state: next, effects};
    }

    case 'MODE_TRANSITION': {
      const effects: VoiceEffect[] = [];
      if (event.prev === event.next) return {state, effects: [{type: 'RECONCILE'}]};
      let next: VoiceMachineState = {
        ...state,
        mode: event.next,
        bargeSuppressed: false,
        cancelPending: false,
      };
      let wakeCleared = false;
      let bargeCleared = false;
      let recorderCleared = false;
      if (event.next === 'handsfree') {
        if (next.arm === 'skip-initial-arm') next = {...next, arm: 'disarmed'};
        else next = {...next, arm: 'armed'};
        if (event.hasWake) {
          if (event.wakeCapturing) next = {...next, drop: true};
          effects.push({type: 'CANCEL_WAKE', terminate: false, resume: true});
          wakeCleared = true;
        }
      } else if (event.prev === 'handsfree') {
        next = {...next, arm: 'disarmed'};
        const nonPttActive = (event.ui.phase === 'recording' && event.ui.source === 'auto')
          || (event.ui.phase === 'opening' && event.ui.source === 'auto');
        if ((nonPttActive && event.hasRecorder) || (event.ui.phase === 'opening' && event.ui.source === 'auto')) {
          effects.push({type: 'DISCARD_HANDS_FREE', resume: true});
          recorderCleared = true;
        } else {
          effects.push({type: 'CANCEL_BARGE', resume: true});
          bargeCleared = true;
        }
      }
      if (event.prev === 'standby' && event.next !== 'standby' && event.next !== 'enrolling') {
        if (event.wakeCapturing) next = {...next, drop: true};
        effects.push({type: 'CANCEL_WAKE', terminate: event.next === 'off', resume: true});
        wakeCleared = true;
      }
      if (event.next === 'enrolling') {
        next = {...next, arm: 'disarmed'};
        if (event.hasWake) {
          if (event.wakeCapturing) next = {...next, drop: true};
          effects.push({type: 'CANCEL_WAKE', terminate: false, resume: true});
          wakeCleared = true;
        }
        effects.push(
          {type: 'CANCEL_BARGE', resume: false},
          {type: 'DISCARD_HANDS_FREE', resume: false},
        );
        bargeCleared = true;
        recorderCleared = true;
      }
      if (event.next === 'standby') {
        next = {...next, ambientFloor: 0, noiseGateThreshold: 0, lastClipFloor: 0};
      }
      if (event.next === 'off') {
        next = {...next, ambientFloor: 0, noiseGateThreshold: 0, lastClipFloor: 0};
        const hasWakeAfter = event.hasWake && !wakeCleared;
        const hasRecorderAfter = event.hasRecorder && !recorderCleared;
        const hasBargeAfter = event.hasBarge && !bargeCleared;
        if (!hasWakeAfter && !hasRecorderAfter && !hasBargeAfter && event.ui.phase !== 'opening') {
          effects.push({type: 'TERMINATE_VAD'});
        }
      }
      effects.push({type: 'RECONCILE'});
      return {state: next, effects};
    }

    case 'REARM': {
      if (!event.available || event.hidden) return {state, effects: []};
      if (event.snap.mode === 'standby') {
        const effects: VoiceEffect[] = [];
        if (event.snap.ui.phase === 'notice' && event.snap.ui.error) {
          effects.push({type: 'SET_UI', updater: {phase: 'idle'}});
        }
        effects.push({type: 'RECONCILE'});
        return {state, effects};
      }
      if (event.snap.mode !== 'handsfree') return {state, effects: []};
      const effects: VoiceEffect[] = [];
      if (event.snap.ui.phase === 'notice' && event.snap.ui.error) {
        effects.push({type: 'SET_UI', updater: {phase: 'idle'}});
      }
      effects.push({type: 'RECONCILE'});
      return {state: {...state, arm: 'armed'}, effects};
    }

    case 'REPLY_READ_FINISHED':
      if (event.mode !== 'handsfree') return {state, effects: []};
      return {state: {...state, arm: 'armed'}, effects: [{type: 'RECONCILE'}]};

    case 'VISIBILITY_HIDDEN': {
      const shouldResumeWake = (event.snap.mode === 'standby' || event.shouldReturnStandby) && event.wakeEnabled;
      const nonPttRecording = event.snap.ui.phase === 'recording' && event.snap.ui.source !== 'ptt';
      const openingWithoutRecorder = !event.hasRecorder && event.snap.ui.phase === 'opening';
      const shouldDrop = state.drop || nonPttRecording || event.wakeCapturing;
      const effects: VoiceEffect[] = [
        {type: 'CLOSE_METER'},
        {type: 'CLEAR_RECORD_TIMER'},
        {type: 'STOP_RECORDER', discard: shouldDrop, resume: true},
        {type: 'CANCEL_BARGE', resume: true},
        {type: 'CANCEL_WAKE', terminate: true, resume: true},
        {type: 'TERMINATE_VAD'},
      ];
      if (openingWithoutRecorder) {
        effects.push({type: 'SET_UI', updater: {phase: 'idle'}});
        if (event.snap.ui.phase === 'opening' && event.snap.ui.source === 'ptt') {
          effects.push({type: 'HOLD_READING', held: false, resume: true});
        }
      }
      if (event.snap.mode === 'handsfree') effects.push({type: 'SET_MODE', enabled: false});
      if (event.snap.mode === 'standby' || event.shouldReturnStandby) {
        effects.push({type: 'SET_WAKE_STANDBY', enabled: false});
      }
      effects.push({type: 'RECONCILE'});
      return {
        state: {
          ...state,
          held: false,
          drop: false,
          pressSeq: openingWithoutRecorder ? state.pressSeq + 1 : state.pressSeq,
          resumeWakeOnVisible: shouldResumeWake ? true : state.resumeWakeOnVisible,
          capture: 'idle',
        },
        effects,
      };
    }

    case 'VISIBILITY_VISIBLE': {
      if (!state.resumeWakeOnVisible) return {state, effects: []};
      const effects: VoiceEffect[] = [];
      if (event.mode === 'off' && event.wakeEnabled) {
        effects.push({type: 'SET_WAKE_STANDBY', enabled: true, notice: '', explicit: false});
      }
      return {state: {...state, resumeWakeOnVisible: false}, effects};
    }

    case 'START_REQUESTED': {
      if (event.hasActiveCapture || event.disabled || event.uiPhase === 'sending' || event.uiPhase === 'opening') {
        return {state, effects: []};
      }
      const mine = state.pressSeq + 1;
      return {
        state: {
          ...state,
          pressSeq: mine,
          held: true,
          drop: false,
          originDraft: event.draft,
          capture: 'opening',
        },
        effects: [
          {type: 'CANCEL_BARGE', resume: true},
          {type: 'CANCEL_WAKE', terminate: false, resume: true},
          {type: 'STOP_WAITING_TIMER'},
          {type: 'CLEAR_NOTICE'},
          {type: 'START_RECORDING_SESSION', auto: event.auto, disabled: event.disabled, mine},
        ],
      };
    }

    case 'STOP_REQUESTED': {
      const shouldDrop = event.discard || state.drop;
      const effects: VoiceEffect[] = [
        {type: 'CLOSE_METER'},
        {type: 'CLEAR_RECORD_TIMER'},
      ];
      let next: VoiceMachineState = {
        ...state,
        drop: false,
        held: false,
        capture: 'idle',
      };
      if (event.hasRecorder) {
        effects.push({type: 'STOP_RECORDER', discard: shouldDrop, resume: event.resume});
      } else if (event.ui.phase === 'opening') {
        next = {...next, pressSeq: next.pressSeq + 1};
        effects.push({type: 'SET_UI', updater: {phase: 'idle'}});
        if (event.ui.source === 'ptt') {
          effects.push({type: 'HOLD_READING', held: false, immediate: false, resume: event.resume});
        }
      }
      if (event.bargeCapturing && !shouldDrop) effects.push({type: 'FINISH_BARGE'});
      else effects.push({type: 'CANCEL_BARGE', resume: event.resume});
      if (event.wakeCapturing && !shouldDrop) effects.push({type: 'FINISH_WAKE'});
      else effects.push({type: 'CANCEL_WAKE', terminate: false, resume: event.resume});
      return {state: next, effects};
    }

    case 'SET_HELD':
      return state.held === event.held ? {state, effects: []} : {state: {...state, held: event.held}, effects: []};

    case 'CLEAR_DROP':
      return !state.drop ? {state, effects: []} : {state: {...state, drop: false}, effects: []};

    case 'SET_NOISE_FLOORS':
      return {
        state: {
          ...state,
          ...(event.ambientFloor !== undefined ? {ambientFloor: event.ambientFloor} : {}),
          ...(event.noiseGateThreshold !== undefined ? {noiseGateThreshold: event.noiseGateThreshold} : {}),
          ...(event.lastClipFloor !== undefined ? {lastClipFloor: event.lastClipFloor} : {}),
        },
        effects: [],
      };

    case 'UI_PHASE_SYNCED': {
      const capture = deriveCapturePhase(event.ui);
      return state.capture === capture ? {state, effects: []} : {state: {...state, capture}, effects: []};
    }

    case 'CLIP_SUBMIT_START':
      return {
        state: {...state, capture: 'sending'},
        effects: [{type: 'SET_UI', updater: {phase: 'sending'}}],
      };

    case 'CLIP_SUBMIT_ERROR':
      return {
        state: {...state, capture: 'idle'},
        effects: [
          {
            type: 'SET_UI',
            updater: state.originDraft !== state.shownDraft
              ? {phase: 'idle'}
              : {phase: 'notice', error: true, text: event.message},
          },
          {type: 'RECONCILE'},
        ],
      };

    case 'PENDING_EXPIRED':
      return {
        state: {...state, capture: 'idle'},
        effects: [
          {type: 'STOP_WAITING_TIMER'},
          {type: 'SET_UI', updater: {phase: 'idle'}},
          ...(event.canSend && event.currentText === event.words ? [{type: 'SEND_NOW' as const}] : []),
        ],
      };

    case 'PENDING_CANCELLED':
      return {
        state: state.capture === 'pending-send' ? {...state, capture: 'idle'} : state,
        effects: [
          {type: 'STOP_WAITING_TIMER'},
          {type: 'SET_UI', updater: current => current.phase === 'pending' ? {phase: 'idle'} : current},
        ],
      };

    case 'WAKE_DETECTED':
      return {
        state: {
          ...state,
          arm: 'disarmed',
          originDraft: state.shownDraft,
          drop: false,
          capture: 'recording',
        },
        effects: [
          {type: 'PULSE_WAKE_HIT'},
          {type: 'STOP_WAITING_TIMER'},
          {type: 'CLEAR_NOTICE'},
          {type: 'PLAY_WAKE_CUE'},
          {type: 'STOP_READING', explicit: false, keepAuto: true},
          {type: 'HOLD_READING', held: true, immediate: false},
          {type: 'WARMUP'},
          {type: 'SET_UI', updater: {phase: 'recording', source: 'wake', seconds: 0, heard: true}},
        ],
      };

    case 'WAKE_ONLY_DETECTED':
      if (!event.canEnterVoiceMode) return {state, effects: []};
      return {
        state: {
          ...state,
          arm: 'skip-initial-arm',
          capture: 'idle',
        },
        effects: [
          {type: 'RESET_WAKE_LOAD'},
          {type: 'STOP_READING', explicit: false},
          {type: 'HOLD_READING', held: false},
          {type: 'SET_UI', updater: {phase: 'idle'}},
          {type: 'SET_MODE', enabled: true},
          {type: 'SPEAK_WAKE_GREETING'},
        ],
      };

    case 'WAKE_COMMAND_TIMEOUT':
      return {
        state: {...state, capture: 'idle'},
        effects: [
          {type: 'HOLD_READING', held: false},
          {type: 'SET_UI', updater: current => current.phase === 'recording' ? {phase: 'idle'} : current},
          {type: 'RECONCILE'},
        ],
      };

    case 'WAKE_ENDED':
      return {
        state: {...state, capture: 'idle'},
        effects: [
          {type: 'RESET_MIC_LEVEL'},
          {type: 'RESET_WAKE_LOAD'},
          {type: 'HOLD_READING', held: false},
          {type: 'SET_UI', updater: current => current.phase === 'recording' ? {phase: 'idle'} : current},
          ...(event.reason ? [{type: 'SET_WAKE_STANDBY' as const, enabled: false, notice: event.reason}] : []),
          {type: 'RECONCILE'},
        ],
      };

    case 'WAKE_RESTORE_FIRED': {
      const effects: VoiceEffect[] = [];
      if (event.mode === 'off' && !event.hidden && event.wakeEnabled) {
        effects.push({type: 'SET_WAKE_STANDBY', enabled: true, notice: '', explicit: false});
      }
      return {state: {...state, restoredWake: true}, effects};
    }

    case 'BARGE_INTERRUPTED':
      return {
        state: {
          ...state,
          arm: 'disarmed',
          originDraft: state.shownDraft,
          drop: false,
          capture: 'recording',
        },
        effects: [
          {type: 'STOP_WAITING_TIMER'},
          {type: 'CLEAR_NOTICE'},
          {type: 'STOP_READING', explicit: false, keepAuto: true},
          {type: 'HOLD_READING', held: true, immediate: false},
          {type: 'WARMUP'},
          {type: 'SET_UI', updater: {phase: 'recording', source: 'barge', seconds: 0, heard: true}},
        ],
      };

    case 'BARGE_ENDED':
      return {
        state: {...state, bargeSuppressed: true, capture: 'idle'},
        effects: [
          {type: 'RESET_MIC_LEVEL'},
          {type: 'HOLD_READING', held: false},
          {type: 'SET_UI', updater: current => current.phase === 'recording' ? {phase: 'idle'} : current},
          {type: 'RECONCILE'},
        ],
      };

    case 'GREETING_NOT_SPOKEN':
      return {
        state: {
          ...state,
          arm: event.mode === 'handsfree' ? 'armed' : 'disarmed',
        },
        effects: event.mode === 'handsfree' ? [{type: 'RECONCILE'}] : [],
      };

    case 'TRANSCRIPT_DELIVERED': {
      if (state.originDraft !== state.shownDraft) {
        return {
          state: {...state, capture: 'idle'},
          effects: [{type: 'SET_UI', updater: {phase: 'idle'}}, {type: 'RECONCILE'}],
        };
      }
      const mode = event.snap.mode;
      const learnFloor = (cur: VoiceMachineState): VoiceMachineState => {
        const ambientFloor = event.auto && mode === 'handsfree' && cur.lastClipFloor > cur.ambientFloor
          ? Math.min(cur.lastClipFloor, event.maxNoiseFloor)
          : cur.ambientFloor;
        return {...cur, ambientFloor, lastClipFloor: 0};
      };
      const stripRequested = Boolean(event.stripWake && event.stripWake !== 'none');
      const handsFreeCapture = event.auto || event.fromBarge || event.fromWake || stripRequested
        || mode === 'handsfree' || mode === 'standby';
      const transcript = event.transcript;

      if (transcript) {
        if ((event.auto || event.fromBarge || event.fromWake) && isAmbientNoiseTranscript(transcript)) {
          const effects: VoiceEffect[] = [];
          if (event.fromBarge) effects.push({type: 'HOLD_READING', held: false});
          if (event.fromWake && event.canEnterVoiceMode) {
            return {
              state: {...state, lastClipFloor: 0, arm: 'skip-initial-arm', capture: 'idle'},
              effects: [
                ...effects,
                {type: 'SET_UI', updater: {phase: 'idle'}},
                {type: 'SET_MODE', enabled: true},
                {type: 'SPEAK_WAKE_GREETING'},
              ],
            };
          }
          let next = learnFloor(state);
          if (event.auto && mode === 'handsfree' && !event.turnRunning) next = {...next, arm: 'armed'};
          return {
            state: {...next, capture: 'idle'},
            effects: [...effects, {type: 'SET_UI', updater: {phase: 'idle'}}, {type: 'RECONCILE'}],
          };
        }

        const cleared: VoiceMachineState = {...state, lastClipFloor: 0};
        if (handsFreeCapture) {
          const commandOutcome = handleLocalCommand(cleared, event);
          if (commandOutcome) return commandOutcome;
        }
        if (event.fromBarge && isVoiceBackchannel(transcript)) {
          const next: VoiceMachineState = event.auto && mode === 'handsfree' && !event.turnRunning
            ? {...cleared, arm: 'armed', capture: 'idle'}
            : {...cleared, capture: 'idle'};
          return {state: next, effects: [{type: 'SET_UI', updater: {phase: 'idle'}}, {type: 'RECONCILE'}]};
        }

        const empty = !event.currentText.trim();
        const autoSend = empty && event.sendsDictation && !event.commandShaped;
        const effects: VoiceEffect[] = [{type: 'DELIVER_TEXT', text: transcript, autoSend}];
        let next: VoiceMachineState = cleared;
        if (event.fromWake && autoSend && mode === 'standby' && event.voiceModeSupported) {
          next = {...next, arm: 'skip-initial-arm'};
          effects.push({type: 'SET_MODE', enabled: true});
        }
        if (autoSend) {
          if (event.sendDelayMs <= 0) {
            next = {...next, capture: 'idle'};
            effects.push(
              {type: 'STOP_WAITING_TIMER'},
              {type: 'SET_UI', updater: {phase: 'idle'}},
              {type: 'SEND_NOW'},
            );
          } else {
            next = {...next, capture: 'pending-send'};
            effects.push({type: 'START_WAITING_TIMER', words: transcript, delayMs: event.sendDelayMs});
          }
        } else {
          next = {...next, capture: 'idle'};
          effects.push({type: 'SET_UI', updater: {phase: 'idle'}});
        }
        effects.push({type: 'RECONCILE'});
        return {state: next, effects};
      }

      if (event.fromWake) {
        const cleared: VoiceMachineState = {...state, lastClipFloor: 0, capture: 'idle'};
        if (event.canEnterVoiceMode) {
          return {
            state: {...cleared, arm: 'skip-initial-arm'},
            effects: [
              {type: 'SET_UI', updater: {phase: 'idle'}},
              {type: 'SET_MODE', enabled: true},
              {type: 'SPEAK_WAKE_GREETING'},
              {type: 'RECONCILE'},
            ],
          };
        }
        return {state: cleared, effects: [{type: 'SET_UI', updater: {phase: 'idle'}}, {type: 'RECONCILE'}]};
      }

      if (stripRequested || event.fromBarge) {
        let next: VoiceMachineState = {...state, lastClipFloor: 0, capture: 'idle'};
        if (mode === 'handsfree' && !event.turnRunning && !event.voiceSpeaking) next = {...next, arm: 'armed'};
        return {state: next, effects: [{type: 'SET_UI', updater: {phase: 'idle'}}, {type: 'RECONCILE'}]};
      }

      let next = learnFloor(state);
      if (event.auto) next = {...next, arm: 'armed'};
      return {
        state: {...next, capture: 'idle'},
        effects: [
          {type: 'SET_UI', updater: {phase: 'notice', error: false, text: 'No speech was heard. Try again closer to the microphone.'}},
          {type: 'RECONCILE'},
        ],
      };
    }

    case 'MIC_BUTTON_CLICK': {
      if (event.snap.mode === 'handsfree') {
        return {state, effects: [{type: 'SET_MODE', enabled: false}]};
      }
      if (event.snap.ui.phase === 'recording' || event.snap.ui.phase === 'opening' || state.held) {
        return {state, effects: [{type: 'STOP_RECORDER', discard: false, resume: true}]};
      }
      return {state, effects: [{type: 'START_RECORDING_SESSION', auto: false, disabled: false, mine: -1}]};
    }

    case 'WAKE_TOGGLE_CLICK': {
      const wakeOn = event.snap.mode === 'standby'
        || (event.snap.mode === 'handsfree' && (event.snap.returnToWake || event.wakeEnabled));
      if (wakeOn) {
        const effects: VoiceEffect[] = [];
        if (event.snap.mode === 'handsfree') effects.push({type: 'SET_MODE', enabled: false});
        effects.push({type: 'SET_WAKE_STANDBY', enabled: false, notice: '', explicit: true});
        return {state, effects};
      }
      return {state, effects: [{type: 'SET_WAKE_STANDBY', enabled: true, notice: '', explicit: true}]};
    }

    case 'YIELD_LISTENING': {
      const cur = event.snap.ui;
      const idleListening = cur.phase === 'recording' && cur.source === 'auto' && !cur.heard;
      const openingAuto = cur.phase === 'opening' && cur.source === 'auto';
      const activeHandsFree = event.includeCapturing && (
        (cur.phase === 'recording' && cur.source !== 'ptt')
        || event.bargeCapturing
        || event.wakeCapturing
      );
      if (!idleListening && !openingAuto && !activeHandsFree) return {state, effects: []};
      return {
        state: {...state, capture: 'idle'},
        effects: [{type: 'DISCARD_HANDS_FREE', resume: false}],
      };
    }
  }
}

/* Pure reconciliation planner: decides monitor/capture start/stop actions for one deterministic step. */
export function planReconcile(
  state: VoiceMachineState,
  snap: VoiceSnapshot,
  host: VoiceHostContext | null,
  caps: ReconcileCapabilities,
  handles: ActiveHandles,
): VoiceTransitionResult {
  const effects: VoiceEffect[] = [];

  if (!host || !caps.available || caps.hidden) {
    if (handles.hasBarge && !handles.bargeCapturing) effects.push({type: 'CANCEL_BARGE', resume: true});
    if (handles.hasWake && !handles.wakeCapturing) {
      effects.push({
        type: 'CANCEL_WAKE',
        terminate: snap.mode === 'off' || !snap.wakeAllowed || !caps.available,
        resume: true,
      });
    }
    return {state, effects};
  }

  if (snap.mode === 'enrolling') return {state, effects};

  if (host.turnRunning && snap.mode === 'handsfree'
    && ((handles.hasRecorder && snap.ui.phase === 'recording' && snap.ui.source === 'auto' && !snap.ui.heard)
      || (snap.ui.phase === 'opening' && snap.ui.source === 'auto'))) {
    return {
      state: {...state, capture: 'idle'},
      effects: [{type: 'DISCARD_HANDS_FREE', resume: true}],
    };
  }

  const next: VoiceMachineState = (!host.voiceSpeaking && !host.turnRunning && state.bargeSuppressed)
    ? {...state, bargeSuppressed: false}
    : state;

  const idleOrSoftNotice = snap.ui.phase === 'idle' || (snap.ui.phase === 'notice' && !snap.ui.error);
  const handsFree = snap.mode === 'handsfree' || snap.mode === 'standby';

  const wantWake = snap.mode === 'standby' && snap.wakeAllowed && !host.voiceSpeaking && !host.turnRunning
    && !host.disabled && idleOrSoftNotice && !handles.hasRecorder && !handles.bargeCapturing && caps.wakeWordSupported;
  const wantBarge = !next.bargeSuppressed && handsFree && host.interrupt && (host.voiceSpeaking || host.turnRunning)
    && !host.disabled && idleOrSoftNotice && !handles.hasRecorder && !handles.hasWake && caps.bargeInSupported;

  if (!wantBarge && handles.hasBarge && !handles.bargeCapturing) {
    effects.push({type: 'CANCEL_BARGE', resume: true});
  }
  if (!wantWake && handles.hasWake && !handles.wakeCapturing) {
    effects.push({
      type: 'CANCEL_WAKE',
      terminate: (snap.mode !== 'standby' && snap.mode !== 'handsfree') || !snap.wakeAllowed || !caps.available,
      resume: true,
    });
  }

  if (wantWake) {
    if (handles.hasBarge) effects.push({type: 'CANCEL_BARGE', resume: true});
    if (!handles.hasWake) effects.push({type: 'START_WAKE_MONITOR'});
    return {state: next, effects};
  }
  if (wantBarge) {
    if (!handles.hasBarge) effects.push({type: 'START_BARGE_MONITOR'});
    return {state: next, effects};
  }
  if (snap.mode === 'handsfree' && next.arm === 'armed' && !host.disabled && idleOrSoftNotice
    && !host.voiceSpeaking && !host.turnRunning && !handles.hasRecorder
    && !handles.bargeCapturing && !handles.wakeCapturing) {
    return {
      state: {...next, arm: 'disarmed'},
      effects: [...effects, {type: 'START_RECORDING_SESSION', auto: true, disabled: false, mine: -1}],
    };
  }

  return {state: next, effects};
}
