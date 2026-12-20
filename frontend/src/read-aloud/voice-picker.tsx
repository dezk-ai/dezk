/* Browser voice picker, speed slider, and voice test button for Read-Aloud settings. */
import {useEffect, useLayoutEffect, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import {stopReading} from './engine';
import {preferences, RATES, synth} from './store';

const langNames = typeof Intl !== 'undefined' && 'DisplayNames' in Intl
  ? new Intl.DisplayNames(['en'], {type: 'language'})
  : null;

function voiceLangLabel(lang: string) {
  if (!lang) return '';
  try { return langNames?.of(lang.split('-')[0]) || ''; } catch { return ''; }
}

type RankedVoice = {item: SpeechSynthesisVoice; matched: boolean};

function rankVoices(voices: SpeechSynthesisVoice[], query: string): RankedVoice[] {
  const q = query.trim().toLowerCase();
  if (!q) return voices.map(item => ({item, matched: true}));
  const score = (item: SpeechSynthesisVoice) => {
    const name = item.name.toLowerCase();
    const lang = item.lang.toLowerCase();
    const langWord = voiceLangLabel(item.lang).toLowerCase();
    if (name.startsWith(q)) return 4;
    if (name.includes(' ' + q) || langWord.startsWith(q)) return 3;
    if (name.includes(q) || langWord.includes(q)) return 2;
    if (lang.includes(q)) return 1;
    return 0;
  };
  return voices
    .map((item, index) => ({item, index, s: score(item)}))
    .sort((a, b) => b.s - a.s || a.index - b.index)
    .map(({item, s}) => ({item, matched: s > 0}));
}

function VoicePickerRow({entry, idx, selectedUri, previewing, onHover, onPreview, onChoose, rowRef}: {
  entry: RankedVoice;
  idx: number;
  selectedUri: string;
  previewing: string | null;
  onHover: (idx: number) => void;
  onPreview: (voice: SpeechSynthesisVoice) => void;
  onChoose: (uri: string) => void;
  rowRef: (el: HTMLDivElement | null) => void;
}) {
  const {item, matched} = entry;
  const isCurrent = item.voiceURI === selectedUri;
  const isPlaying = previewing === item.voiceURI;
  const langWord = voiceLangLabel(item.lang);
  return <div ref={rowRef}
    className={'voice-select-row' + (isCurrent ? ' is-selected' : '') + (!matched ? ' is-dimmed' : '')}
    onMouseEnter={() => onHover(idx)}>
    <button type="button" className={'voice-preview-btn' + (isPlaying ? ' is-playing' : '')}
      aria-label={isPlaying ? `Stop ${item.name} preview` : `Preview ${item.name}`}
      title={isPlaying ? 'Stop preview' : 'Preview voice'}
      onClick={e => { e.stopPropagation(); onPreview(item); }}>
      {isPlaying ? <span className="voice-eq" aria-hidden="true"><i/><i/><i/></span>
        : <svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg>}
    </button>
    <button type="button" role="option" aria-selected={isCurrent} className="voice-select-choose"
      onClick={() => onChoose(item.voiceURI)}>
      <span className="model-select-option-body">
        <span className="model-select-option-top">
          <span className="model-select-option-name">{item.name}</span>
          {!item.localService && <span className="model-select-default">online</span>}
        </span>
        <span className="model-select-option-meta num">{langWord ? `${langWord} · ${item.lang}` : item.lang}</span>
      </span>
      <span className={'model-select-check' + (isCurrent ? ' on' : '')} aria-hidden="true">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6 9 17l-5-5"/></svg>
      </span>
    </button>
  </div>;
}

export function VoicePicker({voices, selected, onChange}: {
  voices: SpeechSynthesisVoice[];
  selected: SpeechSynthesisVoice | null;
  onChange: (uri: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [hovered, setHovered] = useState<number | null>(null);
  const [previewing, setPreviewing] = useState<string | null>(null);
  const [box, setBox] = useState<{top: number; height: number} | null>(null);
  const [pos, setPos] = useState<{left: number; width: number; top?: number; bottom?: number}>({left: 0, width: 280, top: 0});
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const rowRefs = useRef<(HTMLDivElement | null)[]>([]);

  const q = query.trim().toLowerCase();
  const ranked = rankVoices(voices, query);
  const selectedUri = selected?.voiceURI || '';
  const selectedIdx = ranked.findIndex(entry => entry.item.voiceURI === selectedUri);
  const activeIndex = hovered !== null && hovered < ranked.length
    ? hovered
    : (q ? 0 : (selectedIdx >= 0 ? selectedIdx : 0));

  const stopPreview = () => { if (synth) synth.cancel(); setPreviewing(null); };

  const togglePreview = (item: SpeechSynthesisVoice) => {
    if (!synth || typeof SpeechSynthesisUtterance === 'undefined') return;
    if (previewing === item.voiceURI) { stopPreview(); return; }
    synth.cancel();
    const sample = new SpeechSynthesisUtterance(`Hello, this is ${item.name}.`);
    sample.voice = item; sample.lang = item.lang; sample.rate = preferences().rate || 1;
    sample.onend = () => setPreviewing(cur => (cur === item.voiceURI ? null : cur));
    sample.onerror = () => setPreviewing(cur => (cur === item.voiceURI ? null : cur));
    setPreviewing(item.voiceURI);
    synth.speak(sample);
  };

  useEffect(() => () => { if (synth) synth.cancel(); }, []);

  useLayoutEffect(() => {
    if (!open || !ranked.length) { setBox(null); return; }
    const target = rowRefs.current[activeIndex];
    setBox(target ? {top: target.offsetTop, height: target.offsetHeight} : null);
  }, [open, activeIndex, ranked.length, q]);

  useLayoutEffect(() => {
    if (open && listRef.current) listRef.current.scrollTop = 0;
  }, [open, q]);

  useLayoutEffect(() => {
    if (!open || !triggerRef.current) return;
    const place = () => {
      const rect = triggerRef.current?.getBoundingClientRect();
      if (!rect) return;
      const estimatedH = Math.min(220, voices.length * 42 + 52);
      const fitsBelow = rect.bottom + 6 + estimatedH <= window.innerHeight - 12;
      const width = Math.max(rect.width, 280);
      const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
      setPos({left, width, ...(fitsBelow ? {top: rect.bottom + 6} : {bottom: window.innerHeight - rect.top + 6})});
    };
    place();
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => { window.removeEventListener('resize', place); window.removeEventListener('scroll', place, true); };
  }, [open, voices.length]);

  const navRef = useRef({ranked, activeIndex, selectedIdx, onChange});
  navRef.current = {ranked, activeIndex, selectedIdx, onChange};

  useEffect(() => {
    if (!open) { setHovered(null); setQuery(''); stopPreview(); return; }
    const frame = requestAnimationFrame(() => searchRef.current?.focus());
    return () => cancelAnimationFrame(frame);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onPointer = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      const {ranked: list, activeIndex: currentIdx, selectedIdx: selIdx, onChange: commit} = navRef.current;
      if (event.key === 'Escape') { event.preventDefault(); setOpen(false); triggerRef.current?.focus(); }
      else if (event.key === 'ArrowDown' && list.length) { event.preventDefault(); setHovered(prev => ((prev ?? (selIdx >= 0 ? selIdx : -1)) + 1) % list.length); }
      else if (event.key === 'ArrowUp' && list.length) { event.preventDefault(); setHovered(prev => ((prev ?? (selIdx >= 0 ? selIdx : 0)) - 1 + list.length) % list.length); }
      else if (event.key === 'Enter' && !(event.target as Element | null)?.closest('.voice-preview-btn') && list[currentIdx]) {
        event.preventDefault(); commit(list[currentIdx].item.voiceURI); setOpen(false); triggerRef.current?.focus();
      }
    };
    document.addEventListener('pointerdown', onPointer);
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('pointerdown', onPointer); document.removeEventListener('keydown', onKey); };
  }, [open]);

  const choose = (uri: string) => { onChange(uri); setOpen(false); triggerRef.current?.focus(); };

  return <div className="model-select voice-select">
    <button ref={triggerRef} id="read-aloud-voice" type="button"
      className={'model-select-trigger' + (open ? ' is-open' : '')}
      aria-label="Voice" aria-haspopup="listbox" aria-expanded={open}
      onClick={() => setOpen(v => !v)}>
      <svg className="voice-select-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/>
        <path d="M15.54 8.46a5 5 0 0 1 0 7.07"/>
        <path d="M19.07 4.93a10 10 0 0 1 0 14.14"/>
      </svg>
      {selected ? <>
        <span className="model-select-label">
          <span className="model-select-name">{selected.name}</span>
          <span className="model-select-default">{selected.lang}</span>
          {!selected.localService && <span className="model-select-default">online</span>}
        </span>
      </> : <span className="model-select-placeholder">Choose a voice</span>}
      <svg className={'model-select-chev' + (open ? ' is-open' : '')} width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="m6 9 6 6 6-6"/>
      </svg>
    </button>
    {open && typeof document !== 'undefined' && createPortal(
      <div ref={menuRef} className="model-select-menu voice-select-menu" role="listbox" aria-label="Voice"
        style={{left: pos.left, width: pos.width, top: pos.top, bottom: pos.bottom}}>
        {voices.length > 5 && <div className="model-picker-search">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>
          </svg>
          <input ref={searchRef} type="search" value={query} aria-label="Search voices" placeholder="Search voice or language…"
            onChange={e => { setQuery(e.target.value); setHovered(e.target.value.trim() ? 0 : null); }}/>
        </div>}
        <div ref={listRef} className="model-select-list" onMouseLeave={() => setHovered(null)}>
          {box && <div className="model-select-highlight" aria-hidden="true" style={{transform: `translateY(${box.top}px)`, height: box.height}}/>}
          {ranked.map((entry, idx) => (
            <VoicePickerRow key={entry.item.voiceURI} entry={entry} idx={idx} selectedUri={selectedUri}
              previewing={previewing} onHover={setHovered} onPreview={togglePreview} onChoose={choose}
              rowRef={el => { rowRefs.current[idx] = el; }}/>
          ))}
        </div>
      </div>,
      document.body,
    )}
  </div>;
}

export function SpeedSlider({value, onChange}: {value: number; onChange: (rate: number) => void}) {
  const idx = Math.max(0, RATES.indexOf(value as (typeof RATES)[number]));
  const pct = RATES.length > 1 ? (idx / (RATES.length - 1)) * 100 : 0;
  const label = value === 1 ? 'Normal' : `${value}×`;
  return <div className="speed-slider">
    <div className="speed-slider-track-wrap">
      <div className="speed-slider-rail" aria-hidden="true">
        <span className="speed-slider-fill" style={{width: `${pct}%`}}/>
        {RATES.map((rate, i) => (
          <span key={rate} className={'speed-slider-dot' + (i <= idx ? ' is-active' : '')}
            style={{left: `${(i / (RATES.length - 1)) * 100}%`}}/>
        ))}
      </div>
      <input id="read-aloud-rate" className="speed-slider-input" type="range"
        min={0} max={RATES.length - 1} step={1} value={idx}
        aria-label="Speed" aria-valuetext={label}
        onChange={event => onChange(RATES[Number(event.target.value)] ?? 1)}/>
    </div>
    <div className="speed-slider-ticks">
      {RATES.map((rate, i) => (
        <button key={rate} type="button" className={'speed-slider-tick num' + (i === idx ? ' is-current' : '')}
          style={{left: `${(i / (RATES.length - 1)) * 100}%`}}
          onClick={() => onChange(rate)}>
          {rate === 1 ? 'Normal' : `${rate}×`}
        </button>
      ))}
    </div>
  </div>;
}

export function VoiceTestButton({voice, rate}: {voice: SpeechSynthesisVoice | null; rate: number}) {
  const [testing, setTesting] = useState(false);
  useEffect(() => () => { if (synth) synth.cancel(); }, []);
  useEffect(() => {
    if (!testing) return;
    if (synth) synth.cancel();
    setTesting(false);
  }, [voice?.voiceURI, rate]);
  const toggle = () => {
    if (!synth || typeof SpeechSynthesisUtterance === 'undefined') return;
    if (testing) { synth.cancel(); setTesting(false); return; }
    synth.cancel();
    const sample = new SpeechSynthesisUtterance(
      voice ? `Hello, this is ${voice.name} speaking at ${rate === 1 ? 'normal' : `${rate} times`} speed.`
        : `Hello, this is your selected voice speaking at ${rate === 1 ? 'normal' : `${rate} times`} speed.`,
    );
    if (voice) { sample.voice = voice; sample.lang = voice.lang; }
    sample.rate = rate;
    sample.onend = () => setTesting(false);
    sample.onerror = () => setTesting(false);
    setTesting(true);
    synth.speak(sample);
  };
  return <button type="button" className="secondary small-button voice-test-btn" aria-pressed={testing} onClick={toggle}>
    {testing ? <><span className="voice-eq" aria-hidden="true"><i/><i/><i/></span> Stop</>
      : <><svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg> Test voice</>}
  </button>;
}

export function ProviderVoiceTestButton({
  override,
  rate,
  id = 'read-aloud-provider-test',
  disabled = false,
  successText = '',
}: {
  override: string;
  rate: number;
  id?: string;
  disabled?: boolean;
  successText?: string;
}) {
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState('');
  const [played, setPlayed] = useState(false);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const stop = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    const el = audioRef.current;
    if (el) {
      el.onended = el.onerror = null;
      el.pause();
      if (el.src.startsWith('blob:')) URL.revokeObjectURL(el.src);
      el.removeAttribute('src');
    }
    setTesting(false);
  };

  useEffect(() => () => stop(), []);
  useEffect(() => {
    stop();
    setError('');
    setPlayed(false);
  }, [override, rate, disabled]);

  const toggle = () => {
    if (disabled) return;
    if (testing) { stop(); return; }
    const read = window.platformSpeechRead;
    if (!read || typeof Audio === 'undefined') {
      setError('Voice preview is unavailable. Reload this page.');
      return;
    }
    stopReading(false);
    setError('');
    setPlayed(false);
    setTesting(true);
    const controller = new AbortController();
    abortRef.current = controller;
    const el = audioRef.current || (audioRef.current = new Audio());
    void read(override ? {preview: true, voice: override} : {preview: true}, controller.signal)
      .then(({audio}) => {
        if (abortRef.current !== controller) return;
        if (el.src.startsWith('blob:')) URL.revokeObjectURL(el.src);
        el.src = URL.createObjectURL(audio);
        el.playbackRate = rate;
        el.onended = () => {
          if (abortRef.current !== controller) return;
          stop();
          if (successText) setPlayed(true);
        };
        el.onerror = () => {
          if (abortRef.current !== controller) return;
          stop();
          setError('The voice preview could not be played. Try again.');
        };
        return el.play().then(() => {
          if (abortRef.current === controller && successText) setPlayed(true);
        }).catch(() => {
          if (abortRef.current !== controller) return;
          stop();
          setError('Tap Test voice to hear the preview.');
        });
      })
      .catch((err: unknown) => {
        if (abortRef.current !== controller) return;
        if (err instanceof Error && err.name === 'AbortError') return;
        stop();
        setError(err instanceof Error && err.message ? err.message : 'The voice preview could not be played. Try again.');
      });
  };

  return <div className="voice-test-wrap">
    <button type="button" id={id} className="secondary small-button voice-test-btn"
      aria-pressed={testing} disabled={disabled} onClick={toggle}>
      {testing ? <><span className="voice-eq" aria-hidden="true"><i/><i/><i/></span> Stop</>
        : <><svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg> Test voice</>}
    </button>
    {error && <p className="field-error voice-test-error" role="alert">{error}</p>}
    {!error && played && successText && <p className="security-message ok voice-test-ok" role="status">{successText}</p>}
  </div>;
}
