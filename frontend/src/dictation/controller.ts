/* Centralized voice-mode controller (ADR 0305 / ADR 0312).
 * Thin effect executor over the pure state machine in ./machine: dispatches VoiceEvents
 * to voiceReducer / planReconcile and executes returned VoiceEffect[] against browser handles. */
import {teardownAecOutput} from '../voice-aec';
import {type BargeSession, startBargeMonitor} from '../voice-barge';
import {type WakeDiagnostics, type WakeSession, startWakeMonitor, wakeWordSupported} from '../voice-wake';
import {stripWakeByMode, type WakeStripMode} from '../wake-match';
import {
  autoRead, holdReading, onReplyRead, readAloudOffered, registerYieldListening, replayLastReply, sendDelaySeconds,
  sendsDictation, setAutoRead, setModeReading, speakWakeGreeting, stopReading, wakePhrase, wakeWordEnabled,
} from '../read-aloud';
import {bargeInSupported, terminateVadWorker} from '../vad-worker-client';
import {showToast} from '../toast';
import {playVoiceWakeCue} from './cues';
import {
  createVoiceMachineState,
  deriveCapturePhase,
  planReconcile,
  voiceReducer,
  type VoiceEffect,
  type VoiceEvent,
  type VoiceMachineState,
} from './machine';
import {type MicProcessingSettings, pulseWakeHit, reportMicLevel, resetMicLevel} from './mic-level';
import {startRecordingSession} from './recording';
import {
  MAX_NOISE_FLOOR, MAX_SECONDS, clearDictationNotice, commandShaped, dictationSupported,
  getVoiceSnapshot, registerTransitionHook, resetWakeLoadState, returnToWakeStandby,
  setLastVoiceError, setUiPhase, setVoiceMode, setWakeLoadState, setWakeStandby, shouldReturnToWakeStandby,
  transcribe, voiceModeSupported,
} from './store';
import type {MeterHandle, RecorderHandle, RecordingRuntime, VoiceHostContext, VoiceSnapshot} from './types';

class VoiceController {
  private machine: VoiceMachineState = createVoiceMachineState();
  private host: VoiceHostContext | null = null;
  private attachCount = 0;

  private recorder: RecorderHandle | null = null;
  private meter: MeterHandle | null = null;
  private barge: BargeSession | null = null;
  private wake: WakeSession | null = null;

  private recordTimer = 0;
  private waitingTimer = 0;
  private restoreWakeTimer = 0;
  private startedAt = 0;
  private micProcessing: MicProcessingSettings | null = null;
  private reconciling = false;
  private needsReconcile = false;

  private unsubDraft: (() => void) | null = null;
  private subscribedDraftFn: ((listener: () => void) => () => void) | null = null;
  private unsubReplyRead: (() => void) | null = null;
  private onKeyDown: ((event: KeyboardEvent) => void) | null = null;
  private onKeyUp: ((event: KeyboardEvent) => void) | null = null;
  private onVisibility: (() => void) | null = null;

  private readonly runtime: RecordingRuntime = {
    isCurrentPress: mine => this.machine.pressSeq === mine,
    currentMedia: () => this.recorder?.media ?? null,
    setRecorder: next => {
      this.recorder = next;
      clearInterval(this.recordTimer);
      this.recordTimer = 0;
      if (next) {
        this.recordTimer = window.setInterval(() => {
          const seconds = (Date.now() - this.startedAt) / 1000;
          if (seconds >= MAX_SECONDS) this.stop();
          else setUiPhase(current => current.phase === 'recording' ? {...current, seconds: Math.floor(seconds)} : current);
        }, 250);
      } else {
        this.reconcile();
      }
    },
    hasActiveMonitor: () => Boolean(this.barge?.isCapturing() || this.wake?.isCapturing()),
    setMeter: next => { this.meter = next; },
    closeMeter: () => this.closeMeter(),
    startedAt: () => this.startedAt,
    setStartedAt: ts => { this.startedAt = ts; },
    setHeld: held => { this.dispatch({type: 'SET_HELD', held}); },
    draftMatchesOrigin: () => this.machine.originDraft === this.machine.shownDraft,
    isDropped: () => this.machine.drop,
    clearDrop: () => { this.dispatch({type: 'CLEAR_DROP'}); },
    ambientFloor: () => this.machine.ambientFloor,
    setAmbientFloor: floor => { this.dispatch({type: 'SET_NOISE_FLOORS', ambientFloor: floor}); },
    setNoiseGateThreshold: threshold => { this.dispatch({type: 'SET_NOISE_FLOORS', noiseGateThreshold: threshold}); },
    setLastClipFloor: floor => { this.dispatch({type: 'SET_NOISE_FLOORS', lastClipFloor: floor}); },
    setMicProcessing: settings => { this.micProcessing = settings; },
    onWarmup: () => { this.host?.onWarmup?.(); },
    setUi: updater => {
      setUiPhase(updater);
      this.dispatch({type: 'UI_PHASE_SYNCED', ui: getVoiceSnapshot().ui});
    },
    rearm: () => this.rearm(),
    stop: (discard = false, resume = true) => this.stop(discard, resume),
    deliverTranscript: (raw, auto, stripWake = false, fromWake = false, fromBarge = false) =>
      this.deliverTranscript(raw, auto, stripWake, fromWake, fromBarge),
    submitClip: (blob, seconds, auto, stripWake = false, fromWake = false, fromBarge = false) =>
      this.submitClip(blob, seconds, auto, stripWake, fromWake, fromBarge),
  };

