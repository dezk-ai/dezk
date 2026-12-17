/* A room folder file in a pane beside the room, so a long file such as a customer index
 * has the pane's width and height, not the room panel's. The pane reads the file through the
 * room file edge (ADR 0145 as amended by ADR 0178), which answers a file outside the reader's
 * rooms as not found; a pane spec grants nothing. It follows the folder: when the room's live
 * thread reports a newer copy of the file, the pane shows that copy. */
import {useEffect, useState} from 'react';
import {clientVersion} from './client';
import {FileCard, read, type Loaded, type Reader} from './file-preview';

export type FolderFileView = {name: string; type: string; size: number; updated: number};

/** One room folder file as opaque bytes and the host's type, for the same typed, sandboxed preview as a chat file. */
export const roomReader = (token: string): Reader => async values => {
  const response = await fetch('/chat/files', {method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': 'application/json', 'X-CSRFToken': token, 'X-Client-Version': clientVersion},
    body: JSON.stringify(values)});
  if (!response.ok) throw new Error(response.status === 404 ? 'This file is no longer in the room.' : 'The file could not be loaded.');
  return {data: await response.arrayBuffer(), type: response.headers.get('X-File-Type') || 'application/octet-stream',
          name: decodeURIComponent(response.headers.get('X-File-Name') || 'file')};
};

const FOLDER_EVENT = 'platform:room-folder';
const known = new Map<string, FolderFileView[]>();

/** The room view reports each live folder listing, so an open pane follows the file. */
export function reportRoomFolder(room: string, files: FolderFileView[]) {
  known.set(room, files);
  window.dispatchEvent(new CustomEvent(FOLDER_EVENT, {detail: {room}}));
}

/** The pane reads through the chat controller's reader, which holds the chat token (a 403 otherwise). */
export function RoomFilePane({room, name}: {room: string; name: string}) {
  const targetKey = `${room}\0${name}`;
  const [loaded, setLoaded] = useState<{key: string; file: FolderFileView | null | undefined; preloaded?: Loaded}>(() => ({
    key: targetKey,
    file: known.get(room)?.find(item => item.name === name),
    preloaded: undefined,
  }));
  const currentFile = loaded.key === targetKey ? loaded.file : known.get(room)?.find(item => item.name === name);
  const currentPreloaded = loaded.key === targetKey ? loaded.preloaded : undefined;
  useEffect(() => {
    setLoaded({
      key: targetKey,
      file: known.get(room)?.find(item => item.name === name),
      preloaded: undefined,
    });
  }, [room, name, targetKey]);
  useEffect(() => {
    const follow = (event: Event) => {
      if ((event as CustomEvent).detail?.room !== room) return;
      const next = known.get(room)?.find(item => item.name === name) ?? null;
      setLoaded(prev => ({
        key: targetKey,
        file: next,
        preloaded: !next || next.updated !== 0 ? undefined : (prev.key === targetKey ? prev.preloaded : undefined),
      }));
    };
    window.addEventListener(FOLDER_EVENT, follow);
    return () => window.removeEventListener(FOLDER_EVENT, follow);
  }, [room, name, targetKey]);
  useEffect(() => {
    // A pane restored from the address before the room loads learns the type and size from the file itself
    // and passes the already-downloaded payload into FileCard so it is never fetched twice or leaked.
    if (currentFile !== undefined) return;
    let live = true;
    let superseded = false;
    const onFolder = (event: Event) => {
      if ((event as CustomEvent).detail?.room === room) superseded = true;
    };
    window.addEventListener(FOLDER_EVENT, onFolder);
    read({room, name}).then(value => {
      if (!live || superseded) { URL.revokeObjectURL(value.url); return; }
      setLoaded({key: targetKey, file: {name, type: value.type, size: value.blob.size, updated: 0}, preloaded: value});
    }, () => { if (live && !superseded) setLoaded(prev => prev.key === targetKey ? {...prev, file: null} : {key: targetKey, file: null}); });
    return () => { live = false; window.removeEventListener(FOLDER_EVENT, onFolder); };
  }, [room, name, targetKey, currentFile]);
  if (currentFile === undefined) return <div className="pane-body"><p className="muted" role="status">Loading {name}…</p></div>;
  if (currentFile === null) return <div className="pane-body"><p className="muted" role="status">{name} is no longer in the room folder.</p></div>;
  return <div className="pane-body room-file-pane">
    <FileCard key={`${room}:${name}:${currentFile.updated}:${currentFile.size}`} source={{room, name}} name={name} type={currentFile.type} size={currentFile.size} autoOpen bare
      initial={currentFile.updated === 0 ? currentPreloaded : undefined}/>
  </div>;
}
