/* Local WebRTC loopback AEC and soft ducking for provider-voice read-aloud (ADR 0305).
 *
 * Chrome's WebRTC acoustic echo canceller (AEC3 + neural residual echo model) uses audio
 * arriving through an RTCPeerConnection track as its clean reference signal, whereas plain
 * HTMLAudioElement or AudioContext output can leak back into getUserMedia (Chromium #687574).
 * Routing the provider-voice audio element through an AudioContext GainNode into a local-only
 * RTCPeerConnection loopback (zero STUN/TURN, zero network) lets the browser cancel the
 * assistant's own voice from the microphone even on laptop speakers, while GainNode provides
 * smooth ducking during candidate speech detection.
 *
 * If WebRTC loopback is unavailable (e.g., restricted environments), playback stays routed
 * through GainNode -> AudioContext.destination so ducking and playback keep working. */

type AecGraph = {
  element: HTMLAudioElement;
  context: AudioContext;
  source: MediaElementAudioSourceNode;
  gain: GainNode;
  dest: MediaStreamAudioDestinationNode | null;
  pc1: RTCPeerConnection | null;
  pc2: RTCPeerConnection | null;
  sink: HTMLAudioElement | null;
  fallbackConnected: boolean;
  ready: Promise<void>;
};

const DUCK_GAIN = 0.15;
const FULL_GAIN = 1.0;

let graph: AecGraph | null = null;
let ducked = false;

async function connectLoopback(g: AecGraph): Promise<void> {
  if (typeof RTCPeerConnection === 'undefined' || !g.context.createMediaStreamDestination) {
    g.gain.connect(g.context.destination);
    g.fallbackConnected = true;
    return;
  }
  const dest = g.context.createMediaStreamDestination();
  g.dest = dest;
  g.gain.connect(dest);
  const track = dest.stream.getAudioTracks()[0];
  if (!track) {
    g.gain.connect(g.context.destination);
    g.fallbackConnected = true;
    return;
  }
  const pc1 = new RTCPeerConnection({iceServers: []});
  const pc2 = new RTCPeerConnection({iceServers: []});
  g.pc1 = pc1;
  g.pc2 = pc2;
  const sink = new Audio();
  sink.autoplay = true;
  g.sink = sink;
  const attachFallback = () => {
    if (g.fallbackConnected) return;
    g.fallbackConnected = true;
    try { g.gain.disconnect(dest); } catch { /* ignore */ }
    try { pc1.close(); pc2.close(); } catch { /* ignore */ }
    g.pc1 = g.pc2 = null;
    if (g.sink) { g.sink.pause(); g.sink.srcObject = null; g.sink = null; }
    try { g.gain.connect(g.context.destination); } catch { /* ignore */ }
  };
  try {
    const trackReady = new Promise<void>((resolve, reject) => {
      const timeout = window.setTimeout(() => reject(new Error('loopback timeout')), 1500);
      pc2.ontrack = event => {
        window.clearTimeout(timeout);
        const stream = event.streams[0] || new MediaStream([event.track]);
        sink.srcObject = stream;
        void sink.play().catch(() => undefined);
        resolve();
      };
    });
    pc1.onicecandidate = event => {
      if (event.candidate) void pc2.addIceCandidate(event.candidate).catch(() => undefined);
    };
    pc2.onicecandidate = event => {
      if (event.candidate) void pc1.addIceCandidate(event.candidate).catch(() => undefined);
    };
    pc1.addTrack(track, dest.stream);
    const offer = await pc1.createOffer();
    await pc1.setLocalDescription(offer);
    await pc2.setRemoteDescription(offer);
    const answer = await pc2.createAnswer();
    await pc2.setLocalDescription(answer);
    await pc1.setRemoteDescription(answer);
    await trackReady;
  } catch {
    attachFallback();
  }
}

/* Attach the local loopback AEC graph to the shared provider-voice audio element once.
 * Returns a promise that resolves when routing is ready (or falls back cleanly). */
export function ensureAecOutput(element: HTMLAudioElement): Promise<void> {
  if (typeof AudioContext === 'undefined') return Promise.resolve();
  if (graph && graph.element === element) {
    if (graph.context.state === 'suspended') void graph.context.resume().catch(() => undefined);
    if (graph.sink?.srcObject) void graph.sink.play().catch(() => undefined);
    return graph.ready;
  }
  teardownAecOutput();
  let context: AudioContext;
  let source: MediaElementAudioSourceNode;
  try {
    context = new AudioContext();
    source = context.createMediaElementSource(element);
  } catch {
    return Promise.resolve();
  }
  const gain = context.createGain();
  gain.gain.value = ducked ? DUCK_GAIN : FULL_GAIN;
  source.connect(gain);
  const created: AecGraph = {
    element, context, source, gain, dest: null, pc1: null, pc2: null, sink: null,
    fallbackConnected: false, ready: Promise.resolve(),
  };
  graph = created;
  if (context.state === 'suspended') void context.resume().catch(() => undefined);
  created.ready = connectLoopback(created);
  return created.ready;
}

/* Smoothly duck or restore provider-voice playback volume during candidate barge-in speech. */
export function setReadingDucked(on: boolean, immediate = false) {
  if (ducked === on && !immediate) return;
  ducked = on;
  if (!graph) return;
  const target = on ? DUCK_GAIN : FULL_GAIN;
  const now = graph.context.currentTime;
  try {
    graph.gain.gain.cancelScheduledValues(now);
    if (immediate) graph.gain.gain.setValueAtTime(target, now);
    else graph.gain.gain.setTargetAtTime(target, now, on ? 0.02 : 0.04);
  } catch {
    graph.gain.gain.value = target;
  }
}

/* Release the loopback peer connections and AudioContext (e.g., when leaving the page). */
export function teardownAecOutput() {
  ducked = false;
  if (!graph) return;
  const current = graph;
  graph = null;
  try { current.pc1?.close(); } catch { /* ignore */ }
  try { current.pc2?.close(); } catch { /* ignore */ }
  if (current.sink) {
    try { current.sink.pause(); current.sink.srcObject = null; } catch { /* ignore */ }
  }
  void current.context.close().catch(() => undefined);
}
