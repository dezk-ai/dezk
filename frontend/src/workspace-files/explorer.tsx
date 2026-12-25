/* The Files explorer: header toolbar, computer status messages, filter/sort bar, tree, and dialogs. */
import {useId} from 'react';
import {COMPUTER_UPDATED, dismissComputerUpdate, useComputer} from '../computer-state';
import {type RecoveryMode} from '../vm-recovery';
import {ConversationSection, useConversationSource} from './conversation';
import {FileTree} from './file-tree';
import {startFromFiles, userRefresh} from './listing';
import {requestTrash, startEdit} from './manage';
import {ManageStatus, MoveDialog, TrashAsk, TrashPanel, UploadStatus} from './manage-dialogs';
import {
  isAuthorizing, isSignInRequired, isWaitingSignIn, overlayTrash, sessionCsrf, sessionError, sessionStatus,
} from './model';
import {reauthorizeSession} from './session';
import {dispatch, useFiles} from './store';
import {place, type Sort, type Status} from './types';
import {ICON_UPLOAD, ViewContext} from './ui';
import {choose, uploadFolder} from './upload';

const MAINTENANCE_WORD: Record<RecoveryMode, string> = {restart: 'restarting', repair: 'repairing', reset: 'resetting'};
const stateWord = (status: Status | null) => !status ? 'checking' : status.state === 'asleep' ? 'off' : status.state;

