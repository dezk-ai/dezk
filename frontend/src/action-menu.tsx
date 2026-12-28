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
  const [pos, setPos] = useState<{top: number; left: number} | null>(null);
  const focusLast = useRef(false);
  const close = (restore = false) => {
    setPos(null);
    if (restore) trigger.current?.focus();
  };
  const place = () => {
    const rect = trigger.current?.getBoundingClientRect();
    if (!rect || rect.bottom < 0 || rect.top > window.innerHeight) return null;
    const width = box.current?.offsetWidth || 204;
    const height = box.current?.offsetHeight || items.length * 36 + 12;
    const left = Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8));
    const top = rect.bottom + 4 + height > window.innerHeight - 8 && rect.top - height - 4 > 8
      ? rect.top - height - 4 : rect.bottom + 4;
    return {top, left};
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
    if (next && (Math.abs(pos.top - next.top) > 1 || Math.abs(pos.left - next.left) > 1)) {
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
      setPos(cur => cur && (Math.abs(cur.top - next.top) > 1 || Math.abs(cur.left - next.left) > 1) ? next : cur);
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
    {pos && createPortal(<div ref={box} tabIndex={-1} className={menuClassName} role="menu" aria-label={ariaLabel} style={pos}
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
