/* WAI-ARIA file tree with inline creation/rename, multi-select, drag-and-drop, and row menu. */
import {memo, useCallback, useContext, useDeferredValue, useEffect, useMemo, useRef, useState, type DragEvent, type KeyboardEvent} from 'react';
import {sizeLabel} from '../file-preview';
import {useUtc} from '../time';
import {Mark, useConversationFiles} from './conversation';
import {list, toggle} from './listing';
import {canManage, changePicked, createFolder, movePath, requestTrash, startEdit} from './manage';
import {overlayEditing, overlayMenu} from './model';
import {dispatch, entryOf, getDragging, getState, setDragging, streams, useFiles} from './store';
import {
  effectivePaths, INTERNAL, join, LIMIT, manageIdle, modified, moveTarget, nameOf, nameProblem, parentOf, PICK_LIMIT,
  place, treeRows, type Row,
} from './types';
import {ICON, Icon, ViewContext} from './ui';
import {canUpload, uploadFiles} from './upload';

/* An inline name field: Enter saves, Escape or leaving the field cancels. */
function NameInput({initial, label, onDone}: {initial: string; label: string; onDone: (name: string | null) => void}) {
  const [value, setValue] = useState(initial), [problem, setProblem] = useState('');
  const input = useRef<HTMLInputElement>(null), ended = useRef(false);
  const end = (name: string | null) => {if (!ended.current) {ended.current = true; onDone(name);}};
  useEffect(() => {
    const field = input.current;
    if (!field) return;
    field.focus();
    const dot = initial.lastIndexOf('.');
    field.setSelectionRange(0, dot > 0 ? dot : initial.length);
  }, [initial]);
  return <span className="files-name-edit" onClick={event => event.stopPropagation()}>
    <input ref={input} value={value} aria-label={label} aria-invalid={Boolean(problem) || undefined} spellCheck={false}
      onChange={event => {setValue(event.target.value); setProblem('');}}
      onBlur={() => end(null)}
      onKeyDown={event => {
        event.stopPropagation();
        if (event.key === 'Escape') {event.preventDefault(); end(null);}
        else if (event.key === 'Enter') {
          event.preventDefault();
          const name = value.trim(), wrong = nameProblem(name);
          if (wrong) setProblem(wrong); else end(name);
        }
      }}/>
    {problem && <span className="files-name-problem error" role="alert">{problem}</span>}</span>;
}

/* ADR 0188: the row actions, as a WAI-ARIA menu from the row button, the context menu, or Shift+F10. */
function RowMenu({onClose}: {onClose: (path: string) => void}) {
  const s = useFiles(), view = useContext(ViewContext), box = useRef<HTMLDivElement>(null);
  const activeMenu = overlayMenu(s);
  const menu = activeMenu?.view === view ? activeMenu : null, entry = menu ? entryOf(menu.path) : undefined;
  useEffect(() => {
    if (!menu) return;
    box.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
    const outside = (event: PointerEvent) => {
      if (!box.current?.contains(event.target as globalThis.Node) && overlayMenu(getState())) dispatch({type: 'OVERLAY_CLOSE'});
    };
    document.addEventListener('pointerdown', outside, true);
    return () => document.removeEventListener('pointerdown', outside, true);
  }, [menu?.path, menu?.x, menu?.y]);
  if (!menu || !entry) return null;
  const path = menu.path, close = (focus = true) => {
    if (overlayMenu(getState())) dispatch({type: 'OVERLAY_CLOSE'});
    if (focus) onClose(path);
  };
  const paths = s.picked.includes(path) && s.picked.length > 1 ? s.picked : [path];
  const actions: [string, () => void][] = paths.length > 1 ? [
    [`Move ${paths.length} items to…`, () => dispatch({type: 'MOVE_OPEN', view, paths: [...paths]})],
    [`Move ${paths.length} items to Trash`, () => {close(false); requestTrash(view, paths, true, null);}],
  ] : [
    ['Rename', () => startEdit(view, 'rename', path)],
    ['Move to…', () => dispatch({type: 'MOVE_OPEN', view, paths: [path]})],
    ...(entry.kind === 'directory' ? [['New folder here', () => startEdit(view, 'create', path)] as [string, () => void]] : []),
    ['Move to Trash', () => {close(false); requestTrash(view, [path], false, null);}],
  ];
  const key = (event: KeyboardEvent<HTMLDivElement>) => {
    const buttons = [...box.current!.querySelectorAll<HTMLElement>('[role="menuitem"]')];
    const index = buttons.indexOf(document.activeElement as HTMLElement);
    if (event.key === 'ArrowDown') buttons[(index + 1) % buttons.length].focus();
    else if (event.key === 'ArrowUp') buttons[(index - 1 + buttons.length) % buttons.length].focus();
    else if (event.key === 'Home') buttons[0].focus();
    else if (event.key === 'End') buttons.at(-1)!.focus();
    else if (event.key === 'Escape') close();
    else if (event.key === 'Tab') close(false);
    else return;
    event.preventDefault(); event.stopPropagation();
  };
  const left = Math.max(8, Math.min(menu.x, innerWidth - 208)), top = Math.max(8, Math.min(menu.y, innerHeight - 48 * actions.length - 16));
  return <div ref={box} role="menu" aria-label={`Actions for ${entry.name}`} className="files-menu" style={{left, top}} onKeyDown={key}>
    {actions.map(([label, action]) => <button key={label} type="button" role="menuitem" tabIndex={-1}
      onClick={() => {if (overlayMenu(getState())) dispatch({type: 'OVERLAY_CLOSE'}); action();}}>{label}</button>)}</div>;
}

