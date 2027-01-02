import type {Page} from '@playwright/test';
import {shell, script, turn} from './chat-shell';

export {test, expect, type Page} from '@playwright/test';
export {shell, script, turn};

export interface SpeechPost {
  type: string;
  seconds: number;
  body: number[];
}

export interface SpeechAnswer {
  status: number;
  body: unknown;
  gate?: Promise<void>;
}

/** Fake Web Speech API (`speechSynthesis` + `SpeechSynthesisUtterance`) with one cloud default and one local voice. */
export async function installFakeSpeechSynthesis(page: Page) {
  await page.addInitScript(() => {
    const w = window as any;
    const voices = [
      {name: 'Cloud US', lang: 'en-US', localService: false, default: true, voiceURI: 'cloud'},
      {name: 'Local GB', lang: 'en-GB', localService: true, default: false, voiceURI: 'local'},
    ];
    w.spoken = []; w.cancels = 0; w.utterances = []; w.voices = voices;
    const engine = {
      speaking: false, pending: false, getVoices: () => voices, addEventListener() {},
      cancel() { w.cancels++; w.spoken.push('|'); w.utterances = []; },
      speak(u: SpeechSynthesisUtterance) {
        w.utterances.push(u);
        w.spoken.push(u.text ? `${(u.voice as any)?.voiceURI}:${u.text}` : '(prime)');
      },
    };
    w.finish = () => { for (const u of w.utterances.splice(0)) u.onend?.(); };
    w.hide = (hidden: boolean) => {
      Object.defineProperty(document, 'hidden', {value: hidden, configurable: true});
      document.dispatchEvent(new Event('visibilitychange'));
    };
    Object.defineProperty(window, 'speechSynthesis', {value: engine});
    w.SpeechSynthesisUtterance = class {
      text: string; voice = null; lang = ''; rate = 1; onend = null; onerror = null;
      constructor(text: string) { this.text = text; }
    };
  });
}

/** Fake microphone, MediaRecorder, AudioContext, and speechSynthesis for dictation, /voice, barge-in, and wake standby. */
export async function installFakeDictationAudio(page: Page) {
  await page.addInitScript(() => {
    const w = window as any;
    w.micDenied = false; w.tracksStopped = 0; w.cancels = 0;
    w.spoken = [];
    const voices = [{name: 'Local GB', lang: 'en-GB', localService: true, default: true, voiceURI: 'local'}];
    Object.defineProperty(window, 'speechSynthesis', {
      value: {
        speaking: true, pending: false, getVoices: () => voices,
        addEventListener() {},
        speak(u: any) { if (u.text) { w.spoken.push(u.text); w.utterances.push(u); } },
        cancel() { w.cancels++; },
      },
    });
    w.utterances = []; w.level = 0; w.contexts = 0; w.audioOpen = 0; w.meterFails = false; w.hiddenPage = false; w.cueTones = [];
    Object.defineProperty(document, 'hidden', {configurable: true, get: () => w.hiddenPage});
    // With `gestureAudio`, a context works as in Safari: it starts or resumes only within a second of a key press or tap.
    w.gestureAt = -Infinity; w.gestureAudio = false;
    for (const name of ['keydown', 'pointerdown']) window.addEventListener(name, () => { w.gestureAt = Date.now(); }, true);
    const gesture = () => !w.gestureAudio || Date.now() - w.gestureAt < 1000;
    w.AudioContext = class {
      currentTime = 0; state = gesture() ? 'running' : 'suspended'; destination = {};
      mic = false;
      constructor() { if (w.meterFails) throw new Error('no audio'); w.audioOpen++; }
      resume() { if (!gesture()) return new Promise(() => undefined); this.state = 'running'; return Promise.resolve(); }
      createAnalyser() { return {fftSize: 32, getFloatTimeDomainData(samples: Float32Array) { samples.fill(w.level); }}; }
      createMediaStreamSource() { if (!this.mic) { this.mic = true; w.contexts++; } return {connect() {}}; }
      createOscillator() {
        let freq = 0;
        const osc: any = {
          type: 'sine', onended: null,
          frequency: {setValueAtTime(v: number) { freq = v; }},
          connect() {}, disconnect() {},
          start() { w.cueTones.push(freq); },
          stop() { window.setTimeout(() => osc.onended?.(), 150); },
        };
        return osc;
      }
      createGain() {
        return {
          gain: {setValueAtTime() {}, linearRampToValueAtTime() {}, exponentialRampToValueAtTime() {}},
          connect() {}, disconnect() {},
        };
      }
      close() { w.audioOpen--; if (this.mic) w.contexts--; return Promise.resolve(); }
    };
    w.SpeechSynthesisUtterance = class {
      text: string; voice = null; lang = ''; rate = 1; onend = null; onerror = null;
      constructor(text: string) { this.text = text; }
    };
    w.opened = 0; w.deferMic = false; w.pendingMic = []; w.lastTracks = [];
    const stream = () => {
      w.opened++;
      const tracks = [{onended: null as any, stop() { w.tracksStopped++; }}];
      w.lastTracks = tracks;
      return {getTracks: () => tracks};
    };
    Object.defineProperty(navigator, 'mediaDevices', {
      value: {
        getUserMedia: async () => {
          if (w.micDenied) throw new DOMException('denied', 'NotAllowedError');
          if (w.deferMic) return new Promise(resolve => w.pendingMic.push(() => resolve(stream())));
          return stream();
        },
      },
    });
    w.MediaRecorder = class {
      static isTypeSupported(type: string) { return type === 'audio/webm;codecs=opus'; }
      state = 'inactive'; mimeType: string; ondataavailable: any = null; onstop: any = null;
      constructor(_stream: unknown, options: {mimeType: string}) { this.mimeType = options.mimeType; }
      start() { if (w.recorderFails) throw new DOMException('busy', 'NotSupportedError'); this.state = 'recording'; }
      stop() {
        this.state = 'inactive';
        this.ondataavailable?.({data: new Blob([new Uint8Array([0x1a, 0x45, 0xdf, 0xa3, 1, 2, 3])], {type: this.mimeType})});
        this.onstop?.();
      }
    };
  });
}

