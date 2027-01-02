import {createRef, forwardRef, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore} from 'react';
import {ConfirmButton} from './confirm';
import {ATTACHMENT_ACCEPT} from './client';
import {sizeLabel} from './file-preview';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {useServiceUnavailable} from './service-health';
import {CONTENT_FREE_ROOT, RegionBoundary} from './region-boundary';
import type {StartNote} from './typing-start';
import {getMoment, setMoment} from './moment';
import {primeSpeech, stopReading} from './read-aloud';
import {MicButton, clearDictationNotice, focusAfterDictation, playVoiceSendCue, useVoiceListening, voiceMode} from './dictation';
import {hasModelLogo} from './model-logo';
import {Badge, badgeText, CostTier, modelLabel, modelOptionLabel, OPEN_MODEL_PICKER, PickerModelLogo, rankModelChoices, retiringNotice, useCurrentModelPicker, visiblePickerChoices} from './model-pill';
import {extensionText} from './slots';
import {findPasteMarkers, pasteFilename, pasteFits, pasteMarker, textBytes} from './text';
import {showToast} from './toast';
import {commands, CommandRefused, type CommandAction, type CommandAnswer, attachSkill, done, parseCommand, runCommand, setCommandHandler, skillCommands, skillMark, skillMessage,
  subscribeSkillCommands, suggestions, type CommandSpec} from './chat-commands';

type Actions = {submit: (text: string, files?: File[], spoken?: boolean) => Promise<boolean>; create: () => Promise<void>; error: (message: string) => void; warmup?: () => void;
  stop?: () => Promise<void>; typed?: (text: string, spoken: boolean) => void};
/* The state of the open conversation's running turn, or null. While it runs, Stop takes the place of Send. */
export type RunningTurn = 'queued' | 'admitted' | 'canceling' | null;
const FILE_LIMIT = 64 * 1024 * 1024, FILES_PER_MESSAGE = 8;
// Bytes of UTF-8, as the host counts them.
const TEXT_LIMIT = 16384;
// The suggestion text of a command; a skill row may truncate it, so its title keeps it whole.
const summaryText = (spec: CommandSpec) => spec.summary + (spec.aliases ? ` Also /${spec.aliases.join(', /')}.` : '');
/** An external file-drop listener that an extension registers once when its module loads; the composer attaches it while
 * accepting files and detaches it on cleanup. */
export type ComposerDropTarget = {hint: (over: boolean) => void; attach: (files: File[]) => void; error: (message: string) => void};
type ComposerDropListener = (target: ComposerDropTarget) => (() => void) | void;
let dropListener: ComposerDropListener | null = null;
export function watchComposerDrop(listener: ComposerDropListener) { dropListener = listener; }
// ADR 0305: an edit that keeps fewer than three characters of the old draft replaced it, so typed words are not
// marked spoken. Typing, deleting or correcting a word keeps the rest. Where the browser tells the selection before
// the input, a replacement of the whole field is typed too, also when it starts with the same words.
function replaced(before: string, after: string) {
  let start = 0;
  while (start < before.length && start < after.length && before[start] === after[start]) start++;
  let end = 0;
  while (end < before.length - start && end < after.length - start
    && before[before.length - 1 - end] === after[after.length - 1 - end]) end++;
  return start + end < Math.min(3, before.length);
}
type PastedEntry = {id: string; marker: string; file: File};
type SubmitOptions = {hasServerAttachments?: boolean; preserveDraft?: boolean};
type Handle = {draft: (text: string) => void; show: (text: string, spoken?: boolean) => void; clearFiles: () => void; setConversation: (id: string | null, adoptUnsaved?: boolean) => void; focus: () => void; submit: (text?: string, options?: SubmitOptions) => Promise<boolean>; start: (note: StartNote) => void; notice: (text: string) => void};
/* Owner request 2026-10-23: a command's outcome is plain to see. A finished change
 * shows a check in the success colour, a refusal a cross in the danger colour; a neutral answer
 * stays muted. The marks are decoration; the role=status line says the same words. */
type NoticeTone = 'success' | 'info' | 'refused';
type Notice = {text: string; tone: NoticeTone; action?: CommandAction};
const SUCCESS_NOTICE_MS = 10_000;
const answered = (answer: string | CommandAnswer): Notice => typeof answer === 'string' ? {text: answer, tone: 'info'} : answer;
export function NoticeMark({tone}: {tone: NoticeTone}) {
  if (tone === 'info') return null;
  return <svg className="chat-command-mark" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" focusable="false">
    <path d={tone === 'success' ? 'M3 8.5l3.2 3L13 4.5' : 'M4.5 4.5l7 7M11.5 4.5l-7 7'} fill="none" stroke="currentColor"
      strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"/></svg>;
}
/* The owner (2026-11-17): Up and Down in the message field go through the messages typed here before, as in a
 * terminal. The list holds what the member sent from this field in this page, newest last; it is not stored. */
