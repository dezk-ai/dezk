/* Decode recorded browser audio blobs into 16 kHz mono Float32 PCM for local TinyASR transcription. */
import {transcribeWithLocalStt} from '../vad-worker-client';

const TARGET_SAMPLE_RATE = 16000;

/* Fast path for 16 kHz mono 16-bit PCM WAV (emitted by vad-worker during wake/barge-in). */
function tryDecodePcm16Wav(buffer: ArrayBuffer): Float32Array | null {
  if (buffer.byteLength < 44) return null;
  const view = new DataView(buffer);
  const tag = (off: number) => String.fromCharCode(
    view.getUint8(off), view.getUint8(off + 1), view.getUint8(off + 2), view.getUint8(off + 3),
  );
  if (tag(0) !== 'RIFF' || tag(8) !== 'WAVE') return null;
  let audioFormat = 0;
  let channels = 0;
  let sampleRate = 0;
  let bitsPerSample = 0;
  let dataOffset = -1;
  let dataLength = 0;
  let off = 12;
  while (off + 8 <= view.byteLength) {
    const id = tag(off);
    const size = view.getUint32(off + 4, true);
    const body = off + 8;
    if (body + size > view.byteLength) break;
    if (id === 'fmt ' && size >= 16) {
      audioFormat = view.getUint16(body, true);
      channels = view.getUint16(body + 2, true);
      sampleRate = view.getUint32(body + 4, true);
      bitsPerSample = view.getUint16(body + 14, true);
    } else if (id === 'data') {
      dataOffset = body;
      dataLength = size;
      break;
    }
    off = body + size + (size % 2);
  }
  if (audioFormat !== 1 || channels !== 1 || sampleRate !== TARGET_SAMPLE_RATE || bitsPerSample !== 16 || dataOffset < 0) {
    return null;
  }
  const sampleCount = Math.floor(dataLength / 2);
  const pcm = new Float32Array(sampleCount);
  for (let i = 0; i < sampleCount; i++) {
    pcm[i] = view.getInt16(dataOffset + i * 2, true) / 32768;
  }
  return pcm;
}

/** Decode any browser-recorded audio Blob (WebM, MP4, or WAV) to 16 kHz mono Float32 PCM. */
export async function decodeBlobTo16kPcm(blob: Blob): Promise<Float32Array> {
  const bytes = await blob.arrayBuffer();
  const fastWav = tryDecodePcm16Wav(bytes);
  if (fastWav) return fastWav;
  const AudioCtx = window.AudioContext || (window as unknown as {webkitAudioContext?: typeof AudioContext}).webkitAudioContext;
  if (!AudioCtx) throw new Error('This browser cannot decode recordings locally. Ask your administrator to configure a speech provider.');
  const ctx = new AudioCtx();
  let decoded: AudioBuffer;
  try {
    decoded = await ctx.decodeAudioData(bytes);
  } finally {
    try { await ctx.close(); } catch { /* ignore */ }
  }
  const len = decoded.length;
  const mono = new Float32Array(len);
  for (let ch = 0; ch < decoded.numberOfChannels; ch++) {
    const channel = decoded.getChannelData(ch);
    for (let i = 0; i < len; i++) mono[i] += channel[i];
  }
  if (decoded.numberOfChannels > 1) {
    for (let i = 0; i < len; i++) mono[i] /= decoded.numberOfChannels;
  }
  if (decoded.sampleRate === TARGET_SAMPLE_RATE) return mono;
  const targetLen = Math.max(1, Math.round((len / decoded.sampleRate) * TARGET_SAMPLE_RATE));
  const offline = new OfflineAudioContext(1, targetLen, TARGET_SAMPLE_RATE);
  const sourceBuf = offline.createBuffer(1, len, decoded.sampleRate);
  sourceBuf.copyToChannel(mono, 0);
  const source = offline.createBufferSource();
  source.buffer = sourceBuf;
  source.connect(offline.destination);
  source.start(0);
  const rendered = await offline.startRendering();
  return new Float32Array(rendered.getChannelData(0));
}

/** Transcribe a recorded Blob locally in the browser using the lazy TinyASR WebAssembly worker. */
export async function transcribeClipLocally(blob: Blob): Promise<string> {
  const pcm = await decodeBlobTo16kPcm(blob);
  if (pcm.length < 1600) return '';
  return await transcribeWithLocalStt(pcm);
}