  private dispatch(event: VoiceEvent): VoiceEffect[] {
    const result = voiceReducer(this.machine, event, {
      available: this.available(),
      hidden: typeof document !== 'undefined' ? document.hidden : false,
    });
    this.machine = result.state;
    this.executeEffects(result.effects);
    return result.effects;
  }

  private executeEffects(effects: VoiceEffect[]) {
    for (const effect of effects) {
      switch (effect.type) {
        case 'SET_UI':
          setUiPhase(effect.updater);
          this.machine = {...this.machine, capture: deriveCapturePhase(getVoiceSnapshot().ui)};
          break;
        case 'SET_MODE':
          setVoiceMode(effect.enabled, effect.notice);
          break;
        case 'SET_WAKE_STANDBY':
          if (!effect.onlyIfStandby || getVoiceSnapshot().mode === 'standby') {
            setWakeStandby(effect.enabled, effect.notice, effect.explicit);
          }
          break;
        case 'RETURN_TO_WAKE_STANDBY':
          if (!returnToWakeStandby()) setVoiceMode(false);
          break;
        case 'CLEAR_NOTICE':
          clearDictationNotice();
          break;
        case 'HOLD_READING':
          holdReading(effect.held, effect.immediate, effect.resume);
          break;
        case 'STOP_READING':
          stopReading(effect.explicit, effect.keepAuto);
          break;
        case 'SPEAK_WAKE_GREETING':
          if (!speakWakeGreeting()) {
            this.dispatch({type: 'GREETING_NOT_SPOKEN', mode: getVoiceSnapshot().mode});
          }
          break;
        case 'SET_AUTO_READ':
          setAutoRead(effect.enabled);
          break;
        case 'SET_MODE_READING':
          setModeReading(effect.enabled);
          break;
        case 'REPLAY_LAST_REPLY':
          if (replayLastReply()) {
            setUiPhase({phase: 'idle'});
          } else {
            if (getVoiceSnapshot().mode === 'handsfree') {
              this.machine = {...this.machine, arm: 'armed'};
            }
            setUiPhase({phase: 'notice', error: false, text: 'There is no completed reply to read aloud.'});
          }
          break;
        case 'INTERRUPT_TURN':
          this.host?.onInterrupt?.();
          break;
        case 'DELIVER_TEXT':
          this.host?.onText(effect.text, {autoSend: effect.autoSend});
          break;
        case 'SEND_NOW':
          if (this.host && !this.host.disabled && sendsDictation() && this.available()) {
            this.host.onSend();
          }
          break;
        case 'START_WAITING_TIMER':
          this.startWaitingTimer(effect.words, effect.delayMs);
          break;
        case 'STOP_WAITING_TIMER':
          this.stopWaitingTimer();
          break;
        case 'CLEAR_RECORD_TIMER':
          clearInterval(this.recordTimer);
          this.recordTimer = 0;
          break;
        case 'CLOSE_METER':
          this.closeMeter();
          break;
        case 'RESET_MIC_LEVEL':
          resetMicLevel();
          break;
        case 'PULSE_WAKE_HIT':
          pulseWakeHit();
          break;
        case 'PLAY_WAKE_CUE':
          playVoiceWakeCue();
          break;
        case 'RESET_WAKE_LOAD':
          resetWakeLoadState();
          break;
        case 'WARMUP':
          this.host?.onWarmup?.();
          break;
        case 'CANCEL_BARGE':
          this.cancelBarge(effect.resume);
          break;
        case 'FINISH_BARGE':
          this.barge?.finishCapture();
          break;
        case 'CANCEL_WAKE':
          this.cancelWake(effect.terminate, effect.resume);
          break;
        case 'FINISH_WAKE':
          this.wake?.finishCapture();
          break;
        case 'DISCARD_HANDS_FREE':
          this.discardHandsFreeCapture(effect.resume);
          break;
        case 'STOP_RECORDER':
          this.stopRecorderHandle(effect.discard, effect.resume);
          break;
        case 'START_RECORDING_SESSION':
          if (effect.mine < 0) void this.start(effect.auto);
          else void startRecordingSession({auto: effect.auto, disabled: effect.disabled, mine: effect.mine, runtime: this.runtime});
          break;
        case 'START_WAKE_MONITOR':
          this.startWake();
          break;
        case 'START_BARGE_MONITOR':
          this.startBarge();
          break;
        case 'TERMINATE_VAD':
          terminateVadWorker();
          break;
        case 'TEARDOWN_AEC':
          teardownAecOutput();
          break;
        case 'RECONCILE':
          this.reconcile();
          break;
      }
    }
  }

