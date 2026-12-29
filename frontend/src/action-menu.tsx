import {useEffect, useLayoutEffect, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import {ControlIcon, type ControlIconName} from './control-icons';

export type ActionMenuItem = {
  key: string;
  label: string;
  icon: ControlIconName;
  hint?: string;
  ariaLabel?: string;
  title?: string;
  disabled?: boolean;
  busy?: boolean;
  onClick: () => void;
};

export function ActionMenu({
  ariaLabel,
  items,
  busy = false,
  triggerClassName = 'secondary file-card-icon-action file-card-more',
  triggerLabel = 'More actions',
  menuClassName = 'file-card-menu',
}: {
  ariaLabel: string;
  items: ActionMenuItem[];
  busy?: boolean;
  triggerClassName?: string;
  triggerLabel?: string;
  menuClassName?: string;
}) {
  const trigger = useRef<HTMLButtonElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{top: number; left: number; maxHeight: number} | null>(null);
  const focusLast = useRef(false);
  const close = (restore = false) => {
    setPos(null);
    if (restore) trigger.current?.focus();
  };
  const place = () => {
    const rect = trigger.current?.getBoundingClientRect();
    if (!rect || rect.bottom < 0 || rect.top > window.innerHeight) return null;
    const width = box.current?.offsetWidth || 204;
    const margin = 8;
    const gap = 4;
    const spaceBelow = Math.max(0, window.innerHeight - rect.bottom - gap - margin);
    const spaceAbove = Math.max(0, rect.top - gap - margin);
    const borderY = box.current ? box.current.offsetHeight - box.current.clientHeight : 2;
    const naturalHeight = box.current ? box.current.scrollHeight + borderY : items.length * 44 + 12;
    const openBelow = spaceBelow >= naturalHeight || spaceBelow >= spaceAbove;
    const maxHeight = Math.max(0, openBelow ? spaceBelow : spaceAbove);
    const height = Math.min(naturalHeight, maxHeight);
    const left = Math.max(margin, Math.min(rect.right - width, window.innerWidth - width - margin));
    const top = openBelow
      ? Math.min(rect.bottom + gap, Math.max(margin, window.innerHeight - margin - height))
      : Math.max(margin, rect.top - gap - height);
    return {top, left, maxHeight};
  };
  const open = (last = false) => {
    if (pos) { close(); return; }
    focusLast.current = last;
    const next = place();
    if (next) setPos(next);
  };
  const focusMenu = (last = false) => {
    const menuItems = [...(box.current?.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled)') ?? [])];
    if (menuItems.length) (last ? menuItems.at(-1) : menuItems[0])?.focus({preventScroll: true});
    else box.current?.focus({preventScroll: true});
  };
  useLayoutEffect(() => {
    if (!pos) return;
    const next = place();
    if (next && (Math.abs(pos.top - next.top) > 1 || Math.abs(pos.left - next.left) > 1 || Math.abs(pos.maxHeight - next.maxHeight) > 1)) {
      setPos(next);
    }
  }, [Boolean(pos), items.length]);
  useEffect(() => {
    if (!pos) return;
    focusMenu(focusLast.current);
    const onPointer = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (target && (box.current?.contains(target) || trigger.current?.contains(target))) return;
      close();
    };
    const onScroll = (event: Event) => {
      const target = event.target as Node | null;
      if (target && (target === box.current || box.current?.contains(target))) return;
      const next = place();
      if (!next) { close(Boolean(box.current?.contains(document.activeElement))); return; }
      setPos(cur => cur && (Math.abs(cur.top - next.top) > 1 || Math.abs(cur.left - next.left) > 1 || Math.abs(cur.maxHeight - next.maxHeight) > 1) ? next : cur);
    };
    const onResize = () => close(Boolean(box.current?.contains(document.activeElement)));
    window.addEventListener('pointerdown', onPointer, true);
    window.addEventListener('resize', onResize);
    window.addEventListener('scroll', onScroll, true);
    return () => {
      window.removeEventListener('pointerdown', onPointer, true);
      window.removeEventListener('resize', onResize);
      window.removeEventListener('scroll', onScroll, true);
    };
  }, [Boolean(pos)]);
  return <>
    <button ref={trigger} type="button" className={triggerClassName}
      aria-label={triggerLabel} title={triggerLabel} aria-haspopup="menu" aria-expanded={!!pos} aria-busy={busy}
      onClick={event => { event.stopPropagation(); open(); }}
      onKeyDown={event => {
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          event.preventDefault();
          const last = event.key === 'ArrowUp';
          if (pos) focusMenu(last);
          else open(last);
        }
        else if (event.key === 'Escape' && pos) { event.preventDefault(); close(true); }
      }}>
      <ControlIcon name={busy ? 'spinner' : 'more'}/>
    </button>
    {pos && createPortal(<div ref={box} tabIndex={-1} className={menuClassName} role="menu" aria-label={ariaLabel}
      style={{top: pos.top, left: pos.left, maxHeight: pos.maxHeight, overflowY: 'auto'}}
      onClick={event => event.stopPropagation()}
      onKeyDown={event => {
        const list = [...(box.current?.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled)') ?? [])];
        const index = list.indexOf(document.activeElement as HTMLElement);
        if (event.key === 'ArrowDown' && list.length) list[(index + 1) % list.length].focus();
        else if (event.key === 'ArrowUp' && list.length) list[(index - 1 + list.length) % list.length].focus();
        else if (event.key === 'Home' && list.length) list[0].focus();
        else if (event.key === 'End' && list.length) list.at(-1)!.focus();
        else if (event.key === 'Escape') close(true);
        else if (event.key === 'Tab') { close(true); return; }
        else return;
        event.preventDefault(); event.stopPropagation();
      }}>
      {items.map(item => <button type="button" role="menuitem" tabIndex={-1} key={item.key}
        aria-label={item.ariaLabel} title={item.title} disabled={item.disabled} aria-busy={item.busy}
        onClick={() => { close(true); item.onClick(); }}>
        <ControlIcon name={item.icon}/>
        <span>{item.label}</span>
        {item.hint && <span className="action-menu-hint">{item.hint}</span>}
      </button>)}
    </div>, trigger.current?.closest('dialog[open]') || document.body)}
  </>;
}