/** Extend fake AudioContext with AudioWorkletNode + deterministic VAD Worker (returns valid 44-byte RIFF/WAVE). */
export async function installFakeVadWorker(page: Page) {
  await page.evaluate(() => {
    const w = window as any;
    w.vadMessages = []; w.workletPort = null; w.vadWorker = null;
    const BaseCtx = w.AudioContext;
    w.AudioContext = class extends BaseCtx {
      get audioWorklet() { return {addModule: async () => undefined}; }
      resume() { return Promise.resolve(); }
    };
    w.AudioWorkletNode = class {
      port: any = {onmessage: null as any, postMessage() {}};
      constructor() { w.workletPort = this.port; }
      disconnect() {}
    };
    w.Worker = class {
      onmessage: any = null; onerror: any = null;
      constructor() { w.vadWorker = this; }
      postMessage(msg: any) {
        w.vadMessages.push(msg.type);
        if (msg.type === 'init') queueMicrotask(() => this.onmessage?.({data: {type: 'ready', neural: true}}));
        else if (msg.type === 'capture-stop') {
          const buf = new ArrayBuffer(44 + 32000);
          const v = new DataView(buf);
          [0x52, 0x49, 0x46, 0x46].forEach((b, i) => v.setUint8(i, b));
          v.setUint32(4, 36 + 32000, true);
          [0x57, 0x41, 0x56, 0x45, 0x66, 0x6d, 0x74, 0x20].forEach((b, i) => v.setUint8(8 + i, b));
          queueMicrotask(() => this.onmessage?.({data: {type: 'wav', buffer: buf, seconds: 1.0}}));
        }
      }
      terminate() { w.vadMessages.push('terminate'); }
    };
  });
}

