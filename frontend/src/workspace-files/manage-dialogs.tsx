/* Move dialog, Trash panel, inline Move-to-Trash confirmation, and upload/manage status lines. */
import {useContext, useEffect, useMemo, useRef, useState, type KeyboardEvent} from 'react';
import {sizeLabel} from '../file-preview';
import {saveAskBeforeTrash, useFilesPreferences} from '../files-preferences';
import {stamp, useUtc} from '../time';
import {
  changePicked, emptyTrash, loadTrash, movePath, purgeEntry, restoreEntry, takeAskOrigin, trashPath, undoPicked,
} from './manage';
import {overlayAsking, overlayMoving, overlayTrash} from './model';
import {dispatch, entryOf, getState, useFiles} from './store';
import {
  effectivePaths, itemsLabel, join, moveTarget, nameOf, parentOf, place, shown, type TrashEntry,
} from './types';
import {ICON, Icon, ViewContext} from './ui';

/* ADR 0188: Move to… for the keyboard and a phone. It offers the home folder and every loaded folder. */
export function MoveDialog() {
  const s = useFiles(), view = useContext(ViewContext), box = useRef<HTMLDivElement>(null);
  const moving = overlayMoving(s);
  const paths = moving?.view === view ? effectivePaths(moving.paths) : null;
  const key = paths?.join('\0') ?? '';
  const path = paths?.[0] ?? null;
  const folders = useMemo(() => {
    const found = [''];
    for (const [folder, node] of Object.entries(s.folders))
      for (const entry of node.folder?.entries || []) if (entry.kind === 'directory' && shown(entry)) found.push(join(folder, entry.name));
    return found.sort((a, b) => a.localeCompare(b));
  }, [s.folders]);
  const [choice, setChoice] = useState<string | null>(null);
  useEffect(() => {
    setChoice(null);
    if (path === null) return;
    requestAnimationFrame(() => box.current?.querySelector<HTMLElement>('input:not(:disabled), button')?.focus());
    const escape = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        if (overlayMoving(getState())) dispatch({type: 'OVERLAY_CLOSE'});
      }
    };
    document.addEventListener('keydown', escape);
    return () => document.removeEventListener('keydown', escape);
  }, [key]);
  if (path === null || !paths) return null;
  const close = () => {
    if (overlayMoving(getState())) dispatch({type: 'OVERLAY_CLOSE'});
    requestAnimationFrame(() => document.querySelector<HTMLElement>(`#rail-files [data-path="${CSS.escape(path)}"], .files-standalone [data-path="${CSS.escape(path)}"]`)?.focus());
  };
  const allowed = (folder: string) => paths.every(source => moveTarget(source, folder));
  return <div className="files-dialog-backdrop" onClick={event => {event.stopPropagation(); if (event.target === event.currentTarget) close();}}>
    <div ref={box} role="dialog" aria-modal="true" aria-labelledby={view + '-move-title'} className="files-dialog">
      <h2 id={view + '-move-title'} className="files-dialog-title">Move {paths.length > 1 ? `${paths.length} items` : nameOf(path)} to…</h2>
      <fieldset className="files-dialog-folders"><legend className="visually-hidden">Destination folder</legend>
        {folders.map(folder => <label key={folder} className={'files-dialog-folder' + (allowed(folder) ? '' : ' muted')}>
          <input type="radio" name={view + '-move'} value={folder} disabled={!allowed(folder)} checked={choice === folder}
            onChange={() => setChoice(folder)}/>
          <span className="num">{place(folder)}</span>{paths.some(source => parentOf(source) === folder) && <span className="muted small"> (current folder)</span>}</label>)}
      </fieldset>
      <p className="muted small">Open a folder in the tree to list its folders here. Existing names are never replaced.</p>
      <div className="files-dialog-actions">
        <button type="button" className="secondary" onClick={close}>Cancel</button>
        <button type="button" disabled={choice === null || s.manage.busy} onClick={() => {
          const folder = choice!;
          close();
          if (paths.length > 1) void changePicked('move', paths, folder);
          else void movePath(path, join(folder, nameOf(path)));
        }}>Move here</button></div>
    </div></div>;
}

