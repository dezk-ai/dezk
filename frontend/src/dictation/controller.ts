/* Centralized voice-mode controller (ADR 0305 / ADR 0312).
 * Owns all imperative capture/monitor sessions and reconciles every transition through a single deterministic loop. */
import {teardownAecOutput} from '../voice-aec';
import {type BargeSession, startBargeMonitor} from '../voice-barge';
import {type WakeDiagnostics, type WakeSession, startWakeMonitor, wakeWordSupported} from '../voice-wake';
import {stripWakeByMode, type WakeStripMode} from '../wake-match';
import {
  autoRead, holdReading, onReplyRead, readAloudOffered, registerYieldListening, replayLastReply, sendDelaySeconds,
  sendsDictation, setAutoRead, setModeReading, speakWakeGreeting, stopReading, wakePhrase, wakeWordEnabled,
} from '../read-aloud';
import {bargeInSupported, terminateVadWorker} from '../vad-worker-client';
import {playVoiceWakeCue} from './cues';
import {type MicProcessingSettings, pulseWakeHit, reportMicLevel, resetMicLevel} from './mic-level';
import {startRecordingSession} from './recording';
import {
  MAX_NOISE_FLOOR, MAX_SECONDS, clearDictationNotice, commandShaped, dictationSupported,
  getVoiceSnapshot, registerTransitionHook, resetWakeLoadState, returnToWakeStandby,
  setUiPhase, setVoiceMode, setWakeLoadState, setWakeStandby, shouldReturnToWakeStandby,
  transcribe, voiceModeSupported,
} from './store';
import type {MeterHandle, RecorderHandle, RecordingRuntime, VoiceHostContext, VoiceSnapshot} from './types';
import {isAmbientNoiseTranscript, isVoiceBackchannel, matchVoiceCommand} from './voice-commands';

class VoiceController {
  private host: VoiceHostContext | null = null;
  private attachCount = 0;

  private recorder: RecorderHandle | null = null;
  private meter: MeterHandle | null = null;
  private barge: BargeSession | null = null;
  private wake: WakeSession | null = null;

  private recordTimer = 0;
  private waitingTimer = 0;
  private restoreWakeTimer = 0;
  private pressSeq = 0;
  private startedAt = 0;
  private held = false;
  private armed = false;
  private skipInitialArm = false;
  private drop = false;
  private originDraft = 0;
  private shownDraft = 0;
  private ambientFloor = 0;
  private noiseGateThreshold = 0;
  private lastClipFloor = 0;
  private micProcessing: MicProcessingSettings | null = null;
  private resumeWakeOnVisible = false;
  private restoredWake = false;
  private reconciling = false;
  private needsReconcile = false;
  private bargeSuppressed = false;
  private cancelPending = false;

  private unsubDraft: (() => void) | null = null;
  private subscribedDraftFn: ((listener: () => void) => () => void) | null = null;
  private unsubReplyRead: (() => void) | null = null;
  private onKeyDown: ((event: KeyboardEvent) => void) | null = null;
  private onKeyUp: ((event: KeyboardEvent) => void) | null = null;
  private onVisibility: (() => void) | null = null;

  private readonly runtime: RecordingRuntime = {
    isCurrentPress: mine => this.pressSeq === mine,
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
    setHeld: held => { this.held = held; },
    draftMatchesOrigin: () => this.originDraft === this.shownDraft,
    isDropped: () => this.drop,
    clearDrop: () => { this.drop = false; },
    ambientFloor: () => this.ambientFloor,
    setAmbientFloor: floor => { this.ambientFloor = floor; },
    setNoiseGateThreshold: threshold => { this.noiseGateThreshold = threshold; },
    setLastClipFloor: floor => { this.lastClipFloor = floor; },
    setMicProcessing: settings => { this.micProcessing = settings; },
    onWarmup: () => { this.host?.onWarmup?.(); },
    setUi: updater => setUiPhase(updater),
    rearm: () => this.rearm(),
    stop: (discard = false, resume = true) => this.stop(discard, resume),
    deliverTranscript: (raw, auto, stripWake = false, fromWake = false, fromBarge = false) =>
      this.deliverTranscript(raw, auto, stripWake, fromWake, fromBarge),
    submitClip: (blob, seconds, auto, stripWake = false, fromWake = false, fromBarge = false) =>
      this.submitClip(blob, seconds, auto, stripWake, fromWake, fromBarge),
  };