/** Upgrade the fake Worker to handle wake-init, wake-config, wake-enroll-extract, wake-check, and capture-preview. */
export async function installFakeWakeWorker(page: Page, {deferWorkerReady = false} = {}) {
  await page.evaluate(defer => {
    const w = window as any;
    w.hangWorkerInit = false; w.vadMessages = []; w.wakeInitCalls = []; w.initMeta = []; w.wakeInitMeta = [];
    w.wakeNextText = ''; w.previewNextText = ''; w.deferWorkerReady = defer; w.wakeFailOnce = false; w.deferWakeInit = false;
    const PrevWorker = w.Worker;
    w.Worker = class extends PrevWorker {
      postMessage(msg: any) {
        if (msg.type === 'init') {
          w.vadMessages.push('init');
          w.initMeta.push({baseUrl: msg.baseUrl, fileHashes: msg.fileHashes, preload: msg.preload});
          w.emitWorkerProgress = (loaded: number, total: number) => {
            this.onmessage?.({data: {type: 'load-progress', loaded, total}});
          };
          if (w.deferWorkerReady) {
            queueMicrotask(() => this.onmessage?.({data: {type: 'alive'}}));
            w.flushWorkerReady = () => {
              w.deferWorkerReady = false;
              this.onmessage?.({data: {type: 'ready', neural: true}});
            };
            return;
          }
        }
        if (msg.type === 'wake-init') {
          w.vadMessages.push('wake-init');
          w.wakeInitCalls.push({needOww: msg.needOww, needHeyDezk: msg.needHeyDezk, needAsr: msg.needAsr});
          w.wakeInitMeta.push({baseUrl: msg.baseUrl, fileHashes: msg.fileHashes});
          if (w.wakeFailOnce) {
            w.wakeFailOnce = false;
            queueMicrotask(() => this.onmessage?.({data: {
              type: 'wake-ready', ok: false, owwReady: false, heyDezkReady: false, asrReady: false,
            }}));
            return;
          }
          const reply = {
            data: {
              type: 'wake-ready', ok: true,
              owwReady: !!w.fakeOwwReady, heyDezkReady: !!w.fakeOwwReady, asrReady: true,
            },
          };
          if (w.deferWakeInit) {
            w.flushWakeInit = () => { w.deferWakeInit = false; this.onmessage?.(reply); };
          } else {
            queueMicrotask(() => this.onmessage?.(reply));
          }
          return;
        }
        if (msg.type === 'wake-config') {
          w.vadMessages.push(`wake-config:${msg.mode}:${Array.isArray(msg.templates) ? msg.templates.length : 0}`);
          return;
        }
        if (msg.type === 'wake-enroll-extract') {
          w.vadMessages.push('wake-enroll-extract');
          const tmpl = new Array(12 * 96).fill(0);
          tmpl[0] = 1;
          queueMicrotask(() => this.onmessage?.({data: {
            type: 'wake-enroll-result', sessionId: msg.sessionId, requestId: msg.requestId, ok: true, template: tmpl,
          }}));
          return;
        }
        if (msg.type === 'wake-check') {
          w.vadMessages.push('wake-check');
          const reply = {
            data: {
              type: 'wake-result', sessionId: msg.sessionId, requestId: msg.requestId, text: w.wakeNextText,
              ...(typeof w.wakeNextStartSeq === 'number' ? {startSeq: w.wakeNextStartSeq} : {}),
              ...(typeof w.wakeNextEndSeq === 'number' ? {checkedEndSeq: w.wakeNextEndSeq} : {}),
            },
          };
          if (w.deferWake) {
            w.flushWake = () => { w.deferWake = false; this.onmessage?.(reply); };
          } else {
            queueMicrotask(() => this.onmessage?.(reply));
          }
          return;
        }
        if (msg.type === 'local-stt-warmup') {
          w.vadMessages.push('local-stt-warmup');
          queueMicrotask(() => this.onmessage?.({data: {type: 'local-stt-ready', ready: true}}));
          return;
        }
        if (msg.type === 'local-stt-transcribe') {
          w.localSttCalls = w.localSttCalls || [];
          w.localSttCalls.push({requestId: msg.requestId, samples: msg.pcm?.length || 0, fileHashes: msg.fileHashes});
          w.vadMessages.push('local-stt-transcribe');
          queueMicrotask(() => this.onmessage?.({data: {
            type: 'local-stt-result',
            requestId: msg.requestId,
            text: w.localSttNextText || 'Local transcript',
          }}));
          return;
        }
        if (msg.type === 'capture-preview') {
          w.vadMessages.push(msg.forPause ? 'capture-preview:pause' : 'capture-preview');
          const reply = {
            data: {
              type: 'capture-preview-result', sessionId: msg.sessionId, requestId: msg.requestId,
              text: w.previewNextText, ...(w.previewNextResumed ? {resumed: true} : {}),
            },
          };
          if (w.deferPreview && msg.forPause) {
            w.flushPreview = () => { w.deferPreview = false; this.onmessage?.(reply); };
          } else {
            queueMicrotask(() => this.onmessage?.(reply));
          }
          return;
        }
        if (msg.type === 'wake-mode') w.vadMessages.push(`wake-mode:${msg.active}`);
        if (msg.type === 'wake-clear') w.vadMessages.push(typeof msg.upToSeq === 'number' ? `wake-clear:${msg.upToSeq}` : 'wake-clear');
        if (msg.type === 'capture-start') {
          w.vadMessages.push(`capture-start:${msg.useWakeFrames ? 'wake' : 'fresh'}${typeof msg.afterSeq === 'number' ? `:after${msg.afterSeq}` : ''}`);
        }
        super.postMessage(msg);
      }
    };
  }, deferWorkerReady);
}