type ItemRow = Extract<Row, {type: 'item'}>;

type TreeItemRowProps = {
  row: ItemRow;
  utc: boolean;
  manageable: boolean;
  editing: boolean;
  focused: boolean;
  isSelected: boolean;
  isPicked: boolean;
  hasPicked: boolean;
  isOpen: boolean;
  isDropTarget: boolean;
  isMenuOpen: boolean;
  busy: boolean;
  mark: 'read' | 'write' | undefined;
  setDrop: (folder: string | null) => void;
  menuAt: (path: string, element: Element | null, x?: number, y?: number) => void;
  pick: (path: string, range?: boolean) => void;
  activate: (item: ItemRow) => void;
  endEdit: (path: string | null) => void;
};

const TreeItemRow = memo(function TreeItemRow({
  row, utc, manageable, editing, focused, isSelected, isPicked, hasPicked, isOpen, isDropTarget, isMenuOpen, busy, mark, setDrop, menuAt, pick, activate, endEdit,
}: TreeItemRowProps) {
  const {entry, path} = row, directory = entry.kind === 'directory', large = !directory && entry.size > LIMIT && !streams(path, entry.size);
  return <li role="treeitem" aria-label={manageable ? entry.name : undefined} data-path={path} aria-level={row.level} aria-expanded={directory ? row.expanded : undefined}
    aria-haspopup={manageable ? 'menu' : undefined} draggable={manageable && !busy && !editing || undefined}
    onDragStart={manageable ? event => {
      const picked = getState().picked;
      const dragged = effectivePaths(picked.includes(path) ? picked : [path]);
      setDragging(dragged);
      event.dataTransfer.setData(INTERNAL, JSON.stringify(dragged));
      event.dataTransfer.effectAllowed = 'move';
    } : undefined}
    onDragEnd={() => {setDragging(null); setDrop(null);}}
    onFocus={event => {if (event.target === event.currentTarget && getState().selected !== path) dispatch({type: 'SET_SELECTED', selected: path});}}
    onContextMenu={manageable ? event => {event.preventDefault(); menuAt(path, event.currentTarget, event.clientX, event.clientY);} : undefined}
    aria-selected={manageable ? isPicked : isSelected} aria-disabled={!manageable && large || undefined} tabIndex={focused ? 0 : -1}
    className={'files-row ' + (directory ? 'folder' : 'file') + ((hasPicked ? isPicked : isSelected) ? ' selected' : '') + (isOpen ? ' open-tab' : '') + (isDropTarget ? ' drop-target' : '')}
    title={`~/${path}${directory ? '' : ` · ${sizeLabel(entry.size)}`} · changed ${modified(entry, utc)}${large ? ' · over 20 MiB, too large to read here' : ''}`}
    onClick={event => {
      if (editing) return;
      if (manageable && (event.ctrlKey || event.metaKey || event.shiftKey)) pick(path, event.shiftKey);
      else activate(row);
    }}>
    {manageable && !editing && <label className="files-pick" onClick={event => event.stopPropagation()}>
      <input type="checkbox" tabIndex={-1} aria-label={`Select ${path}`} checked={isPicked}
        disabled={busy} onChange={event => pick(path, (event.nativeEvent as MouseEvent).shiftKey)}/>
    </label>}
    {Array.from({length: row.level - 1}, (_, i) => <span key={i} className="files-guide" aria-hidden="true"/>)}
    <span className="files-chevron" aria-hidden="true">{directory ? row.expanded ? '▾' : '▸' : ''}</span>
    <Icon path={directory ? row.expanded ? ICON.open : ICON.folder : ICON.file} filled={directory}/>
    {/* The owner (2026-10-19): a folder and a file must look different at a glance. */}
    {editing ? <NameInput initial={entry.name} label={`New name for ${entry.name}`} onDone={name => {
      endEdit(path);
      if (name !== null && name !== entry.name) void movePath(path, join(parentOf(path), name), true);
    }}/> : <><span className="files-name">{entry.name}</span>{directory && <span className="files-slash" aria-hidden="true">/</span>}
    {large ? <span className="files-large muted">over 20 MiB</span> : !directory && <span className="files-size num muted" aria-hidden="true">{sizeLabel(entry.size)}</span>}
    {!directory && mark !== undefined && <Mark op={mark}/>}
    {manageable && <button type="button" className="quiet files-row-actions" tabIndex={-1} aria-label={`Actions for ${entry.name}`}
      aria-haspopup="menu" aria-expanded={isMenuOpen}
      disabled={busy} onClick={event => {event.stopPropagation(); menuAt(path, event.currentTarget);}}>⋯</button>}</>}</li>;
});

