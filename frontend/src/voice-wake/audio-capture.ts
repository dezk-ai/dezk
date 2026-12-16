import {attachAudioResume, vadWorkletUrl} from '../vad-worker-client';
import type {WakeMicSettings} from './types';

const WORKLET_LOAD_TIMEOUT_MS = 15000;

export type WakeAudioOpenResult = 'ok' | 'closed' | 'mic-denied' | 'audio-failed';

export type WakeAudioPipeline = {
  open(params: {
    isClosed: () => boolean;
    onTrackEnded: () => void;
    onAudioState?: (suspended: boolean) => void;
  }): Promise<WakeAudioOpenResult>;
  setFrameHandler(onFrame: (frame: Float32Array) => void): void;
  audioState(): string;
  micSettings(): WakeMicSettings | null;
  release(): void;
};

export function createWakeAudioPipeline(): WakeAudioPipeline {
  let stream: MediaStream | null = null;
  let context: AudioContext | null = null;
  let sourceNode: MediaStreamAudioSourceNode | null = null;
  let silentGain: GainNode | null = null;
  let worklet: AudioWorkletNode | null = null;
  let detachResume: (() => void) | null = null;

  const release = () => {
    if (detachResume) { detachResume(); detachResume = null; }
    if (worklet) {
      try {
        worklet.port.postMessage({type: 'stop'});
        worklet.port.onmessage = null;
        worklet.disconnect();
      } catch { /* ignore */ }
      worklet = null;
    }
    if (sourceNode) {
      try { sourceNode.disconnect(); } catch { /* ignore */ }
      sourceNode = null;
    }
    if (silentGain) {
      try { silentGain.disconnect(); } catch { /* ignore */ }
      silentGain = null;
    }
    if (stream) {
      stream.getTracks().forEach(track => { track.onended = null; track.stop(); });
      stream = null;
    }
    if (context) {
      void context.close().catch(() => undefined);
      context = null;
    }
  };

  const open: WakeAudioPipeline['open'] = async ({isClosed, onTrackEnded, onAudioState}) => {
    let mediaStream: MediaStream;
    try {
      // Keep echoCancellation on so speaker playback does not false-wake, but disable noiseSuppression
      // because WebRTC NS attenuates the unvoiced /h/ onset in "Hey", turning "Hey Dezk" into "A desk".
      mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: {echoCancellation: true, noiseSuppression: false, autoGainControl: true},
      });
    } catch {
      return 'mic-denied';
    }
    if (isClosed()) {
      mediaStream.getTracks().forEach(t => t.stop());
      return 'closed';
    }
    stream = mediaStream;
    for (const track of mediaStream.getTracks()) {
      track.onended = () => {
        if (!isClosed()) onTrackEnded();
      };
    }
    try {
      const audioCtx = new AudioContext();
      context = audioCtx;
      detachResume = attachAudioResume(
        audioCtx,
        onAudioState
          ? suspended => { if (!isClosed()) onAudioState(suspended); }
          : undefined,
      );
      let workletTimer = 0;
      try {
        await Promise.race([
          audioCtx.audioWorklet.addModule(vadWorkletUrl()),
          new Promise<never>((_, reject) => {
            workletTimer = window.setTimeout(() => reject(new Error('AudioWorklet load timeout')), WORKLET_LOAD_TIMEOUT_MS);
          }),
        ]);
      } finally {
        if (workletTimer) window.clearTimeout(workletTimer);
      }
      if (isClosed()) {
        release();
        return 'closed';
      }
      const node = new AudioWorkletNode(audioCtx, 'dezk-vad-capture', {
        numberOfInputs: 1,
        numberOfOutputs: 1,
        outputChannelCount: [1],
      });
      worklet = node;
      const source = audioCtx.createMediaStreamSource(mediaStream);
      sourceNode = source;
      source.connect(node);
      if (typeof node.connect === 'function' && typeof audioCtx.createGain === 'function' && audioCtx.destination) {
        const gain = audioCtx.createGain();
        if (gain.gain) gain.gain.value = 0;
        node.connect(gain);
        gain.connect(audioCtx.destination);
        silentGain = gain;
      }
    } catch {
      release();
      return 'audio-failed';
    }
    return 'ok';
  };

  const setFrameHandler = (onFrame: (frame: Float32Array) => void) => {
    if (!worklet) return;
    worklet.port.onmessage = (event: MessageEvent<Float32Array>) => {
      const frame = event.data;
      if (frame instanceof Float32Array && frame.length > 0) {
        onFrame(frame);
      }
    };
  };

  const micSettings = (): WakeMicSettings | null => {
    try {
      const track = stream?.getAudioTracks?.()?.[0];
      if (!track || typeof track.getSettings !== 'function') return null;
      const raw = track.getSettings() as Record<string, unknown>;
      if (!raw || typeof raw !== 'object') return null;
      const out: WakeMicSettings = {};
      let found = false;
      for (const key of ['noiseSuppression', 'echoCancellation', 'autoGainControl'] as const) {
        if (typeof raw[key] === 'boolean') {
          out[key] = raw[key] as boolean;
          found = true;
        }
      }
      return found ? out : null;
    } catch {
      return null;
    }
  };

  return {
    open,
    setFrameHandler,
    audioState: () => context?.state || 'none',
    micSettings,
    release,
  };
}
