/* Closed, bounded browser voice diagnostic snapshot for the read-only `voice.status` host tool (ADR 0305).
 * Never includes audio, transcripts, `lastHeard`, wake phrase text, API keys, or URLs. */
import {
  autoRead, interruptsReading, noSpeechSeconds, noiseFilterLevel, offeredVoices, pauseSeconds,
  providerVoice, readAloudOffered, readRate, sendDelaySeconds, sendsDictation, wakePhrase,
} from '../read-aloud/store';
import {streamingDictationEnabled} from '../speech-stream';
import {bargeInSupported, isLocalSttLoaded, isVadWorkerActive} from '../vad-worker-client';
import {wakeWordSupported} from '../voice-wake';
import {wakeTemplateCount} from '../wake-templates';
import {supportsRelaxedSimd} from '../wasm-simd';
import {voiceNoiseDiagnostics, wakeSessionDiagnostics} from './controller';
import {getMicAudioSnapshot} from './mic-level';
import {dictationSupported, getVoiceSnapshot, voiceGateOpenThreshold, voiceModeSupported} from './store';

export type VoiceStatusSnapshot = {
  dictation: {enabled: boolean; engine: 'off' | 'local' | 'provider'; streaming: boolean};
  mode: 'off' | 'handsfree' | 'standby' | 'enrolling';
  phase: 'idle' | 'opening' | 'recording' | 'sending' | 'pending' | 'notice';
  browser: {
    dictation_supported: boolean;
    voice_mode_supported: boolean;
    barge_in_supported: boolean;
    wake_supported: boolean;
    wasm_relaxed_simd: boolean;
    worker_active: boolean;
    local_stt_ready: boolean;
  };
  read_aloud: {
    offered: boolean;
    source: 'off' | 'browser' | 'company';
    auto_read: boolean;
    rate: number;
    browser_voice_count: number;
  };
  wake: {
    allowed: boolean;
    active: boolean;
    engine: 'none' | 'hey_dezk' | 'custom' | 'asr';
    trained_samples: number;
    audio_state: 'none' | 'running' | 'suspended' | 'closed';
    frames: number;
    max_prob: number;
    last_score: number;
    loading: boolean;
    suspended: boolean;
  };
  noise: {
    filter: 'quiet' | 'normal' | 'noisy';
    ambient_floor: number;
    trigger: number;
    mic_state: 'quiet' | 'noise' | 'speech';
    echo_cancellation: boolean | null;
    noise_suppression: boolean | null;
    auto_gain: boolean | null;
  };
  preferences: {
    interrupt: boolean;
    auto_send: boolean;
    send_delay_s: number;
    pause_s: number;
    idle_timeout_s: number;
  };
  last_error: string;
};

const MAX_ERROR_CHARS = 200;

function clampFloat(value: number, low: number, high: number): number {
  if (!Number.isFinite(value)) return low;
  return Math.round(Math.min(high, Math.max(low, value)) * 10000) / 10000;
}

function clampInt(value: number, low: number, high: number): number {
  if (!Number.isFinite(value)) return low;
  return Math.min(high, Math.max(low, Math.trunc(value)));
}

function normalizeAudioState(raw: string | undefined): 'none' | 'running' | 'suspended' | 'closed' {
  if (raw === 'running' || raw === 'suspended' || raw === 'closed') return raw;
  return 'none';
}

function normalizeError(raw: string | undefined): string {
  return typeof raw === 'string' ? raw.trim().slice(0, MAX_ERROR_CHARS) : '';
}

/** Collect a closed, ephemeral browser voice diagnostic snapshot for `/chat/api/submit`. */
export function collectVoiceStatus(): VoiceStatusSnapshot | undefined {
  try {
    const snap = getVoiceSnapshot();
    const wakeDiag = snap.mode === 'standby' ? wakeSessionDiagnostics() : null;
    const noiseDiag = voiceNoiseDiagnostics();
    const filter = noiseFilterLevel();
    const floor = clampFloat(noiseDiag.ambientFloor, 0, 1);
    const trigger = clampFloat(voiceGateOpenThreshold(floor, filter), 0, 1);
    const proc = wakeDiag?.micSettings ?? noiseDiag.micProcessing;
    const offered = readAloudOffered();
    const source: 'off' | 'browser' | 'company' = !offered ? 'off' : (providerVoice() ? 'company' : 'browser');
    const engine: 'off' | 'local' | 'provider' = !snap.enabled
      ? 'off'
      : (snap.engine === 'local' ? 'local' : 'provider');
    const wakeEngine: 'none' | 'hey_dezk' | 'custom' | 'asr' = wakeDiag?.engine === 'hey_dezk'
      || wakeDiag?.engine === 'custom'
      || wakeDiag?.engine === 'asr'
      ? wakeDiag.engine
      : 'none';
    const micState = getMicAudioSnapshot().state;
    const normalizedMic: 'quiet' | 'noise' | 'speech' = micState === 'noise' || micState === 'speech' ? micState : 'quiet';
    const error = normalizeError(snap.lastError || wakeDiag?.lastError || (snap.ui.phase === 'notice' && snap.ui.error ? snap.ui.text : ''));
    const trained = snap.enabled && snap.wakeAllowed ? clampInt(wakeTemplateCount(wakePhrase()), 0, 100) : 0;
    const browserVoices = offeredVoices();
    return {
      dictation: {
        enabled: snap.enabled,
        engine,
        streaming: streamingDictationEnabled(),
      },
      mode: snap.mode,
      phase: snap.ui.phase,
      browser: {
        dictation_supported: dictationSupported(),
        voice_mode_supported: voiceModeSupported(),
        barge_in_supported: bargeInSupported(),
        wake_supported: wakeWordSupported(),
        wasm_relaxed_simd: supportsRelaxedSimd(),
        worker_active: isVadWorkerActive(),
        local_stt_ready: isLocalSttLoaded(),
      },
      read_aloud: {
        offered,
        source,
        auto_read: autoRead(),
        rate: clampFloat(readRate(), 0.25, 4),
        browser_voice_count: clampInt(browserVoices.length, 0, 500),
      },
      wake: {
        allowed: snap.wakeAllowed,
        active: snap.mode === 'standby',
        engine: wakeEngine,
        trained_samples: trained,
        audio_state: normalizeAudioState(wakeDiag?.audioState),
        frames: clampInt(wakeDiag?.frames ?? 0, 0, 100_000_000),
        max_prob: clampFloat(wakeDiag?.maxProb ?? 0, 0, 1),
        last_score: clampFloat(wakeDiag?.lastScore ?? 0, 0, 1),
        loading: snap.wake.loading,
        suspended: snap.wake.suspended,
      },
      noise: {
        filter,
        ambient_floor: floor,
        trigger,
        mic_state: normalizedMic,
        echo_cancellation: typeof proc?.echoCancellation === 'boolean' ? proc.echoCancellation : null,
        noise_suppression: typeof proc?.noiseSuppression === 'boolean' ? proc.noiseSuppression : null,
        auto_gain: typeof proc?.autoGainControl === 'boolean' ? proc.autoGainControl : null,
      },
      preferences: {
        interrupt: interruptsReading(),
        auto_send: sendsDictation(),
        send_delay_s: clampInt(sendDelaySeconds(), 0, 300),
        pause_s: clampFloat(pauseSeconds(), 0.1, 60),
        idle_timeout_s: clampInt(noSpeechSeconds(), 1, 3600),
      },
      last_error: error,
    };
  } catch {
    return undefined;
  }
}
