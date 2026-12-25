/* ADR 0178: the closed pane specs a page address carries, and the pure helpers
 * the panes use. A spec selects what a pane shows and grants nothing.
 * A source focus request is local to the open action. The address carries the message. */

export type PaneSpec = {kind: 'file'; path: string; pinned?: string} | {kind: 'version'; message: string; file: string}
  | {kind: 'attachment'; message: string; attachment: string}
  | {kind: 'steps'; message?: string} | {kind: 'sources'; message: string; focusSource?: {index: number}}
  | {kind: 'room'; room: string} | {kind: 'roomfile'; room: string; name: string} | {kind: 'activity'} | {kind: 'desktop'} | {kind: 'files'} | {kind: 'app'; app: string} | {kind: 'page'; page: string} | {kind: 'notes'; bot: string}
  | {kind: 'skill'; scope: 'platform' | 'company' | 'personal'; name: string} | {kind: 'diagram'; id: string} | {kind: 'empty'};
const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const PATH = /^[^\u0000-\u001f\u007f]{1,512}$/;
// A room folder file name is one flat name of at most 120 printable characters (room_store.file_name).
const ROOM_FILE = /^[^\u0000-\u001f\u007f/\\]{1,120}$/;
// A skill name of the install catalog or of the member's computer; an empty personal name is a new skill.
const SKILL = /^(platform|company|personal):([A-Za-z0-9][A-Za-z0-9._-]{0,127})$/;
const DIAGRAM = /^d\d{1,6}$/;
export const MARK_SECONDS = 10;

/** `file:<path>`, `file:<path>@<message>:<file>` (held on one version), `version:<message>:<file>`,
 * `attachment:<message>:<attachment>`, `steps` or `steps:<message>`, `room:<room>`, `roomfile:<room>:<file name>`, `app:<app record>`,
 * `page:<published page record>`, `skill:<scope>:<name>` or `skill:personal` (a new skill), `diagram:<session id>`, `activity`, `desktop`,
 * `notes` or `notes:<bot>`, `sources:<message>`, and `empty`. Anything else opens nothing. */
export function parsePane(value: string): PaneSpec | null {
  if (value === 'empty') return {kind: 'empty'};
  if (value === 'steps') return {kind: 'steps'};
  if (value === 'activity') return {kind: 'activity'};
  if (value === 'files') return {kind: 'files'};
  if (value === 'desktop') return {kind: 'desktop'};
  if (value === 'notes') return {kind: 'notes', bot: ''};
  if (value.startsWith('notes:')) return UUID.test(value.slice(6)) ? {kind: 'notes', bot: value.slice(6)} : null;
  if (value.startsWith('diagram:')) return DIAGRAM.test(value.slice(8)) ? {kind: 'diagram', id: value.slice(8)} : null;
  if (value === 'skill:personal') return {kind: 'skill', scope: 'personal', name: ''};
  if (value.startsWith('skill:')) {
    const match = SKILL.exec(value.slice(6));
    return match ? {kind: 'skill', scope: match[1] as 'platform' | 'company' | 'personal', name: match[2]} : null;
  }
  if (value.startsWith('app:')) return UUID.test(value.slice(4)) ? {kind: 'app', app: value.slice(4)} : null;
  if (value.startsWith('page:')) return UUID.test(value.slice(5)) ? {kind: 'page', page: value.slice(5)} : null;
  if (value.startsWith('roomfile:')) {
    const room = value.slice(9, 45), name = value.slice(46);
    return UUID.test(room) && value[45] === ':' && ROOM_FILE.test(name) && name !== '.' && name !== '..' ? {kind: 'roomfile', room, name} : null;
  }
  if (value.startsWith('room:')) return UUID.test(value.slice(5)) ? {kind: 'room', room: value.slice(5)} : null;
  if (value.startsWith('steps:')) return UUID.test(value.slice(6)) ? {kind: 'steps', message: value.slice(6)} : null;
  // The sources of one answer.
  if (value.startsWith('sources:')) return UUID.test(value.slice(8)) ? {kind: 'sources', message: value.slice(8)} : null;
  if (value.startsWith('attachment:')) {
    const ids = value.slice(11).split(':');
    return ids.length === 2 && ids.every(id => UUID.test(id)) ? {kind: 'attachment', message: ids[0], attachment: ids[1]} : null;
  }
  if (value.startsWith('version:')) {
    const [message, file] = value.slice(8).split(':');
    return UUID.test(message || '') && UUID.test(file || '') ? {kind: 'version', message, file} : null;
  }
  if (value.startsWith('file:')) {
    const body = value.slice(5), at = body.lastIndexOf('@');
    const pinned = at > 0 ? body.slice(at + 1) : '';
    const [message, file] = pinned.split(':');
    const path = at > 0 && UUID.test(message || '') && UUID.test(file || '') ? body.slice(0, at) : body;
    if (!PATH.test(path) || path.startsWith('/')) return null;
    return path === body ? {kind: 'file', path} : {kind: 'file', path, pinned};
  }
  return null;
}

