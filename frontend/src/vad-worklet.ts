/* Zero-dependency AudioWorkletProcessor for voice barge-in (ADR 0305).
 *
 * Captures mono microphone audio at the hardware sample rate, resamples to 16 kHz via
 * linear interpolation, and transfers exact 512-sample (32 ms) Float32 frames to the main
 * thread for Silero VAD inference and pre-roll capture. */

const TARGET_RATE = 16000;
const FRAME_SIZE = 512;

// AudioWorkletGlobalScope declarations (kept local so standard DOM tsconfig stays clean).
declare const sampleRate: number;
declare class AudioWorkletProcessor {
  readonly port: MessagePort;
  process(inputs: Float32Array[][], outputs: Float32Array[][], parameters: Record<string, Float32Array>): boolean;
}
declare function registerProcessor(name: string, processorCtor: new () => AudioWorkletProcessor): void;

class DezkVadCaptureProcessor extends AudioWorkletProcessor {
  private active = true;
  private out = new Float32Array(FRAME_SIZE);
  private offset = 0;
  private phase = 0;
  private prev = 0;
  private boxSum = 0;

  constructor() {
    super();
    this.port.onmessage = (event: MessageEvent) => {
      if (event.data && event.data.type === 'stop') this.active = false;
    };
  }

  private pushSample(value: number) {
    this.out[this.offset++] = value;
    if (this.offset === FRAME_SIZE) {
      const frame = this.out;
      this.out = new Float32Array(FRAME_SIZE);
      this.offset = 0;
      this.port.postMessage(frame, [frame.buffer]);
    }
  }

  process(inputs: Float32Array[][]): boolean {
    if (!this.active) return false;
    const channel = inputs[0]?.[0];
    if (!channel || channel.length === 0) return true;
    const inputRate = typeof sampleRate === 'number' && sampleRate > 0 ? sampleRate : TARGET_RATE;
    if (inputRate === TARGET_RATE) {
      for (let i = 0; i < channel.length; i++) this.pushSample(channel[i]);
      this.prev = channel[channel.length - 1];
      return true;
    }
    const ratio = inputRate / TARGET_RATE;
    if (ratio > 1) {
      // Boxcar average across each decimation window, carrying partial window state across
      // render-quantum boundaries to suppress aliasing into 16 kHz without block-edge artifacts.
      for (let i = 0; i < channel.length; i++) {
        const x = channel[i];
        if (this.phase + 1 < ratio) {
          this.boxSum += x;
          this.phase += 1;
        } else {
          const take = Math.max(0, Math.min(1, ratio - this.phase));
          this.pushSample((this.boxSum + x * take) / ratio);
          const rem = 1 - take;
          this.boxSum = x * rem;
          this.phase = rem;
        }
      }
    } else {
      let pos = this.phase;
      while (pos < channel.length) {
        const idx = Math.floor(pos);
        const frac = pos - idx;
        const a = idx < 0 ? this.prev : channel[idx];
        const b = idx + 1 < channel.length ? channel[idx + 1] : a;
        this.pushSample(a + (b - a) * frac);
        pos += ratio;
      }
      this.phase = pos - channel.length;
    }
    this.prev = channel[channel.length - 1];
    return true;
  }
}

registerProcessor('dezk-vad-capture', DezkVadCaptureProcessor);