  available(): boolean {
    return getVoiceSnapshot().enabled && dictationSupported();
  }

  rearm() {
    this.dispatch({
      type: 'REARM',
      snap: getVoiceSnapshot(),
      available: this.available(),
      hidden: document.hidden,
    });
  }

  wakeDiagnostics(): WakeDiagnostics | null {
    return this.wake?.diagnostics() ?? null;
  }

  noiseDiagnostics(): {ambientFloor: number; noiseGateThreshold: number; micProcessing: MicProcessingSettings | null} {
    return {
      ambientFloor: this.machine.ambientFloor,
      noiseGateThreshold: this.machine.noiseGateThreshold,
      micProcessing: this.micProcessing,
    };
  }

  private currentText(): string {
    const h = this.host;
    return h ? (h.draftRef ? h.draftRef.current : (h.text ?? '')) : '';
  }

  private updateDraftSubscription() {
    const fn = this.host?.subscribeDraft ?? null;
    if (fn === this.subscribedDraftFn) return;
    this.unsubDraft?.();
    this.unsubDraft = null;
    this.subscribedDraftFn = fn;
    if (fn) {
      this.unsubDraft = fn(() => {
        const snap = getVoiceSnapshot();
        if (snap.ui.phase === 'pending' && this.currentText() !== snap.ui.text) {
          this.stopWaiting();
        }
      });
    }
  }

  attachHost(initial: VoiceHostContext): () => void {
    this.attachCount++;
    if (this.attachCount === 1) {
      this.host = initial;
      this.dispatch({type: 'HOST_ATTACH', draft: initial.draft});
      this.updateDraftSubscription();
      registerTransitionHook((prev, next) => this.onTransition(prev, next));
      this.unsubReplyRead = onReplyRead(() => {
        this.dispatch({type: 'REPLY_READ_FINISHED', mode: getVoiceSnapshot().mode});
      });
      registerYieldListening(includeCapturing => {
        this.dispatch({
          type: 'YIELD_LISTENING',
          includeCapturing,
          snap: getVoiceSnapshot(),
          bargeCapturing: Boolean(this.barge?.isCapturing()),
          wakeCapturing: Boolean(this.wake?.isCapturing()),
        });
      });
      this.installDocumentListeners();
      this.scheduleWakeRestore();
    }
    return () => this.detachHost();
  }