/** Install a fake WebSocket on /chat/speech/stream and turn streaming dictation on. */
export async function installFakeStreamingStt(page: Page) {
  await page.evaluate(() => {
    const w = window as any;
    w.streamSockets = []; w.streamSentBinary = 0; w.streamSentText = []; w.streamHoldReady = false;
    w.WebSocket = class {
      static OPEN = 1;
      readyState = 1; binaryType = 'arraybuffer';
      url: string; onmessage: any = null; onerror: any = null; onclose: any = null;
      constructor(url: string) {
        this.url = url;
        w.streamSockets.push(this);
        if (!w.streamHoldReady) {
          queueMicrotask(() => this.onmessage?.({data: JSON.stringify({type: 'ready'})}));
        }
      }
      send(data: any) {
        if (data instanceof ArrayBuffer) { w.streamSentBinary += data.byteLength; return; }
        w.streamSentText.push(String(data));
        const parsed = JSON.parse(String(data));
        if (parsed.type === 'commit' && w.streamCommitSegments) {
          const segments = w.streamCommitSegments.slice();
          queueMicrotask(() => {
            this.onmessage?.({data: JSON.stringify({type: 'completed', item_id: 's1', text: segments[0]})});
            this.onmessage?.({data: JSON.stringify({type: 'committed', item_id: 's2'})});
            this.onmessage?.({data: JSON.stringify({type: 'commit_synced'})});
            this.onmessage?.({data: JSON.stringify({type: 'completed', item_id: 's2', text: segments[1]})});
          });
        }
      }
      close() { this.readyState = 3; this.onclose?.(); }
    };
    w.PlatformChatView.setStreamingDictation(true);
  });
}

/** Mount the chat shell + composer + transcription route and return convenient handles. */
export async function setupDictationShell(page: Page, {enableDictation = true, readAloud = false, installClock = false} = {}) {
  await installFakeDictationAudio(page);
  await shell(page);
  await page.addStyleTag({content: script('appearance.css')});
  const posts: SpeechPost[] = [];
  const answers: SpeechAnswer[] = [];
  await page.route('**/api/speech/transcribe', async route => {
    const request = route.request();
    posts.push({
      type: request.headers()['content-type'],
      seconds: Number(request.headers()['x-clip-seconds']),
      body: [...(request.postDataBuffer() || [])].slice(0, 4),
    });
    const answer = answers.shift()!;
    await answer.gate;
    await route.fulfill({status: answer.status, contentType: 'application/json', body: JSON.stringify(answer.body)});
  });
  await page.evaluate(({enableDictation, readAloud}) => {
    const w = window as any; w.sent = []; w.spoken = []; w.stopCalls = 0; w.warmups = 0;
    w.composer = w.PlatformChatView.mountComposer(document.querySelector('#chat-form'), {
      submit: async (text: string, _files?: File[], spoken?: boolean) => {
        w.sent.push(text); w.spoken.push(spoken === true); return true;
      },
      create: async () => {}, error: () => {},
      warmup: () => { w.warmups++; },
      stop: async () => { w.stopCalls++; },
      typed: (text: string, spoken: boolean) => { w.typed = [text, spoken]; },
    });
    w.composer.setAvailability({disabled: false, canCreate: true});
    if (enableDictation) w.PlatformChatView.setDictation(true);
    if (readAloud) {
      localStorage.setItem('dezk.read-aloud.member-1', JSON.stringify({auto: false, interrupt: false}));
      w.PlatformChatView.setReadAloudCompany('local_and_online', 'member-1');
      w.view = w.PlatformChatView.mount(document.querySelector('#chat-history'), {
        actions: {retry: () => {}, queue: async () => {}, cancel: async () => {}, feedback: async () => {}},
        loadOlder: async () => {},
      });
    }
  }, {enableDictation, readAloud});
  if (installClock) await page.clock.install();
  return {
    posts,
    answers,
    mic: page.locator('#dictate'),
    input: page.getByRole('textbox', {name: 'Message', exact: true}),
    status: page.locator('#dictation-status'),
    toast: page.locator('#app-toast-stack .app-toast-error'),
    cmdNotice: page.locator('.chat-command-notice:not(.composer-dictation)'),
  };
}