  available(): boolean {
    return getVoiceSnapshot().enabled && dictationSupported();
  }

  rearm() {
    const snap = getVoiceSnapshot();
    if (!this.available() || document.hidden) return;
    if (snap.mode === 'standby') {
      if (snap.ui.phase === 'notice' && snap.ui.error) setUiPhase({phase: 'idle'});
      this.reconcile();
      return;
    }
    if (snap.mode !== 'handsfree') return;
    if (snap.ui.phase === 'notice' && snap.ui.error) setUiPhase({phase: 'idle'});
    this.armed = true;
    this.reconcile();
  }

  wakeDiagnostics(): WakeDiagnostics | null {
    return this.wake?.diagnostics() ?? null;
  }

  noiseDiagnostics(): {ambientFloor: number; noiseGateThreshold: number; micProcessing: MicProcessingSettings | null} {
    return {
      ambientFloor: this.ambientFloor,
      noiseGateThreshold: this.noiseGateThreshold,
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
      this.originDraft = initial.draft;
      this.shownDraft = initial.draft;
      this.updateDraftSubscription();
      registerTransitionHook((prev, next) => this.onTransition(prev, next));
      this.unsubReplyRead = onReplyRead(() => {
        if (getVoiceSnapshot().mode === 'handsfree') {
          this.armed = true;
          this.ArmOrReconcile();
        }
      });
      registerYieldListening(includeCapturing => {
        const snap = getVoiceSnapshot();
        const cur = snap.ui;
        const idleListening = cur.phase === 'recording' && cur.source === 'auto' && !cur.heard;
        const openingAuto = cur.phase === 'opening' && cur.source === 'auto';
        const activeHandsFree = includeCapturing && (
          (cur.phase === 'recording' && cur.source !== 'ptt')
          || Boolean(this.barge?.isCapturing())
          || Boolean(this.wake?.isCapturing())
        );
        if (idleListening || openingAuto || activeHandsFree) {
          this.discardHandsFreeCapture(false);
        }
      });
      this.installDocumentListeners();
      this.scheduleWakeRestore();
    }
    return () => this.detachHost();
  }

  private ArmOrReconcile() {
    this.reconcile();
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
    clearInterval(this.waitingTimer);
    this.waitingTimer = 0;
    clearInterval(this.recordTimer);
    this.recordTimer = 0;

    this.drop = true;
    this.stop();
    this.cancelWake(true);
    setVoiceMode(false);
    setWakeStandby(false);
    holdReading(false);
    terminateVadWorker();
    teardownAecOutput();

    this.host = null;
    this.armed = false;
    this.skipInitialArm = false;
    this.restoredWake = false;
    this.resumeWakeOnVisible = false;
    this.cancelPending = false;
  }