  private detachHost() {
    if (this.attachCount === 0) return;
    this.attachCount--;
    if (this.attachCount > 0) return;

    registerTransitionHook(null);
    this.unsubDraft?.();
    this.unsubDraft = null;
    this.subscribedDraftFn = null;
    this.unsubReplyRead?.();
    this.unsubReplyRead = null;
    registerYieldListening(null);
    this.removeDocumentListeners();
    if (this.restoreWakeTimer) { window.clearTimeout(this.restoreWakeTimer); this.restoreWakeTimer = 0; }

    this.dispatch({type: 'HOST_DETACH', hasRecorder: Boolean(this.recorder), ui: getVoiceSnapshot().ui});
    this.host = null;
  }

  syncHost(next: VoiceHostContext) {
    const prev = this.host;
    this.host = next;
    this.updateDraftSubscription();
    if (!prev) {
      this.dispatch({type: 'HOST_ATTACH', draft: next.draft});
      this.scheduleWakeRestore();
      this.reconcile();
      return;
    }

    const snap = getVoiceSnapshot();
    const draftChanged = next.draft !== prev.draft;
    this.dispatch({
      type: 'HOST_SYNC',
      draft: next.draft,
      draftChanged,
      text: this.currentText(),
      attachedChanged: next.attached !== prev.attached,
      disabled: next.disabled,
      sends: next.sends,
      available: this.available(),
      hidden: document.hidden,
      turnRunning: next.turnRunning,
      prevTurnRunning: prev.turnRunning,
      voiceSpeaking: next.voiceSpeaking,
      prevVoiceSpeaking: prev.voiceSpeaking,
      snap,
      hasRecorder: Boolean(this.recorder),
      bargeCapturing: Boolean(this.barge?.isCapturing()),
      wakeCapturing: Boolean(this.wake?.isCapturing()),
      hasReturnToWake: shouldReturnToWakeStandby(),
    });

    this.scheduleWakeRestore();
    this.reconcile();
  }

  private scheduleWakeRestore() {
    const snap = getVoiceSnapshot();
    if (this.machine.restoredWake || !this.available() || !snap.wakeAllowed || !wakeWordSupported() || this.restoreWakeTimer) return;
    this.restoreWakeTimer = window.setTimeout(() => {
      this.restoreWakeTimer = 0;
      this.dispatch({
        type: 'WAKE_RESTORE_FIRED',
        mode: getVoiceSnapshot().mode,
        hidden: document.hidden,
        wakeEnabled: wakeWordEnabled(),
      });
    }, 250);
  }

  private installDocumentListeners() {
    const typing = (target: EventTarget | null) => target instanceof HTMLElement
      && (target.isContentEditable || !!target.closest('input, textarea, select, button, a, [role="menu"], [role="dialog"], iframe'));
    this.onKeyDown = (event: KeyboardEvent) => {
      if (!this.available()) return;
      if (event.code !== 'Space' || event.repeat || event.ctrlKey || event.metaKey || event.altKey || typing(event.target)) return;
      event.preventDefault();
      void this.start(false);
    };
    this.onKeyUp = (event: KeyboardEvent) => {
      if (!this.available()) return;
      if (event.code === 'Space' && this.machine.held) { event.preventDefault(); this.stop(); }
    };
    this.onVisibility = () => {
      if (!this.available()) return;
      if (document.hidden) {
        this.dispatch({
          type: 'VISIBILITY_HIDDEN',
          snap: getVoiceSnapshot(),
          wakeEnabled: wakeWordEnabled(),
          shouldReturnStandby: shouldReturnToWakeStandby(),
          wakeCapturing: Boolean(this.wake?.isCapturing()),
          hasRecorder: Boolean(this.recorder),
        });
        return;
      }
      this.dispatch({
        type: 'VISIBILITY_VISIBLE',
        mode: getVoiceSnapshot().mode,
        wakeEnabled: wakeWordEnabled(),
      });
    };
    document.addEventListener('keydown', this.onKeyDown);
    document.addEventListener('keyup', this.onKeyUp);
    document.addEventListener('visibilitychange', this.onVisibility);
  }

  private removeDocumentListeners() {
    if (this.onKeyDown) document.removeEventListener('keydown', this.onKeyDown);
    if (this.onKeyUp) document.removeEventListener('keyup', this.onKeyUp);
    if (this.onVisibility) document.removeEventListener('visibilitychange', this.onVisibility);
    this.onKeyDown = null;
    this.onKeyUp = null;
    this.onVisibility = null;
  }

