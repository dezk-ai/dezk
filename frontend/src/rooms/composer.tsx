/* Room composer: unified promptbar matching the Agents tab, with compact agent picker popover and voice dictation. */
import {useEffect, useLayoutEffect, useRef, useState} from 'react';
import {useAccents} from '../bot-accents';
import {BotIcon} from '../bot-icon';
import {MicButton} from '../dictation';
import {ASKED_PER_POST, headerParts, type Post, type Room, type ThreadBot} from './types';

const NO_FILES: File[] = [];

export type RoomComposerProps = {
  room: Room;
  token: string;
  state: unknown;
  bots: ThreadBot[];
  targets: string[];
  limit: number;
  text: string;
  busy: boolean;
  error: string;
  quote: Post | null;
  checklist: boolean;
  remembered: boolean;
  onSetText: (text: string) => void;
  onSetQuote: (quote: Post | null) => void;
  onSetChecklist: (open: boolean) => void;
  onChoose: (id: string) => void;
  onToggle: (id: string) => void;
  onSend: () => void;
};

export function RoomComposer({
  room, token, state, bots, targets, limit, text, busy, error, quote, checklist,
  onSetText, onSetQuote, onSetChecklist, onToggle, onSend,
}: RoomComposerProps) {
  const accent = useAccents();
  const anchorRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const controlsRef = useRef<HTMLDivElement>(null);
  const measureRef = useRef<HTMLSpanElement>(null);
  const pickerBtnRef = useRef<HTMLButtonElement>(null);
  const textRef = useRef(text);
  textRef.current = text;
  const [expanded, setExpanded] = useState(false);
  const [menuPos, setMenuPos] = useState<{left: number; bottom: number} | null>(null);
  const [draftEpoch, setDraftEpoch] = useState(0);

  useEffect(() => { setDraftEpoch(n => n + 1); }, [room.id]);

  useLayoutEffect(() => {
    const field = inputRef.current;
    if (!field) return;
    const controls = controlsRef.current, measure = measureRef.current;
    if (controls && measure && controls.clientWidth > 0) {
      const pickerWidth = pickerBtnRef.current ? pickerBtnRef.current.offsetWidth + 4 : 0;
      const fixedControlsWidth = 28 * 2 + pickerWidth + 24;
      const inlineInputWidth = controls.clientWidth - fixedControlsWidth;
      const needsFullWidth = text.includes('\n') || (inlineInputWidth > 0 && measure.offsetWidth + 12 > inlineInputWidth);
      if (needsFullWidth !== expanded) setExpanded(needsFullWidth);
    }
    field.style.height = '0px';
    const contentHeight = field.scrollHeight;
    field.style.height = Math.min(Math.max(contentHeight, 28), 140) + 'px';
    field.style.overflowY = contentHeight > 140 ? 'auto' : 'hidden';
  }, [text, expanded, room.id, targets.length, bots.length]);

  useLayoutEffect(() => {
    if (!checklist || !anchorRef.current || !pickerBtnRef.current) return;
    const anchorRect = anchorRef.current.getBoundingClientRect();
    const triggerRect = pickerBtnRef.current.getBoundingClientRect();
    const menuWidth = Math.min(300, window.innerWidth - 24);
    const alignedLeft = triggerRect.right - anchorRect.left - menuWidth;
    setMenuPos({
      left: Math.max(8 - anchorRect.left, Math.min(alignedLeft, anchorRect.width - menuWidth)),
      bottom: anchorRect.bottom - triggerRect.top + 8,
    });
  }, [checklist, expanded, targets.length, bots.length]);

  useEffect(() => {
    if (!checklist) return;
    const close = (event: PointerEvent) => {
      if (!(event.target as Element | null)?.closest('.room-agent-picker-wrap, .room-agent-menu')) onSetChecklist(false);
    };
    const esc = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { onSetChecklist(false); inputRef.current?.focus(); }
    };
    document.addEventListener('pointerdown', close);
    document.addEventListener('keydown', esc);
    return () => { document.removeEventListener('pointerdown', close); document.removeEventListener('keydown', esc); };
  }, [checklist, onSetChecklist]);

  const owned = (bot: ThreadBot) => room.bots.some(item => item.id === bot.id && item.mine);
  const chip = (bot: ThreadBot) => owned(bot) ? (bot.name ? `${bot.name} (yours)` : 'Your agent')
    : bot.name ? `${bot.name} (${bot.owner_name}'s)` : `${bot.owner_name}'s agent`;
  const tile = (bot: ThreadBot, name: string) => <span className="avatar small room-tile" aria-hidden="true"
    data-accent={accent(bot.bot)}><BotIcon icon={bot.icon} name={name}/></span>;
  const selectedBots = targets.map(id => bots.find(b => b.id === id)).filter((b): b is ThreadBot => Boolean(b));
  const firstTarget = selectedBots[0] ?? null;

  // `@` picks a room agent from the floating mention menu.
  const mention = /(^|\s)@([^\s@]*)$/.exec(text);
  const matches = mention ? bots.filter(bot => (bot.name || bot.owner_name).toLowerCase().startsWith(mention[2].toLowerCase())).slice(0, 6) : [];
  const pick = (bot: ThreadBot) => {
    if (!targets.includes(bot.id)) onToggle(bot.id);
    onSetText(text.slice(0, mention!.index + mention![1].length));
  };

  const canSend = !busy && !!text.trim() && !!token && !(!!quote && !targets.length);
  const sendLabel = targets.length || quote ? `Send · ask ${Math.max(targets.length, 1)}` : 'Post';
  const pickerLabel = selectedBots.length === 1
    ? (firstTarget!.name || (owned(firstTarget!) ? 'Your agent' : `${firstTarget!.owner_name}'s agent`))
    : selectedBots.length > 1 ? `${selectedBots.length} agents` : 'Room only';
  const placeholder = selectedBots.length === 1
    ? `Ask ${firstTarget!.name || firstTarget!.owner_name}…`
    : selectedBots.length > 1 ? `Ask ${selectedBots.length} agents…` : `Message ${room.name}`;

  return <div ref={anchorRef} className="promptbar-anchor room-promptbar-host">
    {bots.length > 0 && checklist && <div id="room-ask-list" className="promptbar-model-menu room-agent-menu"
      role="group" aria-label={`Ask agents · up to ${limit}`}
      style={menuPos ? {left: `${menuPos.left}px`, bottom: `${menuPos.bottom}px`} : undefined}>
      <div className="promptbar-model-list">
        {bots.map(bot => {
          const on = targets.includes(bot.id), full = !on && targets.length >= limit && !quote;
          const name = bot.name || (owned(bot) ? 'Your agent' : `${bot.owner_name}'s agent`);
          const ownerNote = owned(bot) ? 'yours' : `${bot.owner_name}'s`;
          return <button key={bot.id} type="button" role="checkbox" aria-checked={on} aria-label={chip(bot)}
            className={'promptbar-model-row room-ask-option' + (on ? ' on' : '') + (full ? ' full' : '')}
            disabled={full} title={full ? `Up to ${ASKED_PER_POST} agents; remove one first` : undefined}
            onMouseDown={e => e.preventDefault()} onClick={() => onToggle(bot.id)}>
            {tile(bot, bot.name || bot.owner_name)}
            <span className="promptbar-model-row-body">
              <span className="promptbar-model-row-top">
                <span className="promptbar-model-row-name">{name}</span>
              </span>
              <span className="promptbar-model-row-meta">{ownerNote}</span>
            </span>
            <span className={'promptbar-model-row-check' + (on ? ' on' : '')} aria-hidden="true">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6L9 17l-5-5"/></svg>
            </span>
          </button>;
        })}
      </div>
      {targets.length >= limit && !quote && <p className="promptbar-model-note" role="status">Up to {ASKED_PER_POST} agents a post. Clear one to choose another.</p>}
    </div>}
    {matches.length > 0 && <ul className="room-mentions promptbar-menu" role="listbox" aria-label="Agents">{matches.map(bot =>
      <li key={bot.id} role="option" aria-selected={false}><button type="button" className="quiet" onClick={() => pick(bot)}>{tile(bot, bot.name || bot.owner_name)}{chip(bot)}</button></li>)}</ul>}
    <form id="room-composer"
      className={'composer promptbar room-composer' + (targets.length ? ' asking' : '') + (expanded ? ' expanded' : '')}
      onSubmit={e => { e.preventDefault(); onSend(); }}
      onMouseDown={e => { if (document.activeElement?.id === 'room-text' && (e.target as Element).closest('button, .room-ask-option')) e.preventDefault(); }}>
      <span ref={measureRef} aria-hidden="true" className="promptbar-measure">{text}</span>
      {quote && <div className="room-quote-draft small" role="status">
        <span>Asking about {quote.author_name}'s answer</span>
        <button type="button" className="icon" aria-label="Remove quote" onClick={() => onSetQuote(null)}>×</button>
      </div>}
      <div ref={controlsRef} className="promptbar-controls">
        <div className="composer-field promptbar-field">
          <label htmlFor="room-text" className="visually-hidden">Message to {room.name}</label>
          <textarea ref={inputRef} id="room-text" rows={1} maxLength={8000} value={text} onChange={e => onSetText(e.target.value)}
            placeholder={placeholder} disabled={!token}
            onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); onSend(); } }}/>
        </div>
        {bots.length > 0 && <span className="promptbar-model-wrap room-agent-picker-wrap">
          <button ref={pickerBtnRef} type="button"
            className={'promptbar-model-btn room-ask-toggle' + (targets.length ? ' on' : '')}
            aria-expanded={checklist} aria-controls="room-ask-list"
            aria-label={`Ask agents (${targets.length})`}
            title={targets.length ? `Asking ${selectedBots.map(chip).join(', ')}` : 'Choose agents to ask'}
            onClick={() => onSetChecklist(!checklist)}>
            {firstTarget && selectedBots.length === 1 && tile(firstTarget, firstTarget.name || firstTarget.owner_name)}
            <span className="promptbar-model-name">{pickerLabel}</span>
            <svg className="promptbar-chevron" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>
          </button>
        </span>}
        <MicButton disabled={!token || busy} draft={draftEpoch} text={text} attached={NO_FILES}
          onText={spoken => {
            const before = textRef.current.trimEnd();
            onSetText(before ? before + ' ' + spoken : spoken);
            inputRef.current?.focus();
          }} onSend={() => onSend()}/>
        <span className="promptbar-actions">
          {(Composer => Composer && <Composer state={state} targets={targets}/>)(headerParts().Composer)}
          <button type="submit" className={'promptbar-action-btn' + (canSend ? ' ready' : '')}
            title={busy ? 'Sending…' : sendLabel} aria-label={sendLabel} disabled={!canSend}>
            <svg className="action-send-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
              <path d="M21.5 2.5L10.5 13.5M21.5 2.5l-7 19-4-8-8-4 19-7z"/>
            </svg>
          </button>
        </span>
      </div>
      {error && <p className="error room-composer-error" role="alert">{error}</p>}
    </form>
  </div>;
}