  syncHost(next: VoiceHostContext) {
    const prev = this.host;
    this.host = next;
    this.shownDraft = next.draft;
    this.updateDraftSubscription();
    if (!prev) {
      this.originDraft = next.draft;
      this.scheduleWakeRestore();
      this.reconcile();
      return;
    }

    if (next.draft !== prev.draft) {
      this.bargeSuppressed = false;
      this.cancelPending = false;
      const snap = getVoiceSnapshot();
      const nonPttActive = (snap.ui.phase === 'recording' && snap.ui.source !== 'ptt')
        || (snap.ui.phase === 'opening' && snap.ui.source !== 'ptt');
      if (nonPttActive || this.barge?.isCapturing() || this.wake?.isCapturing()) this.drop = true;
      this.stop();
      this.stopWaiting();
      stopReading();
      if (!(snap.mode === 'handsfree' && returnToWakeStandby())) setVoiceMode(false);
      setUiPhase(current => current.phase === 'notice' ? {phase: 'idle'} : current);
    } else {
      const snap = getVoiceSnapshot();
      if (snap.ui.phase === 'pending' && this.currentText() !== snap.ui.text) this.stopWaiting();
      if (next.attached !== prev.attached) this.stopWaiting();
      if (next.disabled || !next.sends || !this.available()) this.stopWaiting();
      const wasActive = prev.turnRunning || prev.voiceSpeaking;
      const isActive = next.turnRunning || next.voiceSpeaking;
      if (isActive && !wasActive) {
        setUiPhase(current => current.phase === 'notice' && !current.error ? {phase: 'idle'} : current);
      } else if (wasActive && !isActive) {
        if (this.cancelPending) {
          this.cancelPending = false;
        } else if (snap.mode === 'handsfree' && !next.disabled && !document.hidden && !this.currentText().trim()
          && (snap.ui.phase === 'idle' || (snap.ui.phase === 'notice' && !snap.ui.error))
          && !this.recorder && !this.barge?.isCapturing() && !this.wake?.isCapturing()) {
          this.armed = true;
        }
      }
    }

    this.scheduleWakeRestore();
    this.reconcile();
  }

