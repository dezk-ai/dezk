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
  /** Bumped by each teardown: a loopback still negotiating for an older round stops and closes its resources. */
  round: number;
  /** The loopback was released by teardownAecOutput; playback runs through GainNode -> destination. */
  released: boolean;
};

const DUCK_GAIN = 0.15;
const FULL_GAIN = 1.0;

let graph: AecGraph | null = null;
let ducked = false;

/* Close the loopback of a graph and route its playback straight to the speakers. */
function releaseLoopback(g: AecGraph) {
  try { g.pc1?.close(); } catch { /* ignore */ }
  try { g.pc2?.close(); } catch { /* ignore */ }
  g.pc1 = g.pc2 = null;
  if (g.sink) {
    try { g.sink.pause(); g.sink.srcObject = null; } catch { /* ignore */ }
    g.sink = null;
  }
  if (g.dest) {
    try { g.gain.disconnect(g.dest); } catch { /* ignore */ }
    g.dest = null;
  }
  if (!g.fallbackConnected) {
    g.fallbackConnected = true;
    try { g.gain.connect(g.context.destination); } catch { /* ignore */ }
  }
}

async function connectLoopback(g: AecGraph): Promise<void> {
  const round = g.round;
  if (typeof RTCPeerConnection === 'undefined' || !g.context.createMediaStreamDestination) {
    if (!g.fallbackConnected) { g.gain.connect(g.context.destination); g.fallbackConnected = true; }
    return;
  }
  // A graph reused after teardown plays straight to the speakers: the loopback takes that output over.
  if (g.fallbackConnected) {
    try { g.gain.disconnect(g.context.destination); } catch { /* ignore */ }
    g.fallbackConnected = false;
  }
  const dest = g.context.createMediaStreamDestination();
  g.dest = dest;
  g.gain.connect(dest);
  const track = dest.stream.getAudioTracks()[0];
  if (!track) {
    releaseLoopback(g);
    return;
  }
  const pc1 = new RTCPeerConnection({iceServers: []});
  const pc2 = new RTCPeerConnection({iceServers: []});
  g.pc1 = pc1;
  g.pc2 = pc2;
  const sink = new Audio();
  sink.autoplay = true;
  g.sink = sink;
  // A teardown during negotiation: this round's connections and sink close, and the graph is left as teardown set it.
  const stale = () => graph !== g || g.round !== round;
  const abandon = () => {
    try { pc1.close(); pc2.close(); } catch { /* ignore */ }
    try { sink.pause(); sink.srcObject = null; } catch { /* ignore */ }
  };
  const attachFallback = () => {
    if (stale()) { abandon(); return; }
    releaseLoopback(g);
  };
  let timeout = 0;
  try {
    const trackReady = new Promise<void>((resolve, reject) => {
      timeout = window.setTimeout(() => reject(new Error('loopback timeout')), 1500);
      let playing = false, connected = false;
      const settle = () => {
        if (!playing || !connected) return;
        window.clearTimeout(timeout);
        timeout = 0;
        resolve();
      };
      pc2.ontrack = event => {
        const stream = event.streams[0] || new MediaStream([event.track]);
        sink.srcObject = stream;
        void sink.play().then(
          () => { playing = true; settle(); },
          () => { window.clearTimeout(timeout); timeout = 0; reject(new Error('loopback play blocked')); },
        );
      };
      // The track arrives before ICE connects: playback counts as routed only once the loopback is connected.
      pc2.oniceconnectionstatechange = () => {
        const ice = pc2.iceConnectionState;
        if (ice === 'connected' || ice === 'completed') { connected = true; settle(); }
        else if (ice === 'failed' || ice === 'closed') {
          window.clearTimeout(timeout);
          timeout = 0;
          reject(new Error('loopback ' + ice));
        }
      };
    });
    // A round abandoned before it awaits this promise leaves no unhandled rejection.
    trackReady.catch(() => undefined);
    // A loopback that fails after it connected also falls back, so playback never goes silent.
    pc2.onconnectionstatechange = () => {
      if (pc2.connectionState === 'failed') attachFallback();
    };
    pc1.onicecandidate = event => {
      if (event.candidate) void pc2.addIceCandidate(event.candidate).catch(() => undefined);
    };
    pc2.onicecandidate = event => {
      if (event.candidate) void pc1.addIceCandidate(event.candidate).catch(() => undefined);
    };
    pc1.addTrack(track, dest.stream);
    const offer = await pc1.createOffer();
    if (stale()) { abandon(); return; }
    await pc1.setLocalDescription(offer);
    if (stale()) { abandon(); return; }
    await pc2.setRemoteDescription(offer);
    if (stale()) { abandon(); return; }
    const answer = await pc2.createAnswer();
    if (stale()) { abandon(); return; }
    await pc2.setLocalDescription(answer);
    if (stale()) { abandon(); return; }
    await pc1.setRemoteDescription(answer);
    if (stale()) { abandon(); return; }
    await trackReady;
    if (stale()) abandon();
  } catch {
    attachFallback();
  } finally {
    if (timeout) window.clearTimeout(timeout);
  }
}