/* The Files header, the computer state, the filter and the tree. */
export function Explorer({onOpen}: {onOpen: (path: string) => void}) {
  useConversationSource();
  const s = useFiles(), c = useComputer();
  const view = useId();
  const status = sessionStatus(s), csrf = sessionCsrf(s), authorizing = isAuthorizing(s);
  const waitingSignIn = isWaitingSignIn(s), signIn = isSignInRequired(s), error = sessionError(s);
  const uploadBusy = s.upload.kind === 'uploading';
  const awake = status?.state === 'awake', root = s.folders['']?.folder;
  const uploads = awake && Boolean(root) && status?.upload === true, target = uploadFolder();
  const manageable = awake && Boolean(root) && status?.manage === true && s.generation !== null;
  const trashOpen = manageable && overlayTrash(s)?.view === view;
  return <ViewContext.Provider value={view}>
    <div className="files-head"><span className="cap files-cap">Files</span>
      <span className={'files-state num ' + (c.maintenance ? 'maintenance' : stateWord(status))} role="status"><span className="files-dot" aria-hidden="true"/>
        {c.maintenance ? MAINTENANCE_WORD[c.maintenance] + '…' : stateWord(status)}</span>
      <span className="files-spacer"/>
      {/* The owner (2026-10-19): one control. Refresh starts the computer when it is off and lists it again when it is on. */}
      <button type="button" className="icon files-tool" aria-label="Refresh" title={status?.state === 'asleep' ? 'Refresh: starts your computer' : 'Refresh'}
        disabled={!csrf && !signIn || authorizing || c.starting || Boolean(c.maintenance) || uploadBusy || s.manage.busy}
        onClick={() => signIn ? reauthorizeSession() : status?.state === 'asleep' ? startFromFiles() : userRefresh()}>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M13 8a5 5 0 1 1-1.5-3.5 M13 2.5V5h-2.5"/></svg></button>
      {/* ADR 0186 amendment (owner, 2026-10-19): shown only when status says the image accepts uploads. */}
      {uploads && <><button type="button" className="icon files-tool" aria-label={`Upload files to ${place(target)}`}
        title={`Upload files to ${place(target)} · up to 64 MiB each · shared with your agents · existing names are never replaced`}
        disabled={uploadBusy || s.manage.busy} onClick={choose}>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d={ICON_UPLOAD}/></svg></button>
</>}
      {/* ADR 0188: shown only when status says the image accepts these changes. */}
      {manageable && <><button type="button" className="icon files-tool" aria-label={`New folder in ${place(target)}`} title={`New folder in ${place(target)}`}
        disabled={s.manage.busy || trashOpen} onClick={() => startEdit(view, 'create', target)}>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M1.5 4.5h4l1.5 1.5h7.5v7.5h-13z M8 8v4 M6 10h4"/></svg></button>
        <button type="button" className="icon files-tool" aria-label="Trash" title="Trash" aria-pressed={trashOpen} disabled={s.manage.busy || uploadBusy}
          onClick={() => dispatch(trashOpen ? {type: 'TRASH_CLOSE'} : {type: 'TRASH_OPEN', view})}>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M2.5 4h11 M6 4V2.5h4V4 M4 4l.75 9.5h6.5L12 4"/></svg></button></>}
      <button type="button" className="icon files-tool" aria-label="Collapse all folders" title="Collapse all folders" disabled={!s.expanded.length} onClick={() => dispatch({type: 'SET_EXPANDED', expanded: []})}>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true"><path d="M3 3.5h10v9H3z M5.5 8h5"/></svg></button></div>
    {!awake && (c.starting || status?.state === 'starting') ? <p className="files-message" role="status">Starting your computer…</p>
      : c.maintenance && !awake ? <p className="files-message" role="status">Your computer is {MAINTENANCE_WORD[c.maintenance]}. Files are back when it finishes.</p>
      : status?.state === 'asleep' ? <div className="files-message"><p>Your computer is off. Refresh, or click anywhere here, to start it.</p>
        {c.startError && <p className="error" role="alert">{c.startError} Refresh to try again.</p>}</div>
      : !awake && authorizing ? <p className="files-message muted" role="status">{waitingSignIn ? 'Waiting for your sign-in to be ready…' : 'Checking your sign-in…'}</p>
      : !awake && signIn ? <div className="files-message"><p role="alert">Your sign-in changed. Reload the page to see your files.</p>
        <button type="button" className="quiet small-button" onClick={() => window.location.reload()}>Reload</button></div>
      : !awake && <><p className="files-message muted" role="status">{status === null ? 'Checking your computer…' : 'Files are unavailable. Refresh when your computer is ready.'}</p>
        {c.startError && <p className="error files-message" role="alert">{c.startError} Refresh to try again.</p>}</>}
    {c.updated && awake && <div className="files-message computer-updated"><p className="muted" role="status">{COMPUTER_UPDATED}</p>
      <button type="button" className="quiet small-button" onClick={dismissComputerUpdate}>OK</button></div>}
    {error && <div className="files-message"><p className="error" role="alert">{error}</p>
      {s.errorRetry && awake && <button type="button" className="quiet small-button" onClick={userRefresh}>Retry</button>}</div>}
    {!error && s.notice && awake && <p className="files-message muted" role="status">{s.notice}</p>}
    <UploadStatus/>
    {manageable && <ManageStatus/>}
    {manageable && !trashOpen && <TrashAsk/>}
    {trashOpen && <TrashPanel/>}
    {awake && !root && !s.folders['']?.loading && !error && !s.notice && <p className="files-message muted" role="status">
      Refresh to browse your computer’s current files.</p>}
    {awake && root && !trashOpen && <>
      <label className="files-filter"><span className="visually-hidden">Filter loaded files</span>
        <input type="search" value={s.filter} placeholder="Filter loaded files" aria-label="Filter loaded files" onChange={event => dispatch({type: 'SET_FILTER', filter: event.target.value})}/></label>
      <label className="files-sort"><span>Sort</span>
        <select aria-label="Sort loaded files" value={s.sort} onChange={event => dispatch({type: 'SET_SORT', sort: event.target.value as Sort})}>
          <option value="name-asc">Name (A–Z)</option><option value="name-desc">Name (Z–A)</option>
          <option value="date-desc">Date (newest first)</option><option value="date-asc">Date (oldest first)</option>
          <option value="size-desc">Size (largest first)</option><option value="size-asc">Size (smallest first)</option>
        </select></label>
      {manageable && s.picked.length > 0 && <div className="files-selection" role="group" aria-label="Selected files">
        <span className="num" role="status">{s.picked.length} selected</span>
        <button type="button" className="quiet" disabled={s.manage.busy || uploadBusy}
          onClick={() => dispatch({type: 'MOVE_OPEN', view, paths: [...s.picked]})}>Move…</button>
        <button type="button" className="quiet" disabled={s.manage.busy || uploadBusy}
          onClick={event => requestTrash(view, s.picked, true, event.currentTarget)}>Move to Trash</button>
        <button type="button" className="quiet" aria-label="Clear selection" disabled={s.manage.busy}
          onClick={() => dispatch({type: 'CLEAR_SELECTION'})}>Clear</button>
      </div>}
      <p className="files-home num">~ HOME</p>
    </>}
    {awake && (root || s.folders['']?.loading) && !trashOpen && <FileTree onOpen={onOpen}/>}
    {manageable && <MoveDialog/>}
    {!trashOpen && <ConversationSection onOpen={onOpen}/>}
  </ViewContext.Provider>;
}