/* ADR 0188: the Trash view. Restore puts an item back; Delete for ever and Empty trash ask first. */
export function TrashPanel() {
  const s = useFiles(), [utc] = useUtc(), trash = overlayTrash(s), confirm = trash?.confirm ?? null, box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (trash && !trash.loaded && !trash.loading && !trash.error) void loadTrash();
  }, [trash?.loaded, trash?.loading, trash?.error]);
  useEffect(() => {if (confirm) box.current?.querySelector<HTMLElement>('[role="alertdialog"] button')?.focus();}, [confirm]);
  if (!trash) return null;
  const total = trash.entries.reduce((sum, entry) => sum + 1 + entry.items, 0);
  const when = (entry: TrashEntry) => utc ? new Date(entry.trashed_ns / 1e6).toISOString().replace('T', ' ').slice(0, 19) : stamp(entry.trashed_ns / 1e6);
  const confirmation = confirm && <div role="alertdialog" aria-modal="false" aria-labelledby="files-trash-confirm" className="files-trash-confirm">
      <p id="files-trash-confirm">{confirm.kind === 'empty'
        ? `Delete everything in Trash for ever? ${trash.entries.length} ${trash.entries.length === 1 ? 'entry' : 'entries'} with ${itemsLabel(total)}${trash.more ? ' and more' : ''}. This cannot be undone.`
        : `Delete ${nameOf(confirm.entry.path)}${confirm.entry.kind === 'directory' ? ` and ${itemsLabel(confirm.entry.items)} in it` : ''} for ever? This cannot be undone.`}</p>
      <div className="files-dialog-actions">
        <button type="button" className="secondary" onClick={() => dispatch({type: 'TRASH_PATCH', patch: {confirm: null}})}>Cancel</button>
        <button type="button" className="danger" disabled={s.manage.busy}
          onClick={() => void (confirm.kind === 'empty' ? emptyTrash() : purgeEntry(confirm.entry))}>Delete for ever</button></div></div>;
  return <div ref={box} className="files-trash" role="region" aria-label="Trash">
    <div className="files-trash-head">
      <button type="button" className="quiet small-button" onClick={() => dispatch({type: 'TRASH_CLOSE'})}>‹ Files</button>
      <strong className="files-trash-title">Trash</strong>
      <button type="button" className="secondary small-button" disabled={!trash.entries.length || s.manage.busy || Boolean(confirm)}
        onClick={() => dispatch({type: 'TRASH_PATCH', patch: {confirm: {kind: 'empty'}}})}>Empty trash</button></div>
    {confirm?.kind === 'empty' && confirmation}
    {trash.loading && !trash.loaded ? <p className="files-message muted" role="status">Reading Trash…</p>
      : trash.error ? <p className="files-message error" role="alert">{trash.error}</p>
      : !trash.entries.length ? <p className="files-message muted" role="status">Trash is empty.</p>
      : <ul className="files-trash-list" aria-label="Items in Trash">{trash.entries.map(entry => <li key={entry.id} className="files-trash-entry">
        <Icon path={entry.kind === 'directory' ? ICON.folder : ICON.file} filled={entry.kind === 'directory'}/>
        <span className="files-trash-text"><span className="files-name">{nameOf(entry.path)}{entry.kind === 'directory' ? '/' : ''}</span>
          <span className="files-trash-meta muted num">from {place(parentOf(entry.path))} · {entry.kind === 'directory' ? itemsLabel(entry.items) : sizeLabel(entry.size)} · {when(entry)}</span></span>
        <span className="files-trash-actions">
          <button type="button" className="secondary small-button" aria-label={`Restore ${nameOf(entry.path)}`} disabled={s.manage.busy}
            onClick={() => void restoreEntry(entry.id, nameOf(entry.path))}>Restore</button>
          <button type="button" className="quiet small-button" aria-label={`Delete ${nameOf(entry.path)} for ever`} disabled={s.manage.busy || Boolean(confirm)}
            onClick={() => dispatch({type: 'TRASH_PATCH', patch: {confirm: {kind: 'purge', entry}}})}>Delete for ever</button></span>
        {confirm?.kind === 'purge' && confirm.entry.id === entry.id && confirmation}</li>)}</ul>}
    {trash.more && <p className="files-message muted small">Older items are not shown. Restore or delete these to see them.</p>}
    <p className="files-message muted small">Items in Trash stay on your computer until you delete them. Your agents can also see and change them.</p>
  </div>;
}

/* ADR 0188 amendment (owner, 2026-10-21): the inline question before Move to Trash. Enter confirms,
 * Escape cancels. "Don't ask again" saves the member preference; Appearance turns it back on.
 * Delete for ever and Empty trash keep their own question, which cannot be turned off. */