  private onTransition(prev: VoiceSnapshot, next: VoiceSnapshot) {
    if (prev.mode !== next.mode) {
      if (next.mode === 'off') this.micProcessing = null;
      this.dispatch({
        type: 'MODE_TRANSITION',
        prev: prev.mode,
        next: next.mode,
        ui: next.ui,
        hasWake: Boolean(this.wake),
        wakeCapturing: Boolean(this.wake?.isCapturing()),
        hasRecorder: Boolean(this.recorder),
        hasBarge: Boolean(this.barge),
      });
      return;
    }
    this.reconcile();
  }

  private closeMeter() {
    if (!this.meter) return;
    this.meter.cleanup?.();
    clearInterval(this.meter.poll);
    void this.meter.context.close().catch(() => {});
    this.meter = null;
  }

  private stopRecorderHandle(discard: boolean, resume: boolean) {
    const active = this.recorder;
    if (!active) return;
    if (discard) active.discard(resume);
    if (discard || active.media.state !== 'recording') this.recorder = null;
    if (active.media.state === 'recording') active.media.stop();
  }

  cancelBarge(resume = true) {
    if (!this.barge) return;
    const wasCapturing = this.barge.isCapturing();
    this.barge.cancel();
    this.barge = null;
    resetMicLevel();
    if (!wasCapturing) return;
    this.dispatch({type: 'CLEAR_DROP'});
    holdReading(false, false, resume);
    setUiPhase(current => current.phase === 'recording' ? {phase: 'idle'} : current);
  }

  cancelWake(terminate = false, resume = true) {
    if (!this.wake) {
      if (terminate && getVoiceSnapshot().mode === 'off') terminateVadWorker();
      return;
    }
    const wasCapturing = this.wake.isCapturing();
    const session = this.wake;
    this.wake = null;
    session.cancel(terminate);
    resetMicLevel();
    resetWakeLoadState();
    if (!wasCapturing) return;
    this.dispatch({type: 'CLEAR_DROP'});
    holdReading(false, false, resume);
    setUiPhase(current => current.phase === 'recording' ? {phase: 'idle'} : current);
  }

  private stopWaitingTimer() {
    if (!this.waitingTimer) return;
    clearInterval(this.waitingTimer);
    this.waitingTimer = 0;
  }

  stopWaiting() {
    const snap = getVoiceSnapshot();
    if (!this.waitingTimer && snap.ui.phase !== 'pending') return;
    this.dispatch({type: 'PENDING_CANCELLED'});
  }

  private startWaitingTimer(words: string, delayMs: number) {
    this.stopWaitingTimer();
    const until = Date.now() + delayMs;
    setUiPhase({phase: 'pending', text: words, seconds: Math.ceil(delayMs / 1000)});
    this.waitingTimer = window.setInterval(() => {
      const left = until - Date.now();
      if (left > 0) {
        setUiPhase(current => current.phase === 'pending' ? {...current, seconds: Math.ceil(left / 1000)} : current);
        return;
      }
      this.dispatch({
        type: 'PENDING_EXPIRED',
        words,
        currentText: this.currentText(),
        canSend: Boolean(this.host && !this.host.disabled && sendsDictation() && this.available()),
      });
    }, 100);
  }

  deliverTranscript(raw: string, auto: boolean, stripWake: boolean | WakeStripMode = false, fromWake = false, fromBarge = false) {
    setLastVoiceError('');
    const snap = getVoiceSnapshot();
    const transcript = stripWakeByMode(raw, stripWake, wakePhrase());
    this.dispatch({
      type: 'TRANSCRIPT_DELIVERED',
      transcript,
      auto,
      stripWake,
      fromWake,
      fromBarge,
      snap,
      currentText: this.currentText(),
      wakePhrase: wakePhrase(),
      sendsDictation: sendsDictation(),
      commandShaped: transcript ? commandShaped(transcript) : false,
      turnRunning: Boolean(this.host?.turnRunning),
      voiceSpeaking: Boolean(this.host?.voiceSpeaking),
      canReturnStandby: snap.mode === 'handsfree' && !this.host?.turnRunning && shouldReturnToWakeStandby(),
      canEnterVoiceMode: snap.mode === 'standby' && voiceModeSupported() && autoRead() && readAloudOffered(),
      voiceModeSupported: voiceModeSupported(),
      maxNoiseFloor: MAX_NOISE_FLOOR,
      sendDelayMs: sendDelaySeconds() * 1000,
    });
  }

