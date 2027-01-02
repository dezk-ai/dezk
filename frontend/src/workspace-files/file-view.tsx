/* File tab viewer, tab strip, and pane title for open workspace files. */
import {useEffect, useState} from 'react';
import {Preview, previewable, sizeLabel, TEXT_LIMIT} from '../file-preview';
import {StarButton} from '../library-store';
import {timeOfDay, useUtc} from '../time';
import {useConversationFiles} from './conversation';
import {useFiles} from './store';
import {closeTab, pauseTab, readTab, showTab, streamFailed} from './tabs';
import {modified, nameOf, type Tab} from './types';
import {ICON, Icon} from './ui';

export function FileView({tab}: {tab: Tab}) {
  const s = useFiles();
  const [utc] = useUtc();
  const [copied, setCopied] = useState('');
  const name = nameOf(tab.path), loaded = tab.loaded;
  const [highlight, setHighlight] = useState(false);
  useEffect(() => {
    const remaining = tab.updatedAt === null ? 0 : 10000 - (Date.now() - tab.updatedAt);
    setHighlight(remaining > 0);
    if (remaining <= 0) return;
    const timer = setTimeout(() => setHighlight(false), remaining);
    return () => clearTimeout(timer);
  }, [tab.id, tab.updatedAt]);
  const event = useConversationFiles().files.find(file => file.path === tab.path);
  useEffect(() => {
    if (!copied) return;
    const clear = setTimeout(() => setCopied(''), 2000);
    return () => clearTimeout(clear);
  }, [copied]);
  const copy = () => navigator.clipboard.writeText('~/' + tab.path).then(() => setCopied('Copied'), () => setCopied('Copy failed'));
  return <>
    <div className="files-path">
      <span className="files-crumbs num" title={'~/' + tab.path}>~ › {tab.path.split('/').join(' › ')}</span>
      <span className="files-meta num muted">{sizeLabel(tab.size)} · listed change {modified(tab, utc)}{tab.readAt ? ` · read ${timeOfDay(tab.readAt, {seconds: true, utc})}` : ''}</span>
      <span className="files-path-actions"><StarButton kind={tab.path.endsWith('.page.json') ? 'dashboard' : 'file'} title={name} metadata={tab.path.endsWith('.page.json') ? {path: tab.path, dashboard_kind: 'file'} : {path: tab.path}}/><button type="button" className="quiet small-button" aria-label={tab.paused ? `Resume updates for ${name}` : `Pause updates for ${name}`} aria-pressed={tab.paused} onClick={() => pauseTab(tab.path)}>{tab.paused ? 'Resume' : 'Pause'}</button><button type="button" className="quiet small-button" onClick={() => void copy()}>{copied || 'Copy path'}</button>
        <button type="button" className="secondary small-button" aria-label={`Download ${name}`} disabled={tab.busy || s.download.busy}
          onClick={() => void readTab(tab.path, true)}>Download</button></span>
    </div>
    <p className="files-live num" role="status">{tab.paused ? 'PAUSED' : tab.updatedAt !== null ? `UPDATED ${timeOfDay(tab.updatedAt, {seconds: true, utc})} · read time` : 'Live · checks every 5 seconds'}</p>
    {s.download.message && <p role="status" className={'files-download small ' + (s.download.error ? 'error' : 'muted')}>{s.download.message}</p>}
    <div className="pane-body files-preview">
      {tab.error ? <p className="error" role="alert">{tab.error}</p>
        : tab.stream ? <section className="workspace-file-preview" aria-label={`Preview: ${name}`}>
          {/* No autoplay. An expired stream opens a new one once; a second error says why. */}
          {tab.stream.type.startsWith('video/')
            ? <video className="file-preview-video" src={tab.stream.url} controls preload="metadata" aria-label={name} onError={() => streamFailed(tab)}/>
            : <audio className="file-preview-audio" src={tab.stream.url} controls preload="metadata" aria-label={name} onError={() => streamFailed(tab)}/>}
        </section>
        : !loaded ? <p className="muted" role="status">Reading {name}…</p>
        : <section className={"workspace-file-preview" + (highlight ? " files-preview-changed" : "")} aria-label={`Preview: ${name}`}>
          {typeof loaded.slides === 'object' && previewable(loaded.slides.type)
            ? <Preview loaded={loaded.slides} title={name} truncated={false} identity={'files\0slides\0' + tab.path}/>
          : loaded.slides === 'busy' ? <p className="muted" role="status">Rendering the slides in your computer…</p>
          : previewable(loaded.type) ? <Preview loaded={loaded} title={name} truncated={loaded.blob.size > TEXT_LIMIT} marked={highlight ? tab.marked : undefined} identity={'files\0' + tab.path}/>
            : <p>There is no preview for this type. Download it to open it on this device.</p>}
        </section>}
    </div>
    <p className="files-foot num muted">{event && <>{event.op === 'write' ? 'Written' : 'Read'} by the agent in this conversation{event.at !== null
      && ` at ${timeOfDay(event.at * 1000, {seconds: true, utc})}`}<br/></>}{tab.stream ? 'Read only · streams from your computer'
        : typeof loaded?.slides === 'object' ? 'Read only · slides rendered as a PDF in your computer · Download saves the deck'
        : 'Read only · up to 20 MiB · current file, not write history'}</p>
  </>;
}

/* The open files as tabs. In a split page they sit in the pane head, in place of the title. */
export function FilesTabStrip() {
  const s = useFiles();
  return <div className="files-tabs" role="tablist" aria-label="Open files">{s.tabs.map(tab => {
      const name = nameOf(tab.path), on = tab.path === s.active;
      return <div key={tab.path} className={'files-tab' + (on ? ' active' : '')} role="presentation">
        <button type="button" role="tab" className="files-tab-open" aria-selected={on} aria-controls="files-tab-panel" title={'~/' + tab.path}
          onClick={() => showTab(tab.path)}><Icon path={ICON.file}/>{name}</button>
        <button type="button" className="files-tab-close" aria-label={`Close ${name}`} title={`Close ${name}`} onClick={() => closeTab(tab.path)}>×</button></div>;
    })}</div>;
}

/* The pane head's title for a Files pane: its tabs when files are open beside the chat. */
export function FilesPaneTitle({name, tabsInHead}: {name: string; tabsInHead: boolean}) {
  const s = useFiles();
  if (!tabsInHead || !s.tabs.length) return <strong className="pane-title" title={name}>{name}</strong>;
  return <><span className="visually-hidden">{name}</span><FilesTabStrip/></>;
}