export function formatPane(pane: PaneSpec): string {
  if (pane.kind === 'file') return 'file:' + pane.path + (pane.pinned ? '@' + pane.pinned : '');
  if (pane.kind === 'attachment') return `attachment:${pane.message}:${pane.attachment}`;
  if (pane.kind === 'version') return `version:${pane.message}:${pane.file}`;
  if (pane.kind === 'steps') return pane.message ? 'steps:' + pane.message : 'steps';
  if (pane.kind === 'sources') return 'sources:' + pane.message;
  if (pane.kind === 'room') return 'room:' + pane.room;
  if (pane.kind === 'roomfile') return `roomfile:${pane.room}:${pane.name}`;
  if (pane.kind === 'app') return 'app:' + pane.app;
  if (pane.kind === 'page') return 'page:' + pane.page;
  if (pane.kind === 'skill') return `skill:${pane.scope}` + (pane.name ? ':' + pane.name : '');
  if (pane.kind === 'activity') return 'activity';
  if (pane.kind === 'files') return 'files';
  if (pane.kind === 'desktop') return 'desktop';
  if (pane.kind === 'notes') return pane.bot ? 'notes:' + pane.bot : 'notes';
  if (pane.kind === 'diagram') return 'diagram:' + pane.id;
  return 'empty';
}

/** Beside the chat column: two panes, three at 2560 px or more, one on a tablet, none on a phone. */
export function paneRoom(width: number) {
  return width >= 2560 ? 3 : width > 1100 ? 2 : width > 700 ? 1 : 0;
}
/** ADR 0280: a shown file is an artifact unless it is audio or video; a diagram is an image. */
export function isArtifact(type: string) {
  return !/^(audio|video)\//.test(type);
}
/** ADR 0280: the version of a shown file among the loaded files that showed its path,
 * and whether the pane opens for it: a live first version, on a screen with room for a pane. */
export function artifactState(file: {path?: string; created?: number; type: string}, shown: readonly number[],
    loaded: number, width: number) {
  const created = file.created;
  const version = file.path && created !== undefined ? shown.filter(item => item <= created).length : 0;
  return {version, open: isArtifact(file.type) && version === 1 && (file.created ?? 0) > loaded && paneRoom(width) > 0};
}
/** The lines of `after` that are new or changed against `before`. A longest
 * common subsequence of lines, bounded: a very long file marks by position. */
type ComparisonLine = {kind: 'same' | 'added' | 'removed'; text: string};

/** One alignment supplies both sides, including ties between moved or repeated lines. */
export function comparisonLines(before: string, after: string): ComparisonLine[] {
  const a = before.split('\n'), b = after.split('\n'), rows: ComparisonLine[] = [];
  if (a.length * b.length > 4_000_000) {
    // Keep the existing work bound. Positional replacements still preserve both files.
    for (let i = 0; i < Math.max(a.length, b.length); i++) {
      if (i < a.length && i < b.length && a[i] === b[i]) rows.push({kind: 'same', text: a[i]});
      else {
        if (i < a.length) rows.push({kind: 'removed', text: a[i]});
        if (i < b.length) rows.push({kind: 'added', text: b[i]});
      }
    }
    return rows;
  }
  const lengths = Array.from({length: a.length + 1}, () => new Uint32Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i--)
    for (let j = b.length - 1; j >= 0; j--)
      lengths[i][j] = a[i] === b[j] ? lengths[i + 1][j + 1] + 1 : Math.max(lengths[i + 1][j], lengths[i][j + 1]);
  let i = 0, j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      rows.push({kind: 'same', text: a[i]}); i++; j++;
    } else if (i < a.length && (j === b.length || lengths[i + 1][j] >= lengths[i][j + 1])) {
      rows.push({kind: 'removed', text: a[i++]});
    } else rows.push({kind: 'added', text: b[j++]});
  }
  return rows;
}

export function changedLines(before: string, after: string): Set<number> {
  const changed = new Set<number>();
  let index = 0;
  for (const row of comparisonLines(before, after)) {
    if (row.kind === 'removed') continue;
    if (row.kind === 'added') changed.add(index);
    index++;
  }
  return changed;
}