/* Attach the local loopback AEC graph to the shared provider-voice audio element once.
 * Returns a promise that resolves when routing is ready (or falls back cleanly). */
export function ensureAecOutput(element: HTMLAudioElement): Promise<void> {
  if (typeof AudioContext === 'undefined') return Promise.resolve();
  if (graph && graph.element === element) {
    if (graph.context.state === 'suspended') void graph.context.resume().catch(() => undefined);
    if (graph.released) {
      // The element stays bound to this graph's source node for life: reconnect the loopback, not a new graph.
      graph.released = false;
      graph.ready = connectLoopback(graph);
      return graph.ready;
    }
    if (graph.sink?.srcObject) {
      const current = graph;
      void current.sink?.play().catch(() => { if (graph === current) releaseLoopback(current); });
    }
    return graph.ready;
  }
  if (graph) {
    // Another element: the old one is no longer played, so its graph and AudioContext close.
    const old = graph;
    graph = null;
    old.round++;
    releaseLoopback(old);
    void old.context.close().catch(() => undefined);
  }
  let context: AudioContext | null = null;
  let source: MediaElementAudioSourceNode;
  try {
    context = new AudioContext();
    source = context.createMediaElementSource(element);
  } catch {
    void context?.close().catch(() => undefined);
    return Promise.resolve();
  }
  const gain = context.createGain();
  gain.gain.value = ducked ? DUCK_GAIN : FULL_GAIN;
  source.connect(gain);
  const created: AecGraph = {
    element, context, source, gain, dest: null, pc1: null, pc2: null, sink: null,
    fallbackConnected: false, ready: Promise.resolve(), round: 0, released: false,
  };
  graph = created;
  if (context.state === 'suspended') void context.resume().catch(() => undefined);
  created.ready = connectLoopback(created);
  return created.ready;
}

/* Resume an already-attached AudioContext/loopback sink when playback runs with barge-in off. */
export function resumeAecOutput(element: HTMLAudioElement) {
  if (!graph || graph.element !== element) return;
  const current = graph;
  if (current.context.state === 'suspended') void current.context.resume().catch(() => undefined);
  if (current.sink?.srcObject) {
    void current.sink.play().catch(() => { if (graph === current) releaseLoopback(current); });
  }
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

/* Release the loopback peer connections (e.g., when the composer unmounts). The AudioContext stays open: the
 * shared read-aloud element can be bound to one MediaElementAudioSourceNode only, so closing its context would
 * silence it for good. Playback goes straight to the speakers until ensureAecOutput reconnects the loopback. */
export function teardownAecOutput() {
  ducked = false;
  if (!graph) return;
  graph.round++;
  graph.released = true;
  releaseLoopback(graph);
  graph.ready = Promise.resolve();
  try { graph.gain.gain.cancelScheduledValues(graph.context.currentTime); } catch { /* ignore */ }
  graph.gain.gain.value = FULL_GAIN;
}