  submitClip(blob: Blob, seconds: number, auto: boolean, stripWake: boolean | WakeStripMode = false, fromWake = false, fromBarge = false) {
    this.dispatch({type: 'CLIP_SUBMIT_START'});
    transcribe(blob, Math.min(seconds, MAX_SECONDS))
      .then(raw => this.deliverTranscript(raw, auto, stripWake, fromWake, fromBarge))
      .catch(error => {
        const message = error instanceof Error ? error.message : String(error);
        setLastVoiceError(message);
        const standby = getVoiceSnapshot().mode === 'standby';
        this.dispatch({
          type: 'CLIP_SUBMIT_ERROR',
          message,
          standby,
        });
        if (!standby) showToast(message, {tone: 'error', dedupeKey: 'dictation'});
      });
  }

  stop(discard = false, resume = true) {
    this.dispatch({
      type: 'STOP_REQUESTED',
      discard,
      resume,
      ui: getVoiceSnapshot().ui,
      hasRecorder: Boolean(this.recorder),
      recorderRecording: this.recorder?.media.state === 'recording',
      bargeCapturing: Boolean(this.barge?.isCapturing()),
      wakeCapturing: Boolean(this.wake?.isCapturing()),
    });
  }

  private discardHandsFreeCapture(resume = true) {
    this.stop(true, resume);
    holdReading(false, false, resume);
    setUiPhase(current => (current.phase === 'recording' || current.phase === 'opening') ? {phase: 'idle'} : current);
  }

  async start(auto = false) {
    const disabled = Boolean(this.host?.disabled);
    const snap = getVoiceSnapshot();
    const result = voiceReducer(this.machine, {
      type: 'START_REQUESTED',
      auto,
      disabled,
      uiPhase: snap.ui.phase,
      hasActiveCapture: Boolean(this.recorder || this.barge?.isCapturing() || this.wake?.isCapturing()),
      draft: this.machine.shownDraft,
    }, {
      available: this.available(),
      hidden: document.hidden,
    });
    this.machine = result.state;
    const sessionEffect = result.effects.find(
      (effect): effect is Extract<VoiceEffect, {type: 'START_RECORDING_SESSION'}> => effect.type === 'START_RECORDING_SESSION',
    );
    this.executeEffects(result.effects.filter(effect => effect.type !== 'START_RECORDING_SESSION'));
    if (sessionEffect) {
      await startRecordingSession({
        auto: sessionEffect.auto,
        disabled: sessionEffect.disabled,
        mine: sessionEffect.mine,
        runtime: this.runtime,
      });
    }
  }

  onMicButtonClick() {
    const snap = getVoiceSnapshot();
    if (snap.mode === 'handsfree') {
      this.dispatch({type: 'MIC_BUTTON_CLICK', snap});
      return;
    }
    if (snap.ui.phase === 'recording' || snap.ui.phase === 'opening' || this.machine.held) this.stop();
    else void this.start(false);
  }

  onWakeToggleClick() {
    this.dispatch({
      type: 'WAKE_TOGGLE_CLICK',
      snap: getVoiceSnapshot(),
      wakeEnabled: wakeWordEnabled(),
    });
  }

