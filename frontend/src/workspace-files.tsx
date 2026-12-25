/* ADR 0185: current owner VM files, independent of conversation history.
 * ADR 0178 (product owner design E, 2026-10-19): the home folder is a tree in the
 * rail's Files view, and a file opens as a tab in a Files pane beside the chat. On a
 * phone and in a popped-out window the pane holds the tree and shows one file at a time.
 * One store per window holds the listings and the open files, so the rail and the pane
 * show one generation. The store grants nothing: the runtime edge checks every list and
 * read. Clearing on doubt and the request bound are application guards in the page.
 * ADR 0189: the marks and the "In this conversation" list come from the chat's conversation
 * records, not from the computer; a listed path only names a file for the normal list and read. */
import {useState} from 'react';
import {useComputer} from './computer-state';
import {setRailView, useRailView} from './rail-sections';
import {Explorer} from './workspace-files/explorer';
import {FilesPaneTitle, FilesTabStrip, FileView} from './workspace-files/file-view';
import {canManage} from './workspace-files/manage';
import {
  offClick, retryComputerSession, startComputerFromChip, useComputerSnapshot, useFilesSession,
  type ComputerSnapshot,
} from './workspace-files/session';
import {sessionError} from './workspace-files/model';
import {useFiles} from './workspace-files/store';
import {closeTab, openFile, renderShownDeck, useShownDeckReady} from './workspace-files/tabs';
import {nameOf, nameProblem, parentOf} from './workspace-files/types';
import {canUpload, uploadFolder} from './workspace-files/upload';

export {
  canManage,
  canUpload,
  FilesPaneTitle,
  FilesTabStrip,
  nameProblem,
  parentOf,
  renderShownDeck,
  retryComputerSession,
  startComputerFromChip,
  uploadFolder,
  useComputerSnapshot,
  useShownDeckReady,
  type ComputerSnapshot,
};

/* ADR 0178: the tree in the rail's Files view. A file opens as a tab in the Files pane. */
export function RailFiles({csrf}: {csrf: string}) {
  useFilesSession(csrf);
  const s = useFiles(), c = useComputer();
  return <section id="rail-files" className={'rail-files workspace-files' + (offClick(s, c) ? ' files-off' : '')} aria-label="Files on your computer" onClick={offClick(s, c)}>
    <Explorer onOpen={path => {
      openFile(path);
      window.dispatchEvent(new CustomEvent('platform-open-beside', {detail: {kind: 'files'}}));
    }}/>
  </section>;
}

/* The Files pane. Beside the rail tree it shows the open files as tabs; on a phone and in a
 * popped-out window (`tree`) it holds the tree and opens one file over it, with a way back. */
export function WorkspaceFilesPane({csrf, tree, headTabs = false}: {csrf: string; tree: boolean; headTabs?: boolean}) {
  useFilesSession(csrf);
  const s = useFiles(), c = useComputer();
  const view = useRailView();
  const [file, setFile] = useState<string | null>(null);
  if (tree) {
    const tab = file ? s.tabs.find(item => item.path === file) : undefined;
    if (tab) return <div className="workspace-files files-standalone files-file">
      <div className="files-file-head"><button type="button" className="secondary" onClick={() => {closeTab(tab.path); setFile(null);}}>‹ {nameOf(parentOf(tab.path)) || 'Files'}</button>
        <strong className="files-file-name" title={nameOf(tab.path)}>{nameOf(tab.path)}</strong></div>
      <FileView tab={tab}/></div>;
    return <div className={'pane-body workspace-files files-standalone' + (offClick(s, c) ? ' files-off' : '')} onClick={offClick(s, c)}><Explorer onOpen={path => {openFile(path); setFile(path);}}/></div>;
  }
  const active = s.tabs.find(tab => tab.path === s.active);
  const error = sessionError(s);
  if (!s.tabs.length) return <div className={'pane-body workspace-files' + (offClick(s, c) ? ' files-off' : '')} onClick={offClick(s, c)}>
    {error && <p className="error" role="alert">{error}</p>}
    <p className="muted">Choose a file in the Files tree to open it here. Each file opens in its own tab.</p>
    {view !== 'files' && <button type="button" className="secondary" onClick={() => setRailView('files')}>Show the file tree</button>}
  </div>;
  return <div className="workspace-files files-tabbed">
    {!headTabs && <FilesTabStrip/>}
    {active && <div className="files-tab-panel" id="files-tab-panel" role="tabpanel" aria-label={nameOf(active.path)}><FileView tab={active}/></div>}
  </div>;
}