const SENT_LIMIT = 100;
type SentEntry = {text: string; pastes: PastedEntry[]};
const sentTexts: SentEntry[] = [];
function rememberSent(value: string, pastes: PastedEntry[] = []) {
  const prev = sentTexts[sentTexts.length - 1];
  const samePastes = prev && prev.pastes.length === pastes.length
    && prev.pastes.every((item, index) => item.id === pastes[index].id);
  if (!prev || prev.text !== value || !samePastes) sentTexts.push({text: value, pastes});
  if (sentTexts.length > SENT_LIMIT) sentTexts.shift();
}
type NewChatState = {canCreate: boolean; creating: boolean; create: (() => Promise<void>) | null};
let newChatState: NewChatState = {canCreate: false, creating: false, create: null};
const newChatListeners = new Set<() => void>();
const subscribeNewChat = (listener: () => void) => { newChatListeners.add(listener); return () => { newChatListeners.delete(listener); }; };
const setNewChatState = (patch: Partial<NewChatState>) => {
  newChatState = {...newChatState, ...patch};
  newChatListeners.forEach(listener => listener());
};
export function NewChatButton() {
  const offline = useServiceUnavailable();
  const state = useSyncExternalStore(subscribeNewChat, () => newChatState, () => newChatState);
  return <ConfirmButton id="reset-bot-context" className="icon new-chat-button" modal
    label={<svg className="composer-icon" width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"><path d="M11 4H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h9a2 2 0 0 0 2-2v-6"/><path d="M15.5 2.5a1.8 1.8 0 0 1 2.5 2.5L10.5 12.5 7 13.5l1-3.5 7.5-7.5z"/></svg>}
    title="New conversation (reset context)" ariaLabel="New conversation (reset context)"
    disabled={!state.canCreate || state.creating || offline || !state.create} confirm="Start new conversation" cancel="Keep conversation"
    heading="Start a new conversation?"
    question="This chat will be archived."
    onConfirm={async () => {
      if (newChatState.creating || !newChatState.create) return;
      setNewChatState({creating: true});
      try { await newChatState.create(); } finally { setNewChatState({creating: false}); }
    }}/>;
}
const Composer = forwardRef<Handle, {actions: Actions; disabled: boolean; canCreate: boolean; running?: RunningTurn; runningRun?: string | null; waiting?: boolean}>(({actions, disabled, canCreate, running = null, runningRun = null, waiting = false}, ref) => {
  const offline = useServiceUnavailable();
  const {value: modelPicker, busy: modelBusy, error: modelError, pick: pickModel, pending: modelPending} = useCurrentModelPicker();
  useEffect(() => { if (modelError) showToast(modelError, {tone: 'error', dedupeKey: 'model-picker'}); }, [modelError]);
  const [text, setText] = useState(''), [busy, setBusy] = useState(false), [creating, setCreating] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [modelOpen, setModelOpen] = useState(false);
  const [modelQuery, setModelQuery] = useState('');
  const [modelHovered, setModelHovered] = useState<number | null>(null);
  const [modelBox, setModelBox] = useState<{top: number; height: number} | null>(null);
  const [modelPos, setModelPos] = useState<{left: number; bottom: number}>({left: 0, bottom: 48});
  const [roomOpen, setRoomOpen] = useState(() => typeof document !== 'undefined' && document.body.classList.contains('room-open'));
  useEffect(() => {
    const body = document.body;
    const sync = () => setRoomOpen(body.classList.contains('room-open'));
    sync();
    const observer = new MutationObserver(sync);
    observer.observe(body, {attributes: true, attributeFilter: ['class']});
    return () => observer.disconnect();
  }, []);
  const anchorRef = useRef<HTMLDivElement>(null), controlsRef = useRef<HTMLDivElement>(null);
  const measureRef = useRef<HTMLSpanElement>(null), modelBtnRef = useRef<HTMLButtonElement>(null);
  const modelSearchRef = useRef<HTMLInputElement>(null);
  const modelListRef = useRef<HTMLDivElement>(null);
  const modelRowRefs = useRef<(HTMLButtonElement | null)[]>([]);
  // ADR 0305: counts the drafts that the page swaps in (`show`), so a dictation stays with its own draft.
  const [shown, setShown] = useState(0);
  const [stoppingRuns, setStoppingRuns] = useState<ReadonlySet<string>>(() => new Set());
  const stoppingRef = useRef(new Set<string>());
  const currentRunKey = runningRun ?? (running ? '__active__' : '');
  const stopping = Boolean(currentRunKey && stoppingRuns.has(currentRunKey));
  async function stopTurn() {
    if (!running || running === 'canceling' || offline || !actions.stop) return;
    const key = runningRun ?? '__active__';
    if (stoppingRef.current.has(key)) return;
    stoppingRef.current.add(key);
    setStoppingRuns(new Set(stoppingRef.current));
    try { await actions.stop(); }
    catch (error) { actions.error(error instanceof Error && error.message ? error.message : 'The turn could not be stopped.'); }
    finally {
      stoppingRef.current.delete(key);
      setStoppingRuns(new Set(stoppingRef.current));
    }
  }
  const [files, setFiles] = useState<File[]>([]), [dropping, setDropping] = useState(false);
  const current = useRef<File[]>([]);
  current.current = files;
  // Oversized pastes stay out of `files` so they show as inline `[pasted N lines]` markers instead of file chips.
  // Keyed by conversation so switching conversations keeps each draft's backing files intact.
  const activeConversation = useRef('__default__');
  const pastedByConversation = useRef(new Map<string, PastedEntry[]>());
  const getActivePastes = () => pastedByConversation.current.get(activeConversation.current) ?? [];
  const setActivePastes = (entries: PastedEntry[]) => {
    if (entries.length) pastedByConversation.current.set(activeConversation.current, entries);
    else pastedByConversation.current.delete(activeConversation.current);
  };
  const pruneActivePastes = (value: string) => {
    const entries = getActivePastes();
    if (!entries.length) return;
    const kept = entries.filter(entry => value.includes(entry.marker));
    if (kept.length !== entries.length) setActivePastes(kept);
  };
  useEffect(() => {
    const clear = () => { pastedByConversation.current.clear(); sentTexts.length = 0; };
    window.addEventListener('platform-signed-out', clear);
    return () => window.removeEventListener('platform-signed-out', clear);
  }, []);
  // ADR 0305: whether dictation wrote any of the draft; the host tells the model that the message was spoken.
  const dictated = useRef(false);
  // Whether the input that follows replaces the whole field: a selection of all of it, read before the input.
  const whole = useRef(false);
  useEffect(() => {
    const field = input.current;
    if (!field) return;
    const before = () => { whole.current = !!field.value && field.selectionStart === 0 && field.selectionEnd === field.value.length; };
    field.addEventListener('beforeinput', before);
    return () => field.removeEventListener('beforeinput', before);
  }, []);
  const draft = useRef(''), draftListeners = useRef(new Set<() => void>()), pending = useRef(false), newPending = useRef(false), input = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const subscribeDraft = useCallback((listener: () => void) => {
    draftListeners.current.add(listener);
    return () => { draftListeners.current.delete(listener); };
  }, []);
  // The sent message shown by Up, and the draft that Down past the newest one gives back.
  const recall = useRef<{at: number; draft: string; pastes: PastedEntry[]} | null>(null);
  function recallSent(step: -1 | 1) {
    const at = (recall.current?.at ?? sentTexts.length) + step;
    if (at < 0 || !recall.current && step > 0) return;
    const saved = recall.current?.draft ?? draft.current;
    const savedPastes = recall.current?.pastes ?? getActivePastes();
    recall.current = at < sentTexts.length ? {at, draft: saved, pastes: savedPastes} : null;
    caretToEnd.current = true;
    if (recall.current) {
      const entry = sentTexts[at];
      setActivePastes(entry.pastes);
      change(entry.text);
    } else {
      setActivePastes(savedPastes);
      change(saved);
    }
    setDismissed(true);
  }
  // A recalled message puts the caret at its end, in the same render, so the next Up or Down sees it there.
  const caretToEnd = useRef(false);
  const pendingCaret = useRef<number | null>(null);
  useLayoutEffect(() => {
    const field = input.current;
    if (!field) return;
    if (caretToEnd.current) {
      caretToEnd.current = false;
      pendingCaret.current = null;
      field.selectionStart = field.selectionEnd = field.value.length;
    } else if (pendingCaret.current !== null) {
      const pos = pendingCaret.current;
      pendingCaret.current = null;
      field.selectionStart = field.selectionEnd = pos;
    }
  }, [text]);
  // ADR 0202: the command list, its highlighted row, the /help note, and the command status line.
  const [active, setActive] = useState(0), [dismissed, setDismissed] = useState(false), [help, setHelp] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [dictationSlot, setDictationSlot] = useState<HTMLDivElement | null>(null);
  const isVoiceListening = useVoiceListening();
  // A success line stays until the next send or for ten seconds; a refusal stays until the next send.
  useEffect(() => {
    if (notice?.tone !== 'success') return;
    const timer = setTimeout(() => setNotice(current => current === notice ? null : current), SUCCESS_NOTICE_MS);
    return () => clearTimeout(timer);
  }, [notice]);
  // Owner request 2026-10-23: "Starting your computer…" after the first keystroke, or why the start was refused.
  const [startNote, setStartNote] = useState<StartNote>(null);
  const commandRunning = useRef(false);
  // ADR 0202 note 2026-10-21: the skill commands of the current bot; the list re-renders when they change.
  const skills = useSyncExternalStore(subscribeSkillCommands, skillCommands);
  const matches = dismissed || disabled ? [] : suggestions(text);
  const listOpen = matches.length > 0;
  const highlighted = listOpen ? matches[Math.min(active, matches.length - 1)] : null;
  function attach(list: FileList | File[] | null) {
    if (!list) return;
    const chosen = [...current.current];
    const activePastedCount = getActivePastes().filter(entry => draft.current.includes(entry.marker)).length;
    for (const file of Array.from(list)) {
      if (file.size > FILE_LIMIT) { actions.error(`${file.name} is larger than 64 MiB.`); continue; }
      if (file.size === 0) { actions.error(`${file.name} is empty.`); continue; }
      if (chosen.length + activePastedCount >= FILES_PER_MESSAGE) { actions.error('At most 8 files per message.'); break; }
      if (!chosen.some(item => item.name === file.name && item.size === file.size)) chosen.push(file);
    }
    current.current = chosen; setFiles(chosen);
    if (picker.current) picker.current.value = '';
  }
  // A pasted screenshot arrives as "image.png" every time; name it by time so a
  // second paste is not taken for the first.
  function pasted(file: File, index: number) {
    if (!/^image\.(png|jpe?g|gif|webp)$/i.test(file.name) && file.name) return file;
    const stamp = new Date().toISOString().slice(0, 19).replace('T', ' ').replace(/:/g, '-');
    const extension = (file.type.split('/')[1] || 'png').replace('jpeg', 'jpg');
    return new File([file], `Pasted image ${stamp}${index ? ` (${index + 1})` : ''}.${extension}`, {type: file.type});
  }
  const accepting = !disabled && !offline;
  // A text that does not fit in the message becomes a hidden text file represented by an inline marker.
  function attachPastedText(field: HTMLTextAreaElement, pastedText: string, others: File[]) {
    if (!accepting) {
      setNotice({text: 'The pasted text is too long and cannot be attached right now.', tone: 'refused'});
      return;
    }
    const {value, selectionStart, selectionEnd} = field;
    const activePasted = getActivePastes().filter(entry => value.includes(entry.marker));
    if (current.current.length + activePasted.length + others.length >= FILES_PER_MESSAGE) {
      setNotice({text: 'At most 8 files per message. Nothing was pasted.', tone: 'refused'});
      return;
    }
    const lines = pastedText.replace(/\r\n?/g, '\n').split('\n').length;
    let n = 1;
    while (value.includes(pasteMarker(lines, n)) || activePasted.some(entry => entry.marker === pasteMarker(lines, n))) n++;
    const marker = pasteMarker(lines, n);
    const before = value.slice(0, selectionStart), after = value.slice(selectionEnd);
    const lead = before && !before.endsWith('\n') ? '\n' : '';
    const trail = after && !after.startsWith('\n') ? '\n' : '';
    const insertion = lead + marker + trail;
    const next = before + insertion + after;
    if (textBytes(next) > TEXT_LIMIT) {
      setNotice({text: 'The message has no room for the pasted text marker. Nothing was pasted.', tone: 'refused'});
      return;
    }
    if (others.length) attach(others);
    const file = new File([pastedText], pasteFilename(lines, n), {type: 'text/plain'});
    const entry: PastedEntry = {id: crypto.randomUUID(), marker, file};
    setActivePastes([...activePasted, entry]);
    pendingCaret.current = before.length + lead.length + marker.length;
    recall.current = null; setDismissed(false); setActive(0); setNotice(null);
    let inserted = false;
    if (typeof document.execCommand === 'function') {
      try { inserted = document.execCommand('insertText', false, insertion) && field.value === next; }
      catch { inserted = false; }
    }
    change(inserted ? field.value : next);
    actions.warmup?.();
  }
  // Files dropped anywhere over the chat column attach to this message.
  useEffect(() => {
    if (!accepting) { setDropping(false); return; }
    const inChat = (event: DragEvent) => event.dataTransfer?.types.includes('Files')
      && (event.target as Element | null)?.closest?.('#overview, .chat, #chat-composer') != null;
    let depth = 0;
    const over = (event: DragEvent) => { if (inChat(event)) { event.preventDefault(); event.dataTransfer!.dropEffect = 'copy'; } };
    const enter = (event: DragEvent) => { if (inChat(event)) { depth += 1; setDropping(true); } };
    const leave = (event: DragEvent) => { if (event.dataTransfer?.types.includes('Files')) { depth = Math.max(0, depth - 1); if (!depth) setDropping(false); } };
    const drop = (event: DragEvent) => {
      depth = 0; setDropping(false);
      if (!inChat(event)) return;
      event.preventDefault();
      attach(event.dataTransfer?.files ?? null);
      input.current?.focus();
    };
    const stopDrop = dropListener?.({
      hint: setDropping,
      attach: incoming => { attach(incoming); input.current?.focus(); },
      error: message => actions.error(message),
    });
    document.addEventListener('dragover', over); document.addEventListener('dragenter', enter);
    document.addEventListener('dragleave', leave); document.addEventListener('drop', drop);
    return () => {
      stopDrop?.();
      document.removeEventListener('dragover', over); document.removeEventListener('dragenter', enter);
      document.removeEventListener('dragleave', leave); document.removeEventListener('drop', drop);
    };
  }, [accepting]);
  const sizesRef = useRef({controls: 0, model: 0});
  useEffect(() => {
    const controls = controlsRef.current;
    if (!controls || typeof ResizeObserver !== 'function') return;
    const syncSizes = () => {
      sizesRef.current.controls = controls.clientWidth;
      sizesRef.current.model = modelBtnRef.current ? modelBtnRef.current.offsetWidth + 4 : 0;
    };
    syncSizes();
    const observer = new ResizeObserver(syncSizes);
    observer.observe(controls);
    if (modelBtnRef.current) observer.observe(modelBtnRef.current);
    return () => observer.disconnect();
  }, [modelPicker?.current]);
  useLayoutEffect(() => {
    const field = input.current;
    if (!field) return;
    let needsFullWidth = expanded;
    let canSkipMeasure = !text;
    const controls = controlsRef.current, measure = measureRef.current;
    if (controls && measure) {
      if (!text) {
        needsFullWidth = false;
        canSkipMeasure = true;
      } else {
        const controlsWidth = sizesRef.current.controls || controls.clientWidth;
        const modelWidth = modelBtnRef.current ? (sizesRef.current.model || modelBtnRef.current.offsetWidth + 4) : 0;
        const fixedControlsWidth = 28 * 3 + modelWidth + 24;
        const inlineInputWidth = controlsWidth - fixedControlsWidth;
        needsFullWidth = text.includes('\n') || (inlineInputWidth > 0 && measure.offsetWidth + 12 > inlineInputWidth);
        canSkipMeasure = inlineInputWidth > 0 && !needsFullWidth;
      }
      if (needsFullWidth !== expanded) setExpanded(needsFullWidth);
    }
    if (canSkipMeasure) {
      field.style.height = '28px';
      field.style.overflowY = 'hidden';
      return;
    }
    field.style.height = '0px';
    const contentHeight = field.scrollHeight;
    field.style.height = Math.min(Math.max(contentHeight, 28), 140) + 'px';
    field.style.overflowY = contentHeight > 140 ? 'auto' : 'hidden';
  }, [text, expanded, modelPicker?.current]);
  const modelChoices = useMemo(() => modelPicker ? visiblePickerChoices(modelPicker.choices, modelPicker.current) : [], [modelPicker]);
  const modelNotice = modelPicker ? retiringNotice(modelPicker) : '';
  const anyModelLogo = useMemo(() => modelOpen && modelChoices.some(c => hasModelLogo({model: c.model})), [modelOpen, modelChoices]);
  const mq = modelQuery.trim().toLowerCase();
  const rankedModels = useMemo(() => modelOpen ? rankModelChoices(modelChoices, modelQuery) : [], [modelOpen, modelChoices, modelQuery]);
  const modelIndex = useMemo(() => modelOpen && modelPicker ? rankedModels.findIndex(entry => entry.item.key === modelPicker.current) : -1, [modelOpen, modelPicker, rankedModels]);
  useLayoutEffect(() => {
    if (!modelOpen || !rankedModels.length) { setModelBox(null); return; }
    const idx = modelHovered !== null && modelHovered < rankedModels.length ? modelHovered : (mq ? 0 : modelIndex);
    const target = idx >= 0 ? modelRowRefs.current[idx] : null;
    if (target) setModelBox({top: target.offsetTop, height: target.offsetHeight});
    else setModelBox(null);
  }, [modelOpen, modelHovered, modelIndex, rankedModels.length, mq]);
  useLayoutEffect(() => {
    if (modelOpen && modelListRef.current) modelListRef.current.scrollTop = 0;
  }, [modelOpen, mq]);
  useLayoutEffect(() => {
    if (!modelOpen || !anchorRef.current || !modelBtnRef.current) return;
    const anchorRect = anchorRef.current.getBoundingClientRect();
    const triggerRect = modelBtnRef.current.getBoundingClientRect();
    const menuWidth = Math.min(360, window.innerWidth - 24);
    setModelPos({
      left: Math.max(8 - anchorRect.left, Math.min(triggerRect.left - anchorRect.left, window.innerWidth - 8 - anchorRect.left - menuWidth)),
      bottom: anchorRect.bottom - triggerRect.top + 8,
    });
  }, [modelOpen, expanded, modelPicker?.current]);
  useEffect(() => setModelOpen(false), [modelPicker?.bot]);
  useEffect(() => {
    const opened = (event: Event) => {
      if (modelPicker && !modelPicker.current && modelChoices.length < 2) (event as CustomEvent<{missing?: boolean}>).detail.missing = true;
      if (!modelPicker || modelChoices.length < 2) return;
      (event as CustomEvent<{opened: boolean}>).detail.opened = true;
      setModelOpen(true);
    };
    window.addEventListener(OPEN_MODEL_PICKER, opened);
    return () => window.removeEventListener(OPEN_MODEL_PICKER, opened);
  }, [modelPicker, modelChoices.length]);
  useEffect(() => {
    if (!modelOpen) { setModelHovered(null); setModelQuery(''); return; }
    requestAnimationFrame(() => modelSearchRef.current?.focus());
    const close = (event: PointerEvent) => {
      if (!(event.target as Element | null)?.closest('.promptbar-model-wrap, .promptbar-model-menu')) setModelOpen(false);
    };
    const esc = (event: KeyboardEvent) => { if (event.key === 'Escape') { event.preventDefault(); setModelOpen(false); input.current?.focus(); } };
    document.addEventListener('pointerdown', close);
    document.addEventListener('keydown', esc);
    return () => { document.removeEventListener('pointerdown', close); document.removeEventListener('keydown', esc); };
  }, [modelOpen]);
  // Each change tells the page, which keeps the unsent text of each conversation; `show` restores one quietly.
  function change(value: string, quiet = false) {
    draft.current = value;
    if (!value) dictated.current = false;
    setText(value);
    if (draftListeners.current.size) draftListeners.current.forEach(listener => listener());
    if (!quiet) actions.typed?.(value, dictated.current);
  }
  // Whether the text was sent, so a Retry that could not send comes back.
  // `typed` is the field text that the sent text came from: a // escape sends one slash less.
  async function submit(value = draft.current, typed = value, spoken = false, overrideFiles?: File[], remember = false, skipLocalFiles = false): Promise<boolean> {
    if (disabled || offline || pending.current || !value.trim()) return false;
    if (textBytes(value) > TEXT_LIMIT) { actions.error('Use at most 16 KiB of text.'); return false; }
    const noLocalFiles = skipLocalFiles || overrideFiles !== undefined;
    const attached = skipLocalFiles ? [] : (overrideFiles ?? files);
    const activePastes = noLocalFiles ? [] : getActivePastes().filter(entry => value.includes(entry.marker));
    const combined = activePastes.length ? [...attached, ...activePastes.map(entry => entry.file)] : attached;
    pending.current = true; setBusy(true);
    try {
      const sent = await actions.submit(value, combined, spoken);
      if (sent && voiceMode()) playVoiceSendCue();
      if (sent && remember) rememberSent(typed, activePastes);
      // A file attached while the message was on its way was not sent with it.
      if (sent && !overrideFiles && draft.current === typed) {
        change('');
        if (!skipLocalFiles) setFiles(kept => kept.filter(file => !attached.includes(file)));
        setActivePastes(getActivePastes().filter(entry => !activePastes.includes(entry) && draft.current.includes(entry.marker)));
      }
      // ADR 0178: a message typed while viewing the past went to now; the page returns to live.
      if (sent && getMoment() !== null) setMoment(null);
      return sent;
    }
    catch { return false; }
    finally { pending.current = false; setBusy(false); }
  }
  const micHandlersRef = useRef({stopTurn, actions, change, submit, rememberSent});
  micHandlersRef.current = {stopTurn, actions, change, submit, rememberSent};
  const submitRef = useRef(submit);
  submitRef.current = submit;
  const onMicInterrupt = useCallback(() => { void micHandlersRef.current.stopTurn(); }, []);
  const onMicWarmup = useCallback(() => { if (acceptingRef.current) micHandlersRef.current.actions.warmup?.(); }, []);
  const onMicText = useCallback((spoken: string, options?: {autoSend?: boolean}) => {
    const before = draft.current.trimEnd();
    dictated.current = true;
    micHandlersRef.current.change(before ? before + ' ' + spoken : spoken);
    focusAfterDictation(input.current, options);
  }, []);
  const onMicSend = useCallback(() => {
    const value = draft.current;
    if (commandRunning.current || !value.trim()) return;
    if (document.activeElement === input.current) input.current?.blur();
    primeSpeech(); setNotice(null); recall.current = null;
    void micHandlersRef.current.submit(value, value, dictated.current, undefined, true);
  }, []);
  const onMicStatus = useCallback((status: string) => {
    if (status && /^Voice mode is off\b/.test(status)) {
      setNotice(prev => prev && /^Voice mode is (?:on|already on)\b/.test(prev.text) ? null : prev);
    }
  }, []);
  const acceptingRef = useRef(false);
  acceptingRef.current = !disabled && !busy && !offline;
  // The composer's own commands: /help and /attach act on this component.
  useEffect(() => {
    setCommandHandler('help', () => { setHelp(true); return 'The command list is shown above the message field.'; });
    setCommandHandler('attach', () => {
      if (disabled || offline || !picker.current) throw new CommandRefused('Files cannot be attached right now.');
      picker.current.click();
      return 'Choose the files to attach.';
    });
    // The "New conversation" control's own action, without its question: the member typed the command.
    setCommandHandler('new', async () => {
      if (!canCreate || creating || offline || newPending.current) throw new CommandRefused('A new conversation cannot start right now.');
      newPending.current = true; setCreating(true);
      try { await actions.create(); } finally { newPending.current = false; setCreating(false); }
      return done('A new conversation started.');
    });
    return () => { setCommandHandler('help', null); setCommandHandler('attach', null); setCommandHandler('new', null); };
  }, [disabled, offline, canCreate, creating]);
  useEffect(() => {
    const onCompact = () => { void submitRef.current('/compact', undefined, false, []); };
    window.addEventListener('platform:compact', onCompact);
    return () => window.removeEventListener('platform:compact', onCompact);
  }, []);
  // ADR 0202: only the member's own send from this field reads a command. The
  // imperative submit below (Retry, Continue) never does.
  async function send() {
    const value = draft.current;
    if (disabled || offline || pending.current || commandRunning.current || !value.trim()) return;
    // ADR 0305: the tap on Send lets a phone speak the reply that arrives later.
    primeSpeech();
    // A refused start is shown once; the next send takes it away.
    if (startNote?.refused) setStartNote(null);
    recall.current = null;
    const parsed = parseCommand(value);
    if (parsed.kind === 'text') {
      setNotice(null);
      if (voiceMode() && document.activeElement === input.current) input.current?.blur();
      void submit(parsed.text, value, dictated.current, undefined, true);
      return;
    }
    // A skill command sends one ordinary message with fixed wording; the turn shows that wording.
    if (parsed.kind === 'skill') {
      setNotice(null);
      // ADR 0202 note 2026-10-21: a personal skill that the bot does not use is first
      // attached to this conversation. When that fails, nothing is sent and the text stays.
      if (parsed.spec.attaches) {
        commandRunning.current = true; setBusy(true);
        try { await attachSkill(parsed.spec.name); }
        catch (error) {
          setNotice({text: error instanceof CommandRefused ? error.message
            : `The skill ${parsed.spec.name} could not be attached to this conversation. Nothing was sent.`, tone: 'refused'});
          return;
        } finally { commandRunning.current = false; setBusy(false); }
      }
      if (await submit(skillMessage(parsed.spec.name, parsed.argument), value, false, undefined, true)) {
        setNotice(done(parsed.spec.attaches
          ? `Attached your skill ${parsed.spec.name} to this conversation and asked the agent to use it.`
          : `Asked the agent to use the skill ${parsed.spec.name}.`));
      }
      return;
    }
    if (parsed.kind === 'missing') {
      setNotice({text: parsed.spec.name === 'agent' ? 'Type /agent and the name of one of your agents.'
        : parsed.spec.name === 'rename' ? 'Type /rename and the new title.'
        : parsed.spec.name === 'search' ? 'Type /search and the words to find.'
        : parsed.spec.name === 'remember' ? 'Type /remember and what this agent should remember.'
        : `Type ${parsed.spec.usage}.`, tone: 'refused'});
      return;
    }
    commandRunning.current = true; setBusy(true);
    try {
      const answer = await runCommand(parsed.spec, parsed.argument);
      rememberSent(value);
      if (draft.current === value) change('');
      const next = answered(answer);
      setNotice(next.text ? next : null);
    } catch (error) {
      setNotice({text: error instanceof CommandRefused ? error.message : `/${parsed.spec.name} did not work. ${(error as Error).message || ''}`.trim(), tone: 'refused',
        action: error instanceof CommandRefused ? error.action : undefined});
    } finally { commandRunning.current = false; setBusy(false); }
  }
  function choose(spec: CommandSpec) {
    const next = '/' + spec.name + (spec.argument === 'required' ? ' ' : '');
    change(next); setActive(0); setDismissed(spec.argument === 'required');
    input.current?.focus();
  }
  // Attached files belong to the draft, so an emptied draft does not carry them to the next conversation.
  // Pasted text entries are keyed by conversation, so switching conversations leaves them intact.
  useImperativeHandle(ref, () => ({draft: value => {dictated.current = false; change(value); if (!value) { setFiles([]); setActivePastes([]); }}, show: (value, spoken = false) => { setNotice(null); dictated.current = spoken && !!value; change(value, true); setShown(count => count + 1); }, clearFiles: () => { setFiles([]); },
    setConversation: (id, adoptUnsaved = false) => {
      const next = id || '__default__';
      if (adoptUnsaved && activeConversation.current === '__default__' && next !== '__default__') {
        const unsaved = pastedByConversation.current.get('__default__');
        if (unsaved?.length) {
          const existing = pastedByConversation.current.get(next) ?? [];
          pastedByConversation.current.set(next, [...existing, ...unsaved]);
          pastedByConversation.current.delete('__default__');
        }
      }
      activeConversation.current = next;
      recall.current = null;
    },
    focus: () => { if (!voiceMode()) input.current?.focus(); },
    submit: (value, options) => {
      if (options?.preserveDraft) {
        return submit(value, undefined, false, [], false, true);
      }
      if (value !== undefined) change(value);
      return submit(value, value, false, undefined, false, !!options?.hasServerAttachments);
    },
    start: setStartNote, notice: (text: string) => setNotice({text, tone: 'info'})}));
  const canSend = !disabled && !busy && !offline && !!text.trim();
  const currentModelBase = modelPicker?.current ? (modelPicker.current_label || modelLabel(modelPicker, modelPicker.current)) : '';
  const currentModelName = modelPicker?.current ? modelOptionLabel({
    name: currentModelBase,
    label: currentModelBase,
    lifecycle: modelPicker.current_lifecycle,
    retires_on: modelPicker.current_retires_on,
  }) : '';
  const currentModelId = modelPicker?.current ? (modelPicker.choices.find(c => c.key === modelPicker.current)?.model || modelPicker.current_model || '') : '';
  const currentModelTitle = currentModelName
    ? `Model: ${currentModelName}${currentModelId && currentModelId !== currentModelName ? ` (${currentModelId})` : ''}${modelChoices.length >= 2 ? '. Click to switch.' : ''}`
    : '';
  return <div ref={anchorRef} className="promptbar-anchor">
    {/* The owner (2026-10-22): the /help note spans the whole composer, on its own row above the field. */}
    {help && <section id="chat-command-help" className="chat-command-help" aria-label="Commands">
      <div className="chat-command-help-head"><strong>Commands</strong>
        <button type="button" className="icon" aria-label="Close the command list" onClick={() => { setHelp(false); input.current?.focus(); }}>×</button></div>
      <p className="muted">Type a command and send it. Other text that starts with / is sent as a message. Start with // to send a message that starts with /.</p>
      <dl>{commands().map(spec => <div key={spec.name}><dt>{spec.usage || '/' + spec.name}{spec.aliases ? `, /${spec.aliases.join(', /')}` : ''}</dt><dd>{spec.summary}</dd></div>)}</dl>
      {skills.length > 0 && <><h3 className="chat-command-help-skills">Skills of this agent</h3>
        <p className="muted">Type / and a skill name, and optionally more text, to ask the agent to use that skill.</p>
        <dl aria-label="Skill commands">{skills.map(spec => <div key={spec.name}><dt>{'/' + spec.name}</dt><dd>{skillMark(spec) + '. '}{spec.summary}</dd></div>)}</dl></>}</section>}
    {listOpen && <ul id="chat-commands" className="chat-commands promptbar-menu" role="listbox" aria-label="Commands">
      {matches.map(spec => <li key={spec.name} id={'chat-command-' + spec.name} role="option" aria-selected={spec === highlighted}
        className={spec === highlighted ? 'active' : undefined}
        onMouseDown={event => event.preventDefault()} onClick={() => choose(spec)}>
        <span className="chat-command-name">{spec.usage || '/' + spec.name}</span>
        {spec.skill && <span className={'chat-command-tag' + (spec.attaches ? ' attaches' : '')}>{skillMark(spec)}</span>}
        <span className="chat-command-summary" title={summaryText(spec)}>{summaryText(spec)}</span></li>)}</ul>}
    {modelOpen && modelPicker && modelChoices.length >= 2 && <div id="model-picker" className="promptbar-model-menu" role="listbox" aria-label="Choose a model"
      style={{left: modelPos.left, bottom: modelPos.bottom}}>
      {modelChoices.length > 5 && <div className="model-picker-search">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>
        </svg>
        <input ref={modelSearchRef} type="search" value={modelQuery} aria-label="Search models" placeholder="Search models…"
          onChange={e => { setModelQuery(e.target.value); setModelHovered(e.target.value.trim() ? 0 : null); }}
          onKeyDown={e => {
            if (e.key === 'ArrowDown' && rankedModels.length) { e.preventDefault(); setModelHovered(prev => ((prev ?? (modelIndex >= 0 ? modelIndex : -1)) + 1) % rankedModels.length); }
            else if (e.key === 'ArrowUp' && rankedModels.length) { e.preventDefault(); setModelHovered(prev => ((prev ?? (modelIndex >= 0 ? modelIndex : 0)) - 1 + rankedModels.length) % rankedModels.length); }
            else if (e.key === 'Enter' && rankedModels.length) {
              e.preventDefault();
              const idx = modelHovered !== null && modelHovered < rankedModels.length ? modelHovered : Math.max(0, modelIndex);
              modelRowRefs.current[idx]?.click();
            }
          }}/>
      </div>}
      <div ref={modelListRef} className="promptbar-model-list" onMouseLeave={() => setModelHovered(null)}>
        <span aria-hidden="true" className="promptbar-glide"
          style={{top: modelBox?.top ?? 0, height: modelBox?.height ?? 0, opacity: modelBox && modelHovered !== null ? 1 : 0}}/>
        {rankedModels.map(({item: choice, matched}, index) => {
          const displayName = modelOptionLabel(choice);
          const labelWithDefault = displayName + (choice.key === modelPicker.default ? ' (default)' : '');
          return <button key={choice.key} type="button" role="option" aria-selected={(modelPending ?? modelPicker.current) === choice.key}
            aria-label={labelWithDefault + (badgeText(choice, 'word') ? ', ' + badgeText(choice, 'word') : '')}
            ref={el => { modelRowRefs.current[index] = el; }} disabled={modelBusy || offline}
            className={'promptbar-model-row' + (!matched ? ' is-dimmed' : '')}
            onMouseDown={event => event.preventDefault()} onMouseEnter={() => setModelHovered(index)}
            onClick={async () => {
              if (choice.key === modelPicker.current) { setModelOpen(false); input.current?.focus(); return; }
              const ok = await pickModel(choice.key);
              if (ok) { setModelOpen(false); input.current?.focus(); }
            }}>
            {anyModelLogo && <span className="model-option-logo"><PickerModelLogo picker={modelPicker} modelKey={choice.key}/></span>}
            <span className="promptbar-model-row-body">
              <span className="promptbar-model-row-top">
                <span className="promptbar-model-row-name" title={labelWithDefault}>{labelWithDefault}</span>
              </span>
              <span className="promptbar-model-row-meta">{choice.tier && <CostTier tier={choice.tier} rates={choice.rates}/>}<Badge model={choice} place="meta"/></span>
            </span>
            <span className={'promptbar-model-row-check' + ((modelPending ?? modelPicker.current) === choice.key ? ' on' : '')} aria-hidden="true">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6L9 17l-5-5"/></svg>
            </span>
          </button>;
        })}
      </div>
      {modelNotice && <p className="promptbar-model-note" role="status">{modelNotice}</p>}
      {modelPicker.choice_dropped && <p className="promptbar-model-note" role="status">The model you chose for this agent is no longer allowed, so it uses the default.</p>}
      {extensionText('model.picker-note') && <p className="promptbar-model-note">{extensionText('model.picker-note')}</p>}
      {modelPending && <p className="promptbar-model-note" role="status">Saving model choice…</p>}
    </div>}
    {notice && <p key={notice.text + notice.tone} className={'chat-command-notice ' + notice.tone} aria-hidden="true"><NoticeMark tone={notice.tone}/>{notice.text}</p>}
    {startNote && <p id="chat-computer-start" className={'chat-command-notice' + (startNote.refused ? ' refused' : '')} role="status">
      <NoticeMark tone={startNote.refused ? 'refused' : 'info'}/>{startNote.text}</p>}
    {notice?.action && <button type="button" className="secondary small-button chat-command-action" disabled={busy || offline}
      onClick={async () => {
        const action = notice.action!;
        setBusy(true);
        try { setNotice(answered(await action.run())); }
        catch (error) { setNotice({text: error instanceof Error && error.message ? error.message : `${action.label} did not work.`, tone: 'refused'}); }
        finally { setBusy(false); }
      }}>{notice.action.label}</button>}
    <div ref={setDictationSlot} className="composer-dictation-slot"/>
    <form id="chat-form" className={'composer promptbar' + (dropping ? ' dropping' : '') + (expanded ? ' expanded' : '')} onSubmit={event => {event.preventDefault(); void send();}}>
      <span ref={measureRef} aria-hidden="true" className="promptbar-measure">{text}</span>
      <input ref={picker} id="chat-attach" type="file" accept={ATTACHMENT_ACCEPT} multiple hidden onChange={e => attach(e.target.files)}/>
      {files.length > 0 && <ul className="composer-attachments" aria-label="Attached files">{files.map(file => <li key={file.name + file.size} className="chip">
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></svg>
        <span>{file.name}</span> <small className="muted">{sizeLabel(file.size)}</small>
        <button type="button" className="icon" aria-label={`Remove ${file.name}`} onClick={() => setFiles(files.filter(item => item !== file))}>×</button></li>)}</ul>}
      <div ref={controlsRef} className="promptbar-controls">
        <button id="attach-file" className="icon promptbar-btn promptbar-attach" type="button" title="Attach files (up to 64 MiB each)" aria-label="Attach files"
          disabled={disabled || busy || offline} onClick={() => picker.current?.click()}>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"><path d="M12 5v14M5 12h14"/></svg>
        </button>
        <div className="composer-field promptbar-field">
          <p id="chat-command-status" className="visually-hidden" role="status" aria-live="polite">{(notice && !(notice.tone === 'success' && listOpen) ? notice.text : '') || (listOpen ? `${matches.length} ${matches.length === 1 ? 'command matches' : 'commands match'}. Use the arrow keys to choose.` : '')}</p>
          <label htmlFor="chat-text" className="visually-hidden">Message</label>
          <textarea ref={input} id="chat-text" rows={1} maxLength={TEXT_LIMIT} placeholder={dropping ? 'Drop files to attach' : isVoiceListening ? 'listening...' : 'Message your agent'} disabled={disabled} value={text}
            // ADR 0202: a multi-line field keeps the textbox role; the list is announced through these and the status.
            aria-autocomplete="list" aria-controls={listOpen ? 'chat-commands' : undefined}
            aria-activedescendant={highlighted ? 'chat-command-' + highlighted.name : undefined} aria-describedby="chat-command-status"
            onChange={e => {stopReading(); clearDictationNotice(); if (whole.current || replaced(draft.current, e.target.value)) dictated.current = false; whole.current = false; pruneActivePastes(e.target.value); change(e.target.value); recall.current = null; setDismissed(false); setActive(0); if (notice && notice.tone !== 'success') setNotice(null);
              const typed = e.target.value.trimStart();
              const space = typed.search(/\s/);
              const notesCommand = space === -1
                ? typed.startsWith('/') && ('/memory'.startsWith(typed) || '/remember'.startsWith(typed))
                : typed.slice(0, space) === '/memory' || typed.slice(0, space) === '/remember';
              if (accepting && typed && !notesCommand) actions.warmup?.();}}
            onPaste={e => {
              // Files on the clipboard attach; any text on it still pastes as text, while it fits.
              const pastedFiles = Array.from(e.clipboardData?.files ?? []);
              const pastedText = e.clipboardData?.getData('text/plain') ?? '';
              if (pastedText && !pasteFits(e.currentTarget, pastedText, TEXT_LIMIT)) {
                e.preventDefault();
                attachPastedText(e.currentTarget, pastedText, pastedFiles.map(pasted));
                return;
              }
              if (!pastedFiles.length || !accepting) return;
              if (!pastedText) e.preventDefault();
              attach(pastedFiles.map(pasted));
            }}
            onKeyDown={e => {
              if (e.nativeEvent.isComposing) return;
              if ((e.key === 'Backspace' || e.key === 'Delete') && !e.shiftKey && !e.altKey && !e.ctrlKey && !e.metaKey) {
                const field = e.currentTarget, caret = field.selectionStart;
                if (caret === field.selectionEnd) {
                  const livePastes = getActivePastes();
                  const hit = livePastes.length ? findPasteMarkers(field.value).find(m =>
                    livePastes.some(entry => entry.marker === m.marker)
                    && (e.key === 'Backspace' ? caret > m.start && caret <= m.end : caret >= m.start && caret < m.end)) : undefined;
                  if (hit) {
                    e.preventDefault();
                    field.setSelectionRange(hit.start, hit.end);
                    let deleted = false;
                    if (typeof document.execCommand === 'function') {
                      try { deleted = document.execCommand('delete', false); } catch { deleted = false; }
                    }
                    const next = deleted ? field.value : field.value.slice(0, hit.start) + field.value.slice(hit.end);
                    pendingCaret.current = hit.start;
                    setActivePastes(getActivePastes().filter(entry => entry.marker !== hit.marker || next.includes(entry.marker)));
                    recall.current = null; setDismissed(false); setActive(0);
                    if (notice && notice.tone !== 'success') setNotice(null);
                    change(next);
                    return;
                  }
                }
              }
              if (listOpen && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
                e.preventDefault();
                const at = matches.indexOf(highlighted!), step = e.key === 'ArrowDown' ? 1 : -1;
                setActive((at + step + matches.length) % matches.length);
                return;
              }
              // Up on the first line goes to the message sent before; Down on the last line comes back.
              if ((e.key === 'ArrowUp' || e.key === 'ArrowDown') && !e.shiftKey && !e.altKey && !e.ctrlKey && !e.metaKey) {
                const field = e.currentTarget, caret = field.selectionStart;
                if (caret === field.selectionEnd && (e.key === 'ArrowUp' ? !field.value.slice(0, caret).includes('\n')
                    : recall.current && !field.value.slice(caret).includes('\n'))) {
                  e.preventDefault(); recallSent(e.key === 'ArrowUp' ? -1 : 1); return;
                }
              }
              if (listOpen && e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); setDismissed(true); return; }
              // Enter or Tab chooses the highlighted command; Enter on a whole command name sends it.
              if (listOpen && highlighted && (e.key === 'Tab' && !e.shiftKey || e.key === 'Enter' && !e.shiftKey)
                  && ![highlighted.name, ...(highlighted.aliases || [])].some(name => text.trim() === '/' + name)) { e.preventDefault(); choose(highlighted); return; }
              if (e.key === 'Enter' && !e.shiftKey) {e.preventDefault(); void send();}
            }}/>
        </div>
        {modelPicker?.current && <span className="promptbar-model-wrap">
          <button ref={modelBtnRef} type="button" className="promptbar-model-btn"
            aria-expanded={modelChoices.length >= 2 ? modelOpen : undefined}
            aria-controls={modelChoices.length >= 2 ? 'model-picker' : undefined}
            aria-label={modelChoices.length >= 2 ? `Choose model (${currentModelName})` : currentModelName}
            title={currentModelTitle}
            disabled={disabled || offline || modelBusy}
            onClick={() => {
              if (modelChoices.length >= 2) setModelOpen(open => !open);
              else window.dispatchEvent(new Event('platform:bot-edit'));
            }}>
            <PickerModelLogo picker={modelPicker}/>
            <span className="promptbar-model-name">{currentModelName}{modelPicker.choice_dropped ? ' · default' : ''}</span>
            <Badge model={modelPicker} place="compact"/>
            {modelChoices.length >= 2 && <svg className="promptbar-chevron" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>}
          </button>
        </span>}
        {/* ADR 0305: the transcript joins the draft for review. With the member's send on release it is sent after a
            wait. A transcript that reads as a command waits for Send (ADR 0202). */}
        {!roomOpen && <MicButton disabled={disabled || busy || offline} draft={shown} draftRef={draft} subscribeDraft={subscribeDraft} attached={files}
          turnRunning={Boolean((running === 'queued' || running === 'admitted') && actions.stop)}
          statusSlot={dictationSlot}
          onStatus={onMicStatus}
          onInterrupt={onMicInterrupt}
          onWarmup={onMicWarmup}
          onText={onMicText} onSend={onMicSend}/>}
        {/* While a turn runs, Stop morphs in place of Send. If the user types a follow-up,
            Stop stays beside Send; Enter never stops a turn. */}
        <span className="promptbar-actions">
          {running && actions.stop && !!text.trim() && <button id="stop-chat" type="button" className={'promptbar-action-btn is-stop secondary' + (waiting && running === 'queued' ? ' is-waiting' : '')}
            disabled={offline || stopping || running === 'canceling'}
            title={waiting && running === 'queued' ? 'Cancel the waiting turn' : 'Stop the running turn'} aria-label={running === 'canceling' || stopping ? 'Stopping…' : 'Stop'}
            onMouseDown={event => event.preventDefault()}
            onClick={() => { void stopTurn(); }}>
            <svg className="action-stop-icon" width="16" height="16" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
              <rect x="4" y="4" width="16" height="16" rx="2.8" fill="currentColor"/>
            </svg>
          </button>}
          {(() => {
            const isStop = Boolean((running || busy) && actions.stop && !text.trim());
            const isWaiting = isStop && waiting && running === 'queued';
            const stopDisabled = offline || stopping || running === 'canceling' || (!running && busy);
            const sendTitle = running === 'admitted' ? 'Send follow-up' : 'Send';
            return <button id={isStop ? 'stop-chat' : 'send-chat'} type={isStop ? 'button' : 'submit'}
              className={'promptbar-action-btn' + (isStop ? ' is-stop' + (isWaiting ? ' is-waiting' : '') : canSend ? ' ready' : '')}
              title={isStop ? (isWaiting ? 'Cancel the waiting turn' : 'Stop the running turn') : sendTitle}
              aria-label={isStop ? (running === 'canceling' || stopping ? 'Stopping…' : 'Stop') : 'Send'}
              disabled={isStop ? stopDisabled : !canSend}
              onMouseDown={isStop ? event => event.preventDefault() : undefined}
              onClick={isStop ? () => { void stopTurn(); } : undefined}>
              <svg className="action-send-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
                <path d="M21.5 2.5L10.5 13.5M21.5 2.5l-7 19-4-8-8-4 19-7z"/>
              </svg>
              <svg className="action-stop-icon" width="16" height="16" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
                <rect x="4" y="4" width="16" height="16" rx="2.8" fill="currentColor"/>
              </svg>
            </button>;
          })()}
        </span>
      </div>
    </form>
  </div>;
});
export function mountComposer(container: HTMLElement, actions: Actions) {
  // Replace the old shell's empty/disabled form as part of matched-asset adoption.
  const host = document.createElement('div'); host.id = 'chat-composer'; container.replaceWith(host);
  const standaloneNewChat = !document.getElementById('overview') && !document.getElementById('reset-bot-context');
  const root = createRoot(host, CONTENT_FREE_ROOT), ref = createRef<Handle>();
  let availability: {disabled: boolean; canCreate: boolean; running: RunningTurn; runningRun: string | null; waiting: boolean} = {disabled: true, canCreate: false, running: null, runningRun: null, waiting: false};
  setNewChatState({canCreate: false, creating: false, create: actions.create});
  const render = () => root.render(<>{standaloneNewChat && <NewChatButton/>}<RegionBoundary name="The message box"><Composer ref={ref} actions={actions} {...availability}/></RegionBoundary></>);
  flushSync(render);
  return {
    setAvailability(next: Partial<typeof availability>) {
      if (Object.entries(next).every(([key, value]) => availability[key as keyof typeof availability] === value)) return;
      const syncDisabled = 'disabled' in next && next.disabled !== availability.disabled;
      availability = {...availability, ...next};
      if ('canCreate' in next) setNewChatState({canCreate: availability.canCreate});
      if (syncDisabled) flushSync(render); else render();
    },
    // A stopped message box has no handle; the controller goes on without it.
    setDraft(text: string) {ref.current?.draft(text);},
    showDraft(text: string, spoken = false) {ref.current?.show(text, spoken);},
    getDraft() {return host.querySelector('textarea')?.value ?? '';},
    hasDraft() {return !!host.querySelector('textarea')?.value.trim();},
    clearFiles() {ref.current?.clearFiles();},
    setConversation(id: string | null, adoptUnsaved = false) {ref.current?.setConversation(id, adoptUnsaved);},
    focus() {ref.current?.focus();},
    submit(text?: string, options?: SubmitOptions): Promise<boolean> {return ref.current?.submit(text, options) ?? Promise.resolve(false);},
    showStart(note: StartNote) {ref.current?.start(note);},
    showNotice(text: string) {ref.current?.notice(text);},
  };
}