  private scheduleWakeRestore() {
    const snap = getVoiceSnapshot();
    if (this.restoredWake || !this.available() || !snap.wakeAllowed || !wakeWordSupported() || this.restoreWakeTimer) return;
    this.restoreWakeTimer = window.setTimeout(() => {
      this.restoreWakeTimer = 0;
      this.restoredWake = true;
      const cur = getVoiceSnapshot();
      if (cur.mode === 'off' && !document.hidden && wakeWordEnabled()) {
        setWakeStandby(true, '', false);
      }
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
      if (event.code === 'Space' && this.held) { event.preventDefault(); this.stop(); }
    };
    this.onVisibility = () => {
      if (!this.available()) return;
      if (document.hidden) {
        const snap = getVoiceSnapshot();
        const shouldResumeWake = (snap.mode === 'standby' || shouldReturnToWakeStandby()) && wakeWordEnabled();
        const nonPttRecording = snap.ui.phase === 'recording' && snap.ui.source !== 'ptt';
        if (nonPttRecording || this.wake?.isCapturing()) this.drop = true;
        this.stop();
        this.cancelWake(true);
        terminateVadWorker();
        if (snap.mode === 'handsfree') setVoiceMode(false);
        if (getVoiceSnapshot().mode === 'standby') setWakeStandby(false);
        if (shouldResumeWake) this.resumeWakeOnVisible = true;
        this.reconcile();
        return;
      }
      if (!this.resumeWakeOnVisible) return;
      this.resumeWakeOnVisible = false;
      if (getVoiceSnapshot().mode === 'off' && wakeWordEnabled()) {
        setWakeStandby(true, '', false);
      }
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
      this.bargeSuppressed = false;
      this.cancelPending = false;
      if (next.mode === 'handsfree') {
        if (this.skipInitialArm) { this.skipInitialArm = false; this.armed = false; }
        else this.armed = true;
        if (this.wake) {
          if (this.wake.isCapturing()) this.drop = true;
          this.cancelWake(false);
        }
      } else if (prev.mode === 'handsfree') {
        this.armed = false;
        const nonPttActive = (next.ui.phase === 'recording' && next.ui.source === 'auto')
          || (next.ui.phase === 'opening' && next.ui.source === 'auto');
        if ((nonPttActive && this.recorder) || (next.ui.phase === 'opening' && next.ui.source === 'auto')) {
          this.discardHandsFreeCapture();
        } else {
          this.cancelBarge();
        }
      }
      if (prev.mode === 'standby' && next.mode !== 'standby' && next.mode !== 'enrolling') {
        if (this.wake?.isCapturing()) this.drop = true;
        this.cancelWake(next.mode === 'off');
      }
      if (next.mode === 'enrolling') {
        this.armed = false;
        if (this.wake) {
          if (this.wake.isCapturing()) this.drop = true;
          this.cancelWake(false);
        }
        this.cancelBarge(false);
        this.discardHandsFreeCapture(false);
      }
      if (next.mode === 'standby') {
        this.ambientFloor = 0;
        this.noiseGateThreshold = 0;
        this.lastClipFloor = 0;
      }
      if (next.mode === 'off') {
        this.ambientFloor = 0;
        this.noiseGateThreshold = 0;
        this.lastClipFloor = 0;
        this.micProcessing = null;
        if (!this.wake && !this.recorder && !this.barge && next.ui.phase !== 'opening') {
          terminateVadWorker();
        }
      }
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

  cancelBarge(resume = true) {
    if (!this.barge) return;
    const wasCapturing = this.barge.isCapturing();
    this.barge.cancel();
    this.barge = null;
    resetMicLevel();
    if (!wasCapturing) return;
    this.drop = false;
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
    this.drop = false;
    holdReading(false, false, resume);
    setUiPhase(current => current.phase === 'recording' ? {phase: 'idle'} : current);
  }

  stopWaiting() {
    const snap = getVoiceSnapshot();
    if (!this.waitingTimer && snap.ui.phase !== 'pending') return;
    clearInterval(this.waitingTimer);
    this.waitingTimer = 0;
    setUiPhase(current => current.phase === 'pending' ? {phase: 'idle'} : current);
  }

  private waitToSend(words: string) {
    const delayMs = sendDelaySeconds() * 1000;
    clearInterval(this.waitingTimer);
    this.waitingTimer = 0;
    if (delayMs <= 0) {
      setUiPhase({phase: 'idle'});
      if (this.host && !this.host.disabled && sendsDictation() && this.available()) {
        this.host.onSend();
      }
      return;
    }
    const until = Date.now() + delayMs;
    setUiPhase({phase: 'pending', text: words, seconds: Math.ceil(delayMs / 1000)});
    this.waitingTimer = window.setInterval(() => {
      const left = until - Date.now();
      if (left > 0) {
        setUiPhase(current => current.phase === 'pending' ? {...current, seconds: Math.ceil(left / 1000)} : current);
        return;
      }
      clearInterval(this.waitingTimer);
      this.waitingTimer = 0;
      setUiPhase({phase: 'idle'});
      if (!this.host || this.currentText() !== words || this.host.disabled || !sendsDictation() || !this.available()) return;
      this.host.onSend();
    }, 100);
  }

  private runLocalVoiceCommand(transcript: string, fromBarge = false): boolean {
    const turnRunning = Boolean(this.host?.turnRunning);
    const mode = getVoiceSnapshot().mode;
    const command = matchVoiceCommand(transcript, {
      turnRunning,
      reading: fromBarge || Boolean(this.host?.voiceSpeaking),
      inVoiceMode: mode === 'handsfree',
      wakePhrase: wakePhrase(),
      canReturnStandby: mode === 'handsfree' && !turnRunning && shouldReturnToWakeStandby(),
    });
    if (!command) return false;
    this.stopWaiting();
    if (command === 'return-standby') {
      stopReading(false, true);
      returnToWakeStandby();
      setUiPhase({phase: 'idle'});
      return true;
    }
    if (command === 'voice-off') {
      stopReading(false, true);
      if (mode === 'handsfree') {
        setVoiceMode(false, 'Voice mode is off. Type /voice to start it again.');
        setUiPhase({phase: 'idle'});
      } else if (mode === 'standby') {
        setWakeStandby(false, 'Wake-word standby is off. Type /voice wake on to start it again.', true);
        setUiPhase({phase: 'idle'});
      } else {
        setUiPhase({phase: 'notice', error: false, text: 'Voice mode is already off.'});
      }
      return true;
    }
    if (command === 'wake-off') {
      stopReading(false, true);
      const hadMode = mode === 'handsfree', hadWake = mode === 'standby' || getVoiceSnapshot().returnToWake;
      const msg = hadMode && hadWake
        ? 'Voice mode and wake-word standby are off.'
        : hadWake
          ? 'Wake-word standby is off. Type /voice wake on to start it again.'
          : hadMode
            ? 'Voice mode is off. Type /voice to start it again.'
            : 'Voice mode and wake-word standby are already off.';
      setVoiceMode(false);
      setWakeStandby(false, msg, true);
      setUiPhase({phase: 'idle'});
      return true;
    }
    if (command === 'cancel-turn') {
      stopReading(false, true);
      if (this.host?.turnRunning) {
        this.cancelPending = true;
        this.host.onInterrupt?.();
        setUiPhase({phase: 'notice', error: false, text: 'Stopped the running turn.'});
      } else {
        stopReading(true);
        setUiPhase({phase: 'notice', error: false, text: 'Stopped reading.'});
      }
      return true;
    }
    if (command === 'stop-reading') {
      stopReading(true);
      setUiPhase({phase: 'notice', error: false, text: 'Stopped reading.'});
      return true;
    }
    if (command === 'read-back-off') {
      setAutoRead(false);
      stopReading(true);
      setUiPhase({phase: 'notice', error: false, text: 'Read-back is off.'});
      return true;
    }
    if (command === 'read-back-on') {
      setAutoRead(true);
      setModeReading(true);
      if (mode === 'handsfree') this.armed = true;
      setUiPhase({phase: 'notice', error: false, text: 'Read-back is on.'});
      return true;
    }
    if (replayLastReply()) setUiPhase({phase: 'idle'});
    else {
      if (mode === 'handsfree') this.armed = true;
      setUiPhase({phase: 'notice', error: false, text: 'There is no completed reply to read aloud.'});
    }
    return true;
  }

  private enterVoiceModeAfterBareWake(): boolean {
    const snap = getVoiceSnapshot();
    if (snap.mode !== 'standby' || !voiceModeSupported() || !autoRead() || !readAloudOffered()) return false;
    setUiPhase({phase: 'idle'});
    this.skipInitialArm = true;
    setVoiceMode(true);
    if (!speakWakeGreeting()) {
      this.skipInitialArm = false;
      if (getVoiceSnapshot().mode === 'handsfree') {
        this.armed = true;
        this.reconcile();
      }
    }
    return true;
  }

  deliverTranscript(raw: string, auto: boolean, stripWake: boolean | WakeStripMode = false, fromWake = false, fromBarge = false) {
    if (this.originDraft !== this.shownDraft) { setUiPhase({phase: 'idle'}); this.reconcile(); return; }
    const snap = getVoiceSnapshot();
    const learnEmptyClipFloor = () => {
      if (auto && snap.mode === 'handsfree' && this.lastClipFloor > this.ambientFloor) {
        this.ambientFloor = Math.min(this.lastClipFloor, MAX_NOISE_FLOOR);
      }
      this.lastClipFloor = 0;
    };
    const stripRequested = Boolean(stripWake && stripWake !== 'none');
    const transcript = stripWakeByMode(raw, stripWake, wakePhrase());
    const handsFreeCapture = auto || fromBarge || fromWake || stripRequested || snap.mode === 'handsfree' || snap.mode === 'standby';
    if (transcript) {
      if ((auto || fromBarge || fromWake) && isAmbientNoiseTranscript(transcript)) {
        if (fromBarge) holdReading(false);
        if (fromWake && this.enterVoiceModeAfterBareWake()) { this.lastClipFloor = 0; return; }
        learnEmptyClipFloor();
        if (auto && snap.mode === 'handsfree' && !this.host?.turnRunning) this.armed = true;
        setUiPhase({phase: 'idle'});
        this.reconcile();
        return;
      }
      this.lastClipFloor = 0;
      if (handsFreeCapture && this.runLocalVoiceCommand(transcript, fromBarge)) { this.reconcile(); return; }
      if (fromBarge && isVoiceBackchannel(transcript)) {
        if (auto && snap.mode === 'handsfree' && !this.host?.turnRunning) this.armed = true;
        setUiPhase({phase: 'idle'});
        this.reconcile();
        return;
      }
      const empty = !this.currentText().trim();
      const autoSend = empty && sendsDictation() && !commandShaped(transcript);
      this.host?.onText(transcript, {autoSend});
      if (fromWake && autoSend && getVoiceSnapshot().mode === 'standby' && voiceModeSupported()) {
        this.skipInitialArm = true;
        setVoiceMode(true);
      }
      if (autoSend) this.waitToSend(transcript);
      else setUiPhase({phase: 'idle'});
    } else if (fromWake) {
      this.lastClipFloor = 0;
      if (!this.enterVoiceModeAfterBareWake()) setUiPhase({phase: 'idle'});
    } else if (stripRequested || fromBarge) {
      this.lastClipFloor = 0;
      if (snap.mode === 'handsfree' && !this.host?.turnRunning && !this.host?.voiceSpeaking) this.armed = true;
      setUiPhase({phase: 'idle'});
    } else {
      learnEmptyClipFloor();
      setUiPhase({phase: 'notice', error: false, text: 'No speech was heard. Try again closer to the microphone.'});
      if (auto) this.armed = true;
    }
    this.reconcile();
  }

  submitClip(blob: Blob, seconds: number, auto: boolean, stripWake: boolean | WakeStripMode = false, fromWake = false, fromBarge = false) {
    setUiPhase({phase: 'sending'});
    transcribe(blob, Math.min(seconds, MAX_SECONDS))
      .then(raw => this.deliverTranscript(raw, auto, stripWake, fromWake, fromBarge))
      .catch(error => {
        setUiPhase(this.originDraft !== this.shownDraft ? {phase: 'idle'}
          : {phase: 'notice', error: true, text: error instanceof Error ? error.message : String(error)});
        this.reconcile();
      });
  }

  stop(discard = false, resume = true) {
    const shouldDrop = discard || this.drop;
    this.drop = false;
    this.held = false;
    this.closeMeter();
    clearInterval(this.recordTimer);
    this.recordTimer = 0;

    const active = this.recorder;
    if (active) {
      if (shouldDrop) active.discard(resume);
      if (shouldDrop || active.media.state !== 'recording') this.recorder = null;
      if (active.media.state === 'recording') active.media.stop();
    } else {
      const ui = getVoiceSnapshot().ui;
      if (ui.phase === 'opening') {
        const wasPtt = ui.source === 'ptt';
        this.pressSeq++;
        setUiPhase({phase: 'idle'});
        if (wasPtt) holdReading(false, false, resume);
      }
    }
    if (this.barge) {
      if (this.barge.isCapturing() && !shouldDrop) this.barge.finishCapture();
      else this.cancelBarge(resume);
    }
    if (this.wake) {
      if (this.wake.isCapturing() && !shouldDrop) this.wake.finishCapture();
      else this.cancelWake(false, resume);
    }
  }

  private discardHandsFreeCapture(resume = true) {
    this.stop(true, resume);
    holdReading(false, false, resume);
    setUiPhase(current => (current.phase === 'recording' || current.phase === 'opening') ? {phase: 'idle'} : current);
  }

  async start(auto = false) {
    const disabled = Boolean(this.host?.disabled);
    const snap = getVoiceSnapshot();
    if (this.recorder || this.barge?.isCapturing() || this.wake?.isCapturing() || disabled || snap.ui.phase === 'sending' || snap.ui.phase === 'opening') return;
    this.cancelBarge();
    this.cancelWake(false);
    this.stopWaiting();
    const mine = ++this.pressSeq;
    this.held = true;
    this.drop = false;
    clearDictationNotice();
    this.originDraft = this.shownDraft;
    await startRecordingSession({auto, disabled, mine, runtime: this.runtime});
  }

  onMicButtonClick() {
    const snap = getVoiceSnapshot();
    if (snap.mode === 'handsfree') { setVoiceMode(false); return; }
    if (snap.ui.phase === 'recording' || snap.ui.phase === 'opening' || this.held) this.stop();
    else void this.start(false);
  }

  onWakeToggleClick() {
    const snap = getVoiceSnapshot();
    const wakeOn = snap.mode === 'standby' || (snap.mode === 'handsfree' && (snap.returnToWake || wakeWordEnabled()));
    if (wakeOn) {
      if (snap.mode === 'handsfree') setVoiceMode(false);
      setWakeStandby(false, '', true);
    } else {
      setWakeStandby(true, '', true);
    }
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
        pulseWakeHit();
        this.armed = false;
        this.stopWaiting();
        this.originDraft = this.shownDraft;
        this.drop = false;
        clearDictationNotice();
        playVoiceWakeCue();
        stopReading(false, true);
        holdReading(true, false);
        this.host?.onWarmup?.();
        setUiPhase({phase: 'recording', source: 'wake', seconds: 0, heard: true});
      },
      onTick: seconds => setUiPhase(current => current.phase === 'recording' ? {...current, seconds} : current),
      onPreview: (preview, live) => setUiPhase(current => current.phase === 'recording' ? {...current, preview, live: !!live} : current),
      onWakeOnly: () => {
        if (this.wake !== session) return false;
        if (!autoRead() || !readAloudOffered() || !voiceModeSupported()) return false;
        this.wake = null;
        session.cancel(false);
        resetWakeLoadState();
        stopReading(false);
        holdReading(false);
        setUiPhase({phase: 'idle'});
        this.skipInitialArm = true;
        setVoiceMode(true);
        if (!speakWakeGreeting()) {
          this.skipInitialArm = false;
          if (getVoiceSnapshot().mode === 'handsfree') {
            this.armed = true;
            this.reconcile();
          }
        }
        return true;
      },
      onCommandTimeout: () => {
        if (this.wake !== session) return;
        holdReading(false);
        setUiPhase(current => current.phase === 'recording' ? {phase: 'idle'} : current);
        this.reconcile();
      },
      onClip: (blob, seconds, stripMode) => {
        this.wake = null;
        resetWakeLoadState();
        holdReading(false);
        if (this.originDraft !== this.shownDraft || this.drop) {
          this.drop = false;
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
        if (this.originDraft !== this.shownDraft || this.drop) {
          this.drop = false;
          setUiPhase({phase: 'idle'});
          this.reconcile();
          return;
        }
        this.deliverTranscript(raw, false, stripMode, true);
      },
      onEnded: reason => {
        if (this.wake !== session) return;
        this.wake = null;
        resetMicLevel();
        resetWakeLoadState();
        holdReading(false);
        setUiPhase(current => current.phase === 'recording' ? {phase: 'idle'} : current);
        if (reason) setWakeStandby(false, reason);
        this.reconcile();
      },
    });
    this.wake = session;
  }

  private startBarge() {
    const session = startBargeMonitor({
      maxSeconds: MAX_SECONDS,
      onLevel: reportMicLevel,
      onInterrupt: () => {
        this.armed = false;
        this.stopWaiting();
        this.originDraft = this.shownDraft;
        this.drop = false;
        clearDictationNotice();
        stopReading(false, true);
        holdReading(true, false);
        this.host?.onWarmup?.();
        setUiPhase({phase: 'recording', source: 'barge', seconds: 0, heard: true});
      },
      onTick: seconds => setUiPhase(current => current.phase === 'recording' ? {...current, seconds} : current),
      onPreview: (preview, live) => setUiPhase(current => current.phase === 'recording' ? {...current, preview, live: !!live} : current),
      onClip: (blob, seconds) => {
        this.barge = null;
        holdReading(false);
        if (this.originDraft !== this.shownDraft || this.drop) {
          this.drop = false;
          setUiPhase({phase: 'idle'});
          this.reconcile();
          return;
        }
        this.submitClip(blob, seconds, getVoiceSnapshot().mode === 'handsfree', false, false, true);
      },
      onTranscript: raw => {
        this.barge = null;
        holdReading(false);
        if (this.originDraft !== this.shownDraft || this.drop) {
          this.drop = false;
          setUiPhase({phase: 'idle'});
          this.reconcile();
          return;
        }
        this.deliverTranscript(raw, getVoiceSnapshot().mode === 'handsfree', false, false, true);
      },
      onEnded: () => {
        if (this.barge !== session) return;
        this.barge = null;
        resetMicLevel();
        this.bargeSuppressed = true;
        holdReading(false);
        setUiPhase(current => current.phase === 'recording' ? {phase: 'idle'} : current);
        this.reconcile();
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
        this.step();
      } while (this.needsReconcile);
    } finally {
      this.reconciling = false;
    }
  }

  private step() {
    const snap = getVoiceSnapshot();
    const host = this.host;
    const available = this.available();

    if (!host || !available || document.hidden) {
      if (this.barge && !this.barge.isCapturing()) this.cancelBarge();
      if (this.wake && !this.wake.isCapturing()) this.cancelWake(snap.mode === 'off' || !snap.wakeAllowed || !available);
      return;
    }
    if (snap.mode === 'enrolling') return;

    if (host.turnRunning && snap.mode === 'handsfree'
      && ((this.recorder && snap.ui.phase === 'recording' && snap.ui.source === 'auto' && !snap.ui.heard)
        || (snap.ui.phase === 'opening' && snap.ui.source === 'auto'))) {
      this.discardHandsFreeCapture();
      return;
    }

    const latest = getVoiceSnapshot();
    if (!host.voiceSpeaking && !host.turnRunning) this.bargeSuppressed = false;
    const idleOrSoftNotice = latest.ui.phase === 'idle' || (latest.ui.phase === 'notice' && !latest.ui.error);
    const handsFree = latest.mode === 'handsfree' || latest.mode === 'standby';

    const wantWake = latest.mode === 'standby' && latest.wakeAllowed && !host.voiceSpeaking && !host.turnRunning
      && !host.disabled && idleOrSoftNotice && !this.recorder && !this.barge?.isCapturing() && wakeWordSupported();
    const wantBarge = !this.bargeSuppressed && handsFree && host.interrupt && (host.voiceSpeaking || host.turnRunning)
      && !host.disabled && idleOrSoftNotice && !this.recorder && !this.wake && bargeInSupported();

    if (!wantBarge && this.barge && !this.barge.isCapturing()) this.cancelBarge();
    if (!wantWake && this.wake && !this.wake.isCapturing()) {
      this.cancelWake((latest.mode !== 'standby' && latest.mode !== 'handsfree') || !latest.wakeAllowed || !available);
    }

    if (wantWake) {
      if (this.barge) this.cancelBarge();
      if (!this.wake) this.startWake();
      return;
    }
    if (wantBarge) {
      if (!this.barge) this.startBarge();
      return;
    }
    if (latest.mode === 'handsfree' && this.armed && !host.disabled && idleOrSoftNotice
      && !host.voiceSpeaking && !host.turnRunning && !this.recorder
      && !this.barge?.isCapturing() && !this.wake?.isCapturing()) {
      this.armed = false;
      void this.start(true);
    }
  }
}

export const voiceController = new VoiceController();
export const wakeSessionDiagnostics = () => voiceController.wakeDiagnostics();
export const voiceNoiseDiagnostics = () => voiceController.noiseDiagnostics();
