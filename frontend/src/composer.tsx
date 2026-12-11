import {createRef, forwardRef, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState, useSyncExternalStore} from 'react';
import {ConfirmButton} from './confirm';
import {ATTACHMENT_ACCEPT} from './client';
import {sizeLabel} from './file-preview';
import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {useServiceUnavailable} from './service-health';
import type {StartNote} from './typing-start';
import {getMoment, setMoment} from './moment';
import {primeSpeech, stopReading} from './read-aloud';
import {MicButton} from './dictation';
import {PastNote} from './timeline';
import {commands, CommandRefused, type CommandAction, type CommandAnswer, attachSkill, done, parseCommand, runCommand, setCommandHandler, skillCommands, skillMark, skillMessage,
  subscribeSkillCommands, suggestions, type CommandSpec} from './chat-commands';

type Actions = {submit: (text: string, files?: File[], spoken?: boolean) => Promise<boolean>; create: () => Promise<void>; error: (message: string) => void; warmup?: () => void;
  stop?: () => Promise<void>; typed?: (text: string, spoken: boolean) => void};
/* The state of the open conversation's running turn, or null. While it runs, Stop takes the place of Send. */
export type RunningTurn = 'queued' | 'admitted' | 'canceling' | null;
const FILE_LIMIT = 64 * 1024 * 1024, FILES_PER_MESSAGE = 8;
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
type Handle = {draft: (text: string) => void; show: (text: string, spoken?: boolean) => void; clearFiles: () => void; focus: () => void; submit: (text?: string) => Promise<boolean>; start: (note: StartNote) => void};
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
const sentTexts: string[] = [];
function rememberSent(value: string) {
  if (sentTexts[sentTexts.length - 1] !== value) sentTexts.push(value);
  if (sentTexts.length > SENT_LIMIT) sentTexts.shift();
}
const Composer = forwardRef<Handle, {actions: Actions; disabled: boolean; canCreate: boolean; running?: RunningTurn}>(({actions, disabled, canCreate, running = null}, ref) => {
  const offline = useServiceUnavailable();
  const [text, setText] = useState(''), [busy, setBusy] = useState(false), [creating, setCreating] = useState(false);
  // ADR 0305: counts the drafts that the page swaps in (`show`), so a dictation stays with its own draft.
  const [shown, setShown] = useState(0);
  const [stopping, setStopping] = useState(false);
  const [files, setFiles] = useState<File[]>([]), [dropping, setDropping] = useState(false);
  const current = useRef<File[]>([]);
  current.current = files;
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
  const draft = useRef(''), pending = useRef(false), newPending = useRef(false), input = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  // The sent message shown by Up, and the draft that Down past the newest one gives back.
  const recall = useRef<{at: number; draft: string} | null>(null);
  function recallSent(step: -1 | 1) {
    const at = (recall.current?.at ?? sentTexts.length) + step;
    if (at < 0 || !recall.current && step > 0) return;
    const saved = recall.current?.draft ?? draft.current;
    recall.current = at < sentTexts.length ? {at, draft: saved} : null;
    caretToEnd.current = true;
    change(recall.current ? sentTexts[at] : saved); setDismissed(true);
  }
  // A recalled message puts the caret at its end, in the same render, so the next Up or Down sees it there.
  const caretToEnd = useRef(false);
  useLayoutEffect(() => {
    const field = input.current;
    if (!caretToEnd.current || !field) return;
    caretToEnd.current = false;
    field.selectionStart = field.selectionEnd = field.value.length;
  }, [text]);
  // ADR 0202: the command list, its highlighted row, the /help note, and the command status line.
  const [active, setActive] = useState(0), [dismissed, setDismissed] = useState(false), [help, setHelp] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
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
    for (const file of Array.from(list)) {
      if (file.size > FILE_LIMIT) { actions.error(`${file.name} is larger than 64 MiB.`); continue; }
      if (file.size === 0) { actions.error(`${file.name} is empty.`); continue; }
      if (chosen.length >= FILES_PER_MESSAGE) { actions.error('At most 8 files per message.'); break; }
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
  useLayoutEffect(() => {
    if (input.current) {input.current.style.height = 'auto'; input.current.style.height = Math.min(input.current.scrollHeight, 180) + 'px';}
  }, [text]);
  // Each change tells the page, which keeps the unsent text of each conversation; `show` restores one quietly.
  function change(value: string, quiet = false) { draft.current = value; if (!value) dictated.current = false; setText(value); if (!quiet) actions.typed?.(value, dictated.current); }
  // Whether the text was sent, so a Retry that could not send comes back.
  // `typed` is the field text that the sent text came from: a // escape sends one slash less.
  async function submit(value = draft.current, typed = value, spoken = false): Promise<boolean> {
    if (disabled || offline || pending.current || !value.trim()) return false;
    if (new TextEncoder().encode(value).length > 16384) { actions.error('Use at most 16 KiB of text.'); return false; }
    pending.current = true; setBusy(true);
    const attached = files;
    try {
      const sent = await actions.submit(value, attached, spoken);
      if (sent && draft.current === typed) { change(''); setFiles([]); }
      // ADR 0178: a message typed while viewing the past went to now; the page returns to live.
      if (sent && getMoment() !== null) setMoment(null);
      return sent;
    }
    catch { return false; }
    finally { pending.current = false; setBusy(false); }
  }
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
    if (parsed.kind === 'text') { setNotice(null); void submit(parsed.text, value, dictated.current).then(sent => { if (sent) rememberSent(value); }); return; }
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
      if (await submit(skillMessage(parsed.spec.name, parsed.argument), value)) {
        rememberSent(value);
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
      setNotice(answered(answer));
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
  useImperativeHandle(ref, () => ({draft: value => {dictated.current = false; change(value); if (!value) setFiles([]);}, show: (value, spoken = false) => { dictated.current = spoken && !!value; change(value, true); setShown(count => count + 1); }, clearFiles: () => setFiles([]), focus: () => input.current?.focus(), submit: value => {if (value !== undefined) change(value); return submit(value);},
    start: setStartNote}));
  return <><PastNote/><form id="chat-form" className={'composer' + (dropping ? ' dropping' : '')} onSubmit={event => {event.preventDefault(); void send();}}>
    <ConfirmButton id="reset-bot-context" className="icon composer-attach" label={<><span aria-hidden="true">↻</span><span className="composer-attach-word">New chat</span></>} title="New conversation (reset context)" ariaLabel="New conversation (reset context)"
      disabled={!canCreate || creating || offline} confirm="Start new conversation" cancel="Keep conversation"
      question="Start a new conversation? The agent starts fresh. This conversation moves to the agent's Past conversations, where you can reopen it."
      onConfirm={async () => {
        if (newPending.current) return;
        newPending.current = true; setCreating(true);
        try { await actions.create(); } finally { newPending.current = false; setCreating(false); }
      }}/>
    <input ref={picker} id="chat-attach" type="file" accept={ATTACHMENT_ACCEPT} multiple hidden onChange={e => attach(e.target.files)}/>
    <button id="attach-file" className="icon composer-attach" type="button" title="Attach files (up to 64 MiB each)" aria-label="Attach files"
      disabled={disabled || busy || offline} onClick={() => picker.current?.click()}><span aria-hidden="true">📎</span><span className="composer-attach-word">Attach</span></button>
    {files.length > 0 && <ul className="composer-attachments" aria-label="Attached files">{files.map(file => <li key={file.name + file.size} className="chip">
      <span>{file.name}</span> <small className="muted">{sizeLabel(file.size)}</small>
      <button type="button" className="icon" aria-label={`Remove ${file.name}`} onClick={() => setFiles(files.filter(item => item !== file))}>×</button></li>)}</ul>}
    {/* The owner (2026-10-22): the /help note spans the whole composer, on its own row above the field. */}
    {help && <section id="chat-command-help" className="chat-command-help" aria-label="Commands">
      <div className="chat-command-help-head"><strong>Commands</strong>
        <button type="button" className="icon" aria-label="Close the command list" onClick={() => { setHelp(false); input.current?.focus(); }}>×</button></div>
      <p className="muted">Type a command and send it. Other text that starts with / is sent as a message. Start with // to send a message that starts with /.</p>
      <dl>{commands().map(spec => <div key={spec.name}><dt>{spec.usage || '/' + spec.name}{spec.aliases ? `, /${spec.aliases.join(', /')}` : ''}</dt><dd>{spec.summary}</dd></div>)}</dl>
      {skills.length > 0 && <><h3 className="chat-command-help-skills">Skills of this agent</h3>
        <p className="muted">Type / and a skill name, and optionally more text, to ask the agent to use that skill.</p>
        <dl aria-label="Skill commands">{skills.map(spec => <div key={spec.name}><dt>{'/' + spec.name}</dt><dd>{skillMark(spec) + '. '}{spec.summary}</dd></div>)}</dl></>}</section>}
    {/* The owner (2026-10-19): no caption above the field; the field keeps its own label. */}
    <div className="composer-field">
    {listOpen && <ul id="chat-commands" className="chat-commands" role="listbox" aria-label="Commands">
      {matches.map(spec => <li key={spec.name} id={'chat-command-' + spec.name} role="option" aria-selected={spec === highlighted}
        className={spec === highlighted ? 'active' : undefined}
        onMouseDown={event => event.preventDefault()} onClick={() => choose(spec)}>
        <span className="chat-command-name">{spec.usage || '/' + spec.name}</span>
        {spec.skill && <span className={'chat-command-tag' + (spec.attaches ? ' attaches' : '')}>{skillMark(spec)}</span>}
        <span className="chat-command-summary" title={summaryText(spec)}>{summaryText(spec)}</span></li>)}</ul>}
    {notice && <p key={notice.text + notice.tone} className={'chat-command-notice ' + notice.tone} aria-hidden="true"><NoticeMark tone={notice.tone}/>{notice.text}</p>}
    {startNote && <p id="chat-computer-start" className={'chat-command-notice' + (startNote.refused ? ' refused' : '')} role="status">
      <NoticeMark tone={startNote.refused ? 'refused' : 'info'}/>{startNote.text}</p>}
    {/* A refusal may offer one control, such as Start computer; the member chooses it. */}
    {notice?.action && <button type="button" className="secondary small-button chat-command-action" disabled={busy || offline}
      onClick={async () => {
        const action = notice.action!;
        setBusy(true);
        try { setNotice(answered(await action.run())); }
        catch (error) { setNotice({text: error instanceof Error && error.message ? error.message : `${action.label} did not work.`, tone: 'refused'}); }
        finally { setBusy(false); }
      }}>{notice.action.label}</button>}
    <p id="chat-command-status" className="visually-hidden" role="status" aria-live="polite">{(notice && !(notice.tone === 'success' && listOpen) ? notice.text : '') || (listOpen ? `${matches.length} ${matches.length === 1 ? 'command matches' : 'commands match'}. Use the arrow keys to choose.` : '')}</p>
    <label htmlFor="chat-text" className="visually-hidden">Message</label>
    <textarea ref={input} id="chat-text" rows={1} maxLength={16384} placeholder={dropping ? 'Drop files to attach' : 'Message your agent'} disabled={disabled} value={text}
      // ADR 0202: a multi-line field keeps the textbox role; the list is announced through these and the status.
      aria-autocomplete="list" aria-controls={listOpen ? 'chat-commands' : undefined}
      aria-activedescendant={highlighted ? 'chat-command-' + highlighted.name : undefined} aria-describedby="chat-command-status"
      onChange={e => {stopReading(); if (whole.current || replaced(draft.current, e.target.value)) dictated.current = false; whole.current = false; change(e.target.value); recall.current = null; setDismissed(false); setActive(0); if (notice && notice.tone !== 'success') setNotice(null);
        if (accepting && e.target.value.trim()) actions.warmup?.();}}
      onPaste={e => {
        // Files on the clipboard attach; any text on it still pastes as text.
        const pastedFiles = Array.from(e.clipboardData?.files ?? []);
        if (!pastedFiles.length || !accepting) return;
        if (!e.clipboardData.getData('text/plain')) e.preventDefault();
        attach(pastedFiles.map(pasted));
      }}
      onKeyDown={e => {
        if (e.nativeEvent.isComposing) return;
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
      }}/></div>
    {/* While a turn runs, Stop is where Send was. A typed next message still sends with
        Send or Enter, and Stop stays beside it; Enter never stops a turn. */}
    {running && actions.stop && <button id="stop-chat" type="button" className={text.trim() ? 'secondary' : undefined}
      disabled={offline || stopping || running === 'canceling'} title="Stop the running turn"
      // On a phone the tabs come back when the message box loses focus, which moved Stop away before the release.
      onMouseDown={event => event.preventDefault()}
      onClick={async () => {
        setStopping(true);
        try { await actions.stop!(); }
        catch (error) { actions.error(error instanceof Error && error.message ? error.message : 'The turn could not be stopped.'); }
        finally { setStopping(false); }
      }}>{running === 'canceling' || stopping ? 'Stopping…' : 'Stop'}</button>}
    {/* ADR 0305: the transcript joins the draft for review. With the member's send on release it is sent after a
        wait. A transcript that reads as a command waits for Send (ADR 0202). */}
    <MicButton disabled={disabled || busy || offline} draft={shown} text={text} attached={files} onText={spoken => {
      const before = draft.current.trimEnd();
      dictated.current = true; change(before ? before + ' ' + spoken : spoken); input.current?.focus();
    }} onSend={() => {
      const value = draft.current;
      if (commandRunning.current || !value.trim()) return;
      primeSpeech(); setNotice(null); recall.current = null;
      void submit(value, value, dictated.current).then(sent => { if (sent) rememberSent(value); });
    }}/>
    {(!running || !actions.stop || !!text.trim()) && <button id="send-chat" type="submit" title="Send"
      aria-label="Send" disabled={disabled || busy || offline || !text.trim()}>Send</button>}
  </form></>;
});
export function mountComposer(container: HTMLElement, actions: Actions) {
  // Replace the old shell's empty/disabled form as part of matched-asset adoption.
  const host = document.createElement('div'); host.id = 'chat-composer'; container.replaceWith(host);
  const root = createRoot(host), ref = createRef<Handle>();
  let availability: {disabled: boolean; canCreate: boolean; running: RunningTurn} = {disabled: true, canCreate: false, running: null};
  const render = () => root.render(<Composer ref={ref} actions={actions} {...availability}/>);
  flushSync(render);
  return {
    setAvailability(next: Partial<typeof availability>) {
      if (Object.entries(next).every(([key, value]) => availability[key as keyof typeof availability] === value)) return;
      availability = {...availability, ...next}; flushSync(render);
    },
    setDraft(text: string) {ref.current!.draft(text);},
    showDraft(text: string, spoken = false) {ref.current!.show(text, spoken);},
    hasDraft() {return !!host.querySelector('textarea')?.value.trim();},
    clearFiles() {ref.current!.clearFiles();},
    focus() {ref.current!.focus();},
    submit(text?: string): Promise<boolean> {return ref.current!.submit(text);},
    showStart(note: StartNote) {ref.current?.start(note);},
  };
}