/* A WAI-ARIA tree with one tab stop: arrows move, Right opens or enters a folder,
 * Left closes it or goes to its parent, Enter and Space open, Home and End jump. */
export function FileTree({onOpen}: {onOpen: (path: string) => void}) {
  const s = useFiles();
  const view = useContext(ViewContext);
  const [utc] = useUtc();
  const editing = overlayEditing(s);
  const create = editing?.view === view && editing.kind === 'create' ? editing.path : null;
  const renaming = editing?.view === view && editing.kind === 'rename' ? editing.path : null;
  const manageable = canManage();
  const deferredFilter = useDeferredValue(s.filter);
  const rows = useMemo(() => treeRows(s.folders, s.expanded, deferredFilter, s.sort, create), [s.folders, s.expanded, deferredFilter, s.sort, create]);
  const items = useMemo(() => rows.filter((row): row is ItemRow => row.type === 'item'), [rows]);
  const pickedSet = useMemo(() => new Set(s.picked), [s.picked]);
  const hasPicked = s.picked.length > 0;
  const rowBusy = s.manage.busy || s.upload.kind === 'uploading';
  const menu = overlayMenu(s);
  const openMenuPath = menu?.view === view ? menu.path : null;
  const tree = useRef<HTMLUListElement>(null);
  // The folder that files dragged from the device would go to; null when none is over the tree.
  const [drop, setDrop] = useState<string | null>(null);
  const dropFolder = (event: DragEvent<HTMLUListElement>) => {
    const internal = event.dataTransfer.types.includes(INTERNAL);
    const dragged = getDragging();
    if (internal ? !canManage() || dragged === null : !event.dataTransfer.types.includes('Files') || !canUpload()) return null;
    const row = (event.target as Element).closest<HTMLElement>('[data-path]'), path = row?.dataset.path;
    const folder = !path ? '' : entryOf(path)?.kind === 'directory' ? path : parentOf(path);
    // ADR 0188: an item dragged in the tree moves into a folder, never into itself or its own folder.
    return internal && !dragged!.every(item => moveTarget(item, folder)) ? null : folder;
  };
  const drag = {
    onDragOver: (event: DragEvent<HTMLUListElement>) => {
      const folder = dropFolder(event);
      if (folder === null) {if (drop !== null) setDrop(null); return;}
      event.preventDefault(); event.dataTransfer.dropEffect = event.dataTransfer.types.includes(INTERNAL) ? 'move' : 'copy';
      if (folder !== drop) setDrop(folder);
    },
    onDragLeave: (event: DragEvent<HTMLUListElement>) => {
      if (!tree.current?.contains(event.relatedTarget as globalThis.Node | null)) setDrop(null);
    },
    onDrop: (event: DragEvent<HTMLUListElement>) => {
      const folder = dropFolder(event);
      setDrop(null);
      if (folder === null) return;
      event.preventDefault();
      if (event.dataTransfer.types.includes(INTERNAL)) {
        const source = getDragging()!;
        setDragging(null);
        if (source.length > 1) void changePicked('move', source, folder);
        else void movePath(source[0], join(folder, nameOf(source[0])));
      } else void uploadFiles(Array.from(event.dataTransfer.files), folder);
    },
  };
  const focusRow = useCallback((path: string) => requestAnimationFrame(() => tree.current?.querySelector<HTMLElement>(`[data-path="${CSS.escape(path)}"]`)?.focus()), []);
  const menuAt = useCallback((path: string, element: Element | null, x?: number, y?: number) => {
    const state = getState();
    if (!canManage() || state.manage.busy || state.upload.kind === 'uploading') return;
    const box = element?.getBoundingClientRect();
    dispatch({
      type: 'MENU_OPEN',
      picked: state.picked.includes(path) ? state.picked : [],
      selected: path,
      menu: {view, path, x: x ?? (box ? box.left + 24 : 0), y: y ?? (box ? box.bottom : 0)},
    });
  }, [view]);
  const focus = items.some(item => item.path === s.selected) ? s.selected : items[0]?.path;
  const go = (path: string | undefined) => {
    if (!path) return;
    dispatch({type: 'SET_SELECTED', selected: path});
    requestAnimationFrame(() => tree.current?.querySelector<HTMLElement>(`[data-path="${CSS.escape(path)}"]`)?.focus());
  };
  const pick = useCallback((path: string, range = false) => {
    const state = getState();
    if (!manageable || state.manage.busy || state.upload.kind === 'uploading') return;
    const currentRows = treeRows(state.folders, state.expanded, state.filter, state.sort, null);
    const visible = currentRows.filter((row): row is ItemRow => row.type === 'item').map(item => item.path);
    const anchor = state.anchor ?? path;
    const a = visible.indexOf(anchor), b = visible.indexOf(path);
    const paths = range && a >= 0 && b >= 0 ? visible.slice(Math.min(a, b), Math.max(a, b) + 1)
      : state.picked.includes(path) ? state.picked.filter(item => item !== path) : [...state.picked, path];
    dispatch({
      type: 'SET_SELECTION',
      picked: paths.slice(0, PICK_LIMIT),
      selected: path,
      anchor: range ? anchor : path,
      ...(paths.length > PICK_LIMIT ? {manage: {...manageIdle(), message: 'Select up to 100 items at a time.', error: true}} : {}),
    });
  }, [manageable]);
  const activate = useCallback((item: ItemRow) => {
    if (getState().manage.busy) return;
    dispatch({type: 'CLEAR_SELECTION'});
    if (item.entry.kind === 'directory') toggle(item.path);
    else if (item.entry.size <= LIMIT || streams(item.path, item.entry.size)) onOpen(item.path);
    else dispatch({type: 'SET_SELECTED', selected: item.path});
  }, [onOpen]);
  const key = (event: KeyboardEvent<HTMLUListElement>) => {
    if ((event.target as Element).closest('button, input:not([type=checkbox])')) return;
    const index = items.findIndex(item => item.path === focus), item = items[index];
    const state = getState();
    if (!item || state.manage.busy || state.upload.kind === 'uploading' || state.overlay.kind === 'asking') return;
    const directory = item.entry.kind === 'directory';
    // ADR 0188: F2 renames, Delete moves to Trash, and Shift+F10 or the menu key opens the actions.
    if (manageable && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'a') {
      dispatch({
        type: 'SET_SELECTION',
        picked: items.slice(0, PICK_LIMIT).map(entry => entry.path),
        anchor: item.path,
        ...(items.length > PICK_LIMIT ? {manage: {...manageIdle(), message: 'Selected the first 100 visible items.'}} : {}),
      });
    } else if (manageable && event.key === ' ') pick(item.path, event.shiftKey);
    else if (event.key === 'Escape' && s.picked.length) dispatch({type: 'CLEAR_SELECTION'});
    else if (manageable && event.key === 'F2' && s.picked.length <= 1) startEdit(view, 'rename', item.path);
    else if (manageable && event.key === 'Delete') {
      if (s.picked.length) requestTrash(view, s.picked, true); else requestTrash(view, [item.path], false);
    }
    else if (manageable && (event.key === 'ContextMenu' || event.key === 'F10' && event.shiftKey))
      menuAt(item.path, tree.current?.querySelector(`[data-path="${CSS.escape(item.path)}"]`) ?? null);
    else if (event.key === 'ArrowDown') go(items[index + 1]?.path);
    else if (event.key === 'ArrowUp') go(items[index - 1]?.path);
    else if (event.key === 'Home') go(items[0].path);
    else if (event.key === 'End') go(items.at(-1)!.path);
    else if (event.key === 'ArrowRight') {
      if (directory && !item.expanded) toggle(item.path);
      else if (directory && items[index + 1]?.level > item.level) go(items[index + 1].path);
    } else if (event.key === 'ArrowLeft') {
      if (directory && item.expanded) toggle(item.path);
      else go(items.find(other => other.path === parentOf(item.path))?.path);
    } else if (event.key === 'Enter' || event.key === ' ') activate(item);
    else return;
    event.preventDefault();
  };
  const open = useMemo(() => new Set(s.tabs.map(tab => tab.path)), [s.tabs]);
  const {files} = useConversationFiles();
  const marks = useMemo(() => new Map(files.map(file => [file.path, file.op])), [files]);
  const endEdit = useCallback((path: string | null) => {
    if (overlayEditing(getState())) dispatch({type: 'OVERLAY_CLOSE'});
    if (path) focusRow(path);
  }, [focusRow]);
  return <><ul ref={tree} role="tree" aria-label="Home folder" aria-multiselectable={manageable || undefined}
    aria-busy={Object.values(s.folders).some(node => node.loading) || undefined} className={'files-tree' + (drop === '' ? ' drop-target' : '')} onKeyDown={key} {...drag}>
    {rows.map(row => {
      if (row.type !== 'item') {
        const guides = Array.from({length: row.level - 1}, (_, i) => <span key={i} className="files-guide" aria-hidden="true"/>);
        if (row.type === 'create') return <li key={row.path + '/create'} role="none" className="files-row files-row-edit">{guides}
          <span className="files-chevron" aria-hidden="true"/><Icon path={ICON.folder} filled/>
          <NameInput initial="" label={`New folder name in ${place(row.path)}`} onDone={name => {
            endEdit(row.path || null);
            if (name !== null) void createFolder(row.path, name);
          }}/></li>;
        if (row.type === 'more') return <li key={row.path + '/more'} role="none" className="files-row files-row-more">{guides}
          <button type="button" className="quiet small-button" disabled={s.folders[row.path]?.loading} onClick={() => void list(row.path, true)}>Load more</button></li>;
        return <li key={row.key} role="none" className={'files-row files-row-note' + (row.error ? ' error-text' : '')}>{guides}
          <span role={row.error ? 'alert' : 'status'}>{row.text}</span>
          {row.retry !== undefined && <button type="button" className="quiet small-button" disabled={s.folders[row.retry]?.loading}
            aria-label={`Retry listing ${place(row.retry)}`} onClick={() => void list(row.retry!, false, false, true)}>Retry</button>}</li>;
      }
      return <TreeItemRow key={row.path} row={row} utc={utc} manageable={manageable} editing={renaming === row.path}
        focused={row.path === focus} isSelected={row.path === s.selected} isPicked={pickedSet.has(row.path)}
        hasPicked={hasPicked} isOpen={open.has(row.path)} isDropTarget={row.entry.kind === 'directory' && drop === row.path}
        isMenuOpen={openMenuPath === row.path} busy={rowBusy} mark={marks.get(row.path)}
        setDrop={setDrop} menuAt={menuAt} pick={pick} activate={activate} endEdit={endEdit}/>;
    })}
  </ul>
  <RowMenu onClose={focusRow}/></>;
}
