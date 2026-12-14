import {SAMPLE_RATE} from './types';

/** Compute root-mean-square amplitude of a PCM sample frame. */
export function computeRms(samples: Float32Array): number {
  let sum = 0;
  for (let i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
  return Math.sqrt(sum / Math.max(1, samples.length));
}

/** Encode mono 16 kHz Float32 PCM frames into a 16-bit linear PCM WAV ArrayBuffer capped at maxSamples. */
export function encodeWav(frames: Float32Array[], maxSamples: number): {buffer: ArrayBuffer; seconds: number} {
  let total = 0;
  for (const frame of frames) total += frame.length;
  const count = Math.min(total, Math.max(0, maxSamples));
  const dataBytes = count * 2;
  const buffer = new ArrayBuffer(44 + dataBytes);
  const view = new DataView(buffer);
  const writeAscii = (offset: number, text: string) => {
    for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i));
  };
  writeAscii(0, 'RIFF');
  view.setUint32(4, 36 + dataBytes, true);
  writeAscii(8, 'WAVE');
  writeAscii(12, 'fmt ');
  view.setUint32(16, 16, true); // PCM subchunk size
  view.setUint16(20, 1, true); // Linear PCM
  view.setUint16(22, 1, true); // Mono
  view.setUint32(24, SAMPLE_RATE, true);
  view.setUint32(28, SAMPLE_RATE * 2, true); // Byte rate
  view.setUint16(32, 2, true); // Block align
  view.setUint16(34, 16, true); // Bits per sample
  writeAscii(36, 'data');
  view.setUint32(40, dataBytes, true);
  let pos = 44;
  let written = 0;
  for (const frame of frames) {
    for (let i = 0; i < frame.length && written < count; i++, written++, pos += 2) {
      const clamped = Math.max(-1, Math.min(1, frame[i]));
      view.setInt16(pos, clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff, true);
    }
    if (written >= count) break;
  }
  return {buffer, seconds: count / SAMPLE_RATE};
}