  private startWake() {
    setWakeLoadState({loading: true, stage: '', progress: null, suspended: false});
    const session = startWakeMonitor({
      maxSeconds: MAX_SECONDS,
      onLoadProgress: (stage, progress) => {
        if (this.wake !== session) return;
        setWakeLoadState({stage, progress});
      },
      onReady: ok => {
        if (this.wake !== session) return;
        setWakeLoadState({loading: !ok, ...(ok ? {stage: '', progress: null} : {})});
      },
      onLevel: reportMicLevel,
      onAudioState: suspended => {
        if (this.wake !== session) return;
        setWakeLoadState({suspended});
        if (suspended) resetMicLevel();
      },
      onWake: () => {
        if (this.wake !== session) return;
        this.dispatch({type: 'WAKE_DETECTED'});
      },
      onTick: seconds => setUiPhase(current => current.phase === 'recording' ? {...current, seconds} : current),
      onPreview: (preview, live) => setUiPhase(current => current.phase === 'recording' ? {...current, preview, live: !!live} : current),
      onWakeOnly: () => {
        if (this.wake !== session) return false;
        const canEnter = autoRead() && readAloudOffered() && voiceModeSupported();
        if (!canEnter) return false;
        this.wake = null;
        session.cancel(false);
        this.dispatch({type: 'WAKE_ONLY_DETECTED', canEnterVoiceMode: true});
        return true;
      },
      onCommandTimeout: () => {
        if (this.wake !== session) return;
        this.dispatch({type: 'WAKE_COMMAND_TIMEOUT'});
      },
      onClip: (blob, seconds, stripMode) => {
        this.wake = null;
        resetWakeLoadState();
        holdReading(false);
        if (this.machine.originDraft !== this.machine.shownDraft || this.machine.drop) {
          this.dispatch({type: 'CLEAR_DROP'});
          setUiPhase({phase: 'idle'});
          this.reconcile();
          return;
        }
        this.submitClip(blob, seconds, false, stripMode, true);
      },
      onTranscript: (raw, stripMode) => {
        this.wake = null;
        resetWakeLoadState();
        holdReading(false);
        if (this.machine.originDraft !== this.machine.shownDraft || this.machine.drop) {
          this.dispatch({type: 'CLEAR_DROP'});
          setUiPhase({phase: 'idle'});
          this.reconcile();
          return;
        }
        this.deliverTranscript(raw, false, stripMode, true);
      },
      onEnded: reason => {
        if (this.wake !== session) return;
        this.wake = null;
        this.dispatch({type: 'WAKE_ENDED', reason});
      },
    });
    this.wake = session;
  }

  private startBarge() {
    const session = startBargeMonitor({
      maxSeconds: MAX_SECONDS,
      onLevel: reportMicLevel,
      onInterrupt: () => {
        this.dispatch({type: 'BARGE_INTERRUPTED'});
      },
      onTick: seconds => setUiPhase(current => current.phase === 'recording' ? {...current, seconds} : current),
      onPreview: (preview, live) => setUiPhase(current => current.phase === 'recording' ? {...current, preview, live: !!live} : current),
      onClip: (blob, seconds) => {
        this.barge = null;
        holdReading(false);
        if (this.machine.originDraft !== this.machine.shownDraft || this.machine.drop) {
          this.dispatch({type: 'CLEAR_DROP'});
          setUiPhase({phase: 'idle'});
          this.reconcile();
          return;
        }
        this.submitClip(blob, seconds, getVoiceSnapshot().mode === 'handsfree', false, false, true);
      },
      onTranscript: raw => {
        this.barge = null;
        holdReading(false);
        if (this.machine.originDraft !== this.machine.shownDraft || this.machine.drop) {
          this.dispatch({type: 'CLEAR_DROP'});
          setUiPhase({phase: 'idle'});
          this.reconcile();
          return;
        }
        this.deliverTranscript(raw, getVoiceSnapshot().mode === 'handsfree', false, false, true);
      },
      onEnded: () => {
        if (this.barge !== session) return;
        this.barge = null;
        this.dispatch({type: 'BARGE_ENDED'});
      },
    });
    this.barge = session;
  }

  reconcile() {
    if (this.reconciling) {
      this.needsReconcile = true;
      return;
    }
    this.reconciling = true;
    try {
      do {
        this.needsReconcile = false;
        const plan = planReconcile(
          this.machine,
          getVoiceSnapshot(),
          this.host,
          {
            available: this.available(),
            hidden: document.hidden,
            wakeWordSupported: wakeWordSupported(),
            bargeInSupported: bargeInSupported(),
          },
          {
            hasRecorder: Boolean(this.recorder),
            hasBarge: Boolean(this.barge),
            bargeCapturing: Boolean(this.barge?.isCapturing()),
            hasWake: Boolean(this.wake),
            wakeCapturing: Boolean(this.wake?.isCapturing()),
          },
        );
        this.machine = plan.state;
        this.executeEffects(plan.effects);
      } while (this.needsReconcile);
    } finally {
      this.reconciling = false;
    }
  }
}

export const voiceController = new VoiceController();
export const wakeSessionDiagnostics = () => voiceController.wakeDiagnostics();
export const voiceNoiseDiagnostics = () => voiceController.noiseDiagnostics();
