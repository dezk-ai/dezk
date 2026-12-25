/* Room folder file chips, folder entries, folded skill records, and skill read-only views. */
import {useState} from 'react';
import {FileCard} from '../file-preview';
import {paneRoom, type PaneSpec} from '../pane-spec';
import {openBeside} from '../panes';
import {roomReader} from '../room-file-pane';
import {plural} from '../text';
import {PANE_TONES, PaneIcon} from './pane';
import {bytes, fileKind, viewsIn, when, type FolderFile, type Post, type Source, type View} from './types';

/** The files a post saved to the folder; a chip opens the file's preview under the post. A skill's record
 * files show as that skill's views: a member reads the pipeline, not 26 account files. */
export function FileChips({post, room, token, folder, skills = []}: {post: Post; room: string; token: string; folder?: FolderFile[]; skills?: Source[]}) {
  const [open, setOpen] = useState('');
  const file = folder?.find(item => item.name === open);
  const owned = (name: string) => skills.some(skill => name.startsWith(skill.files!));
  const views = (post.files || []).some(owned) ? viewsIn(skills.filter(skill => (post.files || []).some(name => name.startsWith(skill.files!))), folder) : [];
  const chips = [...views.map(view => ({name: view.file, label: `▦ ${view.title}`, title: `Open ${view.title}`})),
    ...(post.files || []).filter(name => !owned(name)).map(name => ({name, label: `📄 ${name}`, title: `Preview ${name}`}))];
  return <>
    <p className="room-file-chips">{chips.map(chip => <button key={chip.name} type="button" className="chip room-file-chip"
      aria-expanded={open === chip.name} title={chip.title} onClick={() => setOpen(open === chip.name ? '' : chip.name)}>{chip.label}</button>)}</p>
    {open && (file
      ? <FileCard key={open} source={{room, name: open, post: post.id}} name={open} type={file.type} size={file.size} reader={roomReader(token)}
          beside={() => openBeside({kind: 'roomfile', room, name: open})}
          note={file.updated > post.created ? 'The folder copy changed after this post.' : undefined}/>
      : <p className="muted small" role="status">{open} is no longer in the room folder.</p>)}
  </>;
}

/** One folder file in the room panel, with its preview when opened. */
export function FolderEntry({file, room, token}: {file: FolderFile; room: string; token: string}) {
  const [open, setOpen] = useState(false);
  const kind = fileKind(file.name, file.type);
  return <li className="room-file-row">
    <span className="room-file-badge" data-accent={kind.accent} aria-hidden="true">{kind.label}</span>
    {/* Owner 2026-11-16: the room panel is too narrow to read a file in, so a file opens in a pane beside
      * the room where the screen has room for one, and under its name only on a phone. */}
    <button type="button" className="quiet room-file" aria-expanded={open} title={`Open ${file.name}`}
      onClick={() => paneRoom(window.innerWidth) > 0 ? openBeside({kind: 'roomfile', room, name: file.name}) : setOpen(!open)}>{file.name}</button>
    <span className="muted small num room-file-meta">{bytes(file.size)} · {file.author_name} · {when(file.updated)}</span>
    {open && <FileCard source={{room, name: file.name}} name={file.name} type={file.type} size={file.size} reader={roomReader(token)}
      beside={() => openBeside({kind: 'roomfile', room, name: file.name})}/>}
  </li>;
}

/** A skill's record files, folded into one line of the folder that opens to the list. */
export function FolderRecords({skill, files, room, token}: {skill: Source; files: FolderFile[]; room: string; token: string}) {
  return <li className="room-folder-records"><details><summary className="small">{skill.value.slice(6)} records · {plural(files.length, 'file')}</summary>
    <ul className="room-folder">{files.map(file => <FolderEntry key={file.name} file={file} room={room} token={token}/>)}</ul></details></li>;
}

/** ADR 0292 amendment 2026-11-17: the read-only views of the room's skills, first in the panel.
 * A view opens beside the room in the sandboxed file preview, which runs no script, and follows the folder. */
export function Views({views, room, token, folder}: {views: View[]; room: string; token: string; folder: FolderFile[]}) {
  const [open, setOpen] = useState('');
  const file = folder.find(item => item.name === open);
  // A view takes the place of this room's open view, so the conversation keeps its width.
  const shown = (pane: PaneSpec) => pane.kind === 'roomfile' && pane.room === room && views.some(view => view.file === pane.name);
  return <section className="room-panel-section room-pane room-views" aria-label="Views" data-tone={PANE_TONES.views}>
    <h4 className="room-pane-head"><PaneIcon name="views"/>Views</h4>
    <p className="room-views-list">{views.map(view => <button key={view.file} type="button" className="secondary small-button"
      aria-expanded={open === view.file} title={`Open ${view.title}`}
      onClick={() => paneRoom(window.innerWidth) > 0 ? openBeside({kind: 'roomfile', room, name: view.file}, shown) : setOpen(open === view.file ? '' : view.file)}>{view.title}</button>)}</p>
    {file && <FileCard key={open} source={{room, name: open}} name={open} type={file.type} size={file.size} reader={roomReader(token)}
      beside={() => openBeside({kind: 'roomfile', room, name: open})}/>}
    <p className="muted small">Made by the agent's skill from the room's records. To change a record, post it to the agent.</p>
  </section>;
}