export function TrashAsk() {
  const s = useFiles(), view = useContext(ViewContext), prefs = useFilesPreferences();
  const box = useRef<HTMLDivElement>(null), [skip, setSkip] = useState(false);
  const askingState = overlayAsking(s);
  const asking = askingState?.view === view ? askingState : null;
  useEffect(() => {
    if (!asking) return;
    setSkip(false);
    box.current?.querySelector<HTMLElement>('.files-ask-confirm')?.focus();
  }, [asking]);
  if (!asking) return null;
  const paths = asking.multi ? effectivePaths(asking.paths) : asking.paths;
  const folder = !asking.multi && entryOf(paths[0])?.kind === 'directory';
  const end = (go: boolean) => {
    const state = getState();
    if (go && (state.manage.busy || state.upload.kind === 'uploading')) return;
    const container = box.current?.closest<HTMLElement>('.workspace-files'), origin = takeAskOrigin(), first = asking.paths[0];
    if (overlayAsking(getState())) dispatch({type: 'OVERLAY_CLOSE'});
    const refocus = () => requestAnimationFrame(() => {
      const current = getState();
      if (current.overlay.kind !== 'none' && current.overlay.kind !== 'trash') return;
      const target = origin?.isConnected ? origin
        : container?.querySelector<HTMLElement>(`[role="tree"] [data-path="${CSS.escape(first)}"]`) ?? container?.querySelector<HTMLElement>('[role="tree"] [tabindex="0"]');
      target?.focus();
    });
    if (!go) {refocus(); return;}
    if (skip) void saveAskBeforeTrash(false);
    void (asking.multi ? changePicked('trash', asking.paths) : trashPath(asking.paths[0])).then(refocus);
  };
  const key = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {event.preventDefault(); event.stopPropagation(); end(false);}
    else if (event.key === 'Enter' && !(event.target as Element).closest('.files-ask-cancel')) {event.preventDefault(); end(true);}
  };
  return <div ref={box} role="alertdialog" aria-modal="false" aria-labelledby="files-ask-title" aria-describedby="files-ask-note"
    className="files-trash-confirm files-ask" onKeyDown={key}>
    <p id="files-ask-title"><strong>{paths.length === 1 ? `Move ${nameOf(paths[0])} to Trash?` : `Move ${paths.length} items to Trash?`}</strong></p>
    <p id="files-ask-note" className="muted small">{paths.length === 1
      ? `Trash keeps it${folder ? ' with everything in it' : ''} until you delete it for ever, and Undo is available.`
      : 'Trash keeps them until you delete them for ever, and Undo is available.'}</p>
    {prefs.failed && <p className="error small" role="alert">Your earlier “Don't ask again” choice was not saved.</p>}
    {prefs.url && <label className="files-ask-skip"><input type="checkbox" checked={skip} onChange={event => setSkip(event.target.checked)}/>
      <span>Don't ask again</span></label>}
    <div className="files-dialog-actions">
      <button type="button" className="secondary files-ask-cancel" onClick={() => end(false)}>Cancel</button>
      <button type="button" className="files-ask-confirm" disabled={s.manage.busy || s.upload.kind === 'uploading'} onClick={() => end(true)}>Move to Trash</button></div>
  </div>;
}

/* ADR 0188: one line for a change, its Undo after a move to Trash, or why it was not confirmed. */
export function ManageStatus() {
  const manage = useFiles().manage;
  if (manage.busy) return <p className="files-upload-status num" role="status">{manage.message}</p>;
  if (!manage.message) return null;
  return <p className={'files-upload-status' + (manage.error ? ' error' : ' muted')} role={manage.error ? 'alert' : 'status'}>
    <span>{manage.message}</span>
    {manage.undo && <button type="button" className="quiet small-button files-undo" onClick={() => {
      const undo = manage.undo!;
      if (undo.length === 1) void restoreEntry(undo[0].id, undo[0].name);
      else void undoPicked(undo);
    }}>Undo</button>}
    <button type="button" className="quiet files-upload-dismiss" aria-label="Dismiss message" onClick={() => dispatch({type: 'MANAGE_DISMISS'})}>×</button></p>;
}

/* The owner (2026-10-19): one compact line for the upload progress or its result. */
export function UploadStatus() {
  const upload = useFiles().upload;
  if (upload.kind === 'uploading') return <p className="files-upload-status num" role="status">
    {upload.total > 1 ? `${upload.done + 1} of ${upload.total} · ` : ''}{upload.progress < 100
      ? `Uploading ${upload.name} to ${place(upload.folder)} · ${upload.progress}%` : `Confirming ${upload.name}…`}</p>;
  if (!upload.message) return null;
  return <p className={'files-upload-status' + (upload.error ? ' error' : ' muted')} role={upload.error ? 'alert' : 'status'}>
    {upload.message}<button type="button" className="quiet files-upload-dismiss" aria-label="Dismiss upload message"
      onClick={() => dispatch({type: 'UPLOAD_DISMISS'})}>×</button></p>;
}
