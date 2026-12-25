/* Custom agent selector matching ModelSelect (avatar tile, gliding highlight, search, portal positioning). */
import {useEffect, useLayoutEffect, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import {useAccents} from '../bot-accents';
import {BotIcon} from '../bot-icon';
import {rankAgentChoices, type OwnBot} from './types';

export function AgentSelect({
  agents,
  value,
  disabled = false,
  ariaLabel,
  placeholder = 'Choose an agent',
  onChange,
}: {
  agents: OwnBot[];
  value: string;
  disabled?: boolean;
  ariaLabel: string;
  placeholder?: string;
  onChange: (id: string) => void;
}) {
  const accent = useAccents();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [hovered, setHovered] = useState<number | null>(null);
  const [box, setBox] = useState<{top: number; height: number} | null>(null);
  const [pos, setPos] = useState<{left: number; width: number; top?: number; bottom?: number}>({left: 0, width: 250, top: 0});
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const rowRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const q = query.trim().toLowerCase();
  const ranked = rankAgentChoices(agents, query);
  const selected = agents.find(item => item.id === value) ?? null;
  const selectedRankedIndex = ranked.findIndex(entry => entry.item.id === value);
  const activeIndex = hovered !== null && hovered < ranked.length
    ? hovered
    : (q ? 0 : (selectedRankedIndex >= 0 ? selectedRankedIndex : 0));

  useLayoutEffect(() => {
    if (!open || !ranked.length) { setBox(null); return; }
    const target = rowRefs.current[activeIndex];
    if (target) setBox({top: target.offsetTop, height: target.offsetHeight});
    else setBox(null);
  }, [open, activeIndex, ranked.length, q]);

  useLayoutEffect(() => {
    if (open && listRef.current) listRef.current.scrollTop = 0;
  }, [open, q]);

  useLayoutEffect(() => {
    if (!open || !triggerRef.current) return;
    const place = () => {
      const rect = triggerRef.current?.getBoundingClientRect();
      if (!rect) return;
      const estimatedH = Math.min(220, agents.length * 46 + (agents.length > 5 ? 44 : 10));
      const fitsBelow = rect.bottom + 6 + estimatedH <= window.innerHeight - 12;
      const width = Math.max(rect.width, 250);
      const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
      setPos({
        left,
        width,
        ...(fitsBelow ? {top: rect.bottom + 6} : {bottom: window.innerHeight - rect.top + 6}),
      });
    };
    place();
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  }, [open, agents.length]);

  const navRef = useRef({ranked, activeIndex, selectedRankedIndex, onChange});
  navRef.current = {ranked, activeIndex, selectedRankedIndex, onChange};

  useEffect(() => {
    if (!open) { setHovered(null); setQuery(''); return; }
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
      const {ranked: list, activeIndex: currentIdx, selectedRankedIndex: selIdx, onChange: commit} = navRef.current;
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setOpen(false); triggerRef.current?.focus(); }
      else if (event.key === 'ArrowDown' && list.length) {
        event.preventDefault();
        setHovered(prev => {
          const next = ((prev ?? (selIdx >= 0 ? selIdx : -1)) + 1) % list.length;
          rowRefs.current[next]?.scrollIntoView({block: 'nearest'});
          return next;
        });
      } else if (event.key === 'ArrowUp' && list.length) {
        event.preventDefault();
        setHovered(prev => {
          const next = ((prev ?? (selIdx >= 0 ? selIdx : 0)) - 1 + list.length) % list.length;
          rowRefs.current[next]?.scrollIntoView({block: 'nearest'});
          return next;
        });
      } else if (event.key === 'Enter' && list[currentIdx]) {
        event.preventDefault(); commit(list[currentIdx].item.id); setOpen(false); triggerRef.current?.focus();
      }
    };
    document.addEventListener('pointerdown', onPointer);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('pointerdown', onPointer);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  return <div className="model-select agent-select">
    <button ref={triggerRef} type="button" className={'model-select-trigger agent-select-trigger' + (open ? ' is-open' : '')}
      disabled={disabled} aria-label={ariaLabel} aria-haspopup="listbox" aria-expanded={open}
      onClick={() => setOpen(v => !v)}>
      {selected ? <>
        <span className="avatar small room-tile agent-select-avatar" aria-hidden="true" data-accent={accent(selected.id)}>
          <BotIcon icon={selected.icon} name={selected.name}/>
        </span>
        <span className="model-select-label">
          <span className="model-select-name">{selected.name}</span>
          {selected.default && <span className="model-select-default">default</span>}
        </span>
      </> : <>
        <svg className="agent-select-placeholder-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <rect x="4" y="7" width="16" height="12" rx="3"/><path d="M12 3v4"/><circle cx="9.5" cy="13" r="1" fill="currentColor" stroke="none"/><circle cx="14.5" cy="13" r="1" fill="currentColor" stroke="none"/>
        </svg>
        <span className="model-select-placeholder">{placeholder}</span>
      </>}
      <svg className={'model-select-chev' + (open ? ' is-open' : '')} width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="m6 9 6 6 6-6"/>
      </svg>
    </button>
    {open && typeof document !== 'undefined' && createPortal(
      <div ref={menuRef} className="model-select-menu agent-select-menu" role="listbox" aria-label={ariaLabel}
        style={{left: pos.left, width: pos.width, top: pos.top, bottom: pos.bottom}}>
        {agents.length > 5 && <div className="model-picker-search">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>
          </svg>
          <input ref={searchRef} type="search" value={query} aria-label="Search agents" placeholder="Search agents…"
            onChange={e => { setQuery(e.target.value); setHovered(e.target.value.trim() ? 0 : null); }}/>
        </div>}
        <div ref={listRef} className="model-select-list" onMouseLeave={() => setHovered(null)}>
          {box && <div className="model-select-highlight" aria-hidden="true" style={{transform: `translateY(${box.top}px)`, height: box.height}}/>}
          {ranked.map(({item, matched}, idx) => {
            const isCurrent = item.id === value;
            const blurb = item.instructions?.trim().replace(/\s+/g, ' ');
            return <button key={item.id} ref={el => { rowRefs.current[idx] = el; }} type="button" role="option"
              aria-selected={isCurrent} className={'model-select-option' + (isCurrent ? ' is-selected' : '') + (!matched ? ' is-dimmed' : '')}
              onMouseEnter={() => setHovered(idx)}
              onClick={() => { onChange(item.id); setOpen(false); triggerRef.current?.focus(); }}>
              <span className="avatar small room-tile agent-select-avatar" aria-hidden="true" data-accent={accent(item.id)}>
                <BotIcon icon={item.icon} name={item.name}/>
              </span>
              <span className="model-select-option-body">
                <span className="model-select-option-top">
                  <span className="model-select-option-name">{item.name}</span>
                  {item.default && <span className="model-select-default">default</span>}
                </span>
                {blurb && <span className="model-select-option-meta agent-select-option-meta">{blurb}</span>}
              </span>
              <span className={'model-select-check' + (isCurrent ? ' on' : '')} aria-hidden="true">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6 9 17l-5-5"/></svg>
              </span>
            </button>;
          })}
        </div>
      </div>,
      document.body,
    )}
  </div>;
}
