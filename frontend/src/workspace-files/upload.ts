/* File uploads from the device file chooser or drag-and-drop onto the tree. */
import {ATTACHMENT_ACCEPT} from '../client';
import {list} from './listing';
import {sessionCsrf, sessionStatus} from './model';
import {dispatch, entryOf, getEpoch, getState, run} from './store';
import {join, parentOf, place, UPLOAD_COUNT, UPLOAD_LIMIT} from './types';

/* The owner (2026-10-19): an Upload button in the Files header and files dropped from the
 * device on a folder row or the tree. Choosing or dropping the files is the explicit send.
 * Files go one at a time into the selected folder, or Home, and stop at the first failure. */
export const uploadFolder = () => {
  const selected = getState().selected;
  return selected ? entryOf(selected)?.kind === 'directory' ? selected : parentOf(selected) : '';
};

const uploadable = (file: File) => file.size <= UPLOAD_LIMIT && Boolean(file.name) && !file.name.startsWith('.')
  && !/[\\/\x00-\x1f\x7f]/.test(file.name);

export const canUpload = () => {
  const state = getState(), status = sessionStatus(state);
  return status?.state === 'awake' && status.upload === true
    && state.generation !== null && Boolean(state.folders['']?.folder) && state.upload.kind !== 'uploading' && !state.manage.busy;
};

function sendUpload(file: File, path: string, generation: number, csrf: string, signal: AbortSignal,
                    progress: (value: number) => void): Promise<void> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    const abort = () => request.abort();
    const done = () => signal.removeEventListener('abort', abort);
    const fail = () => {done(); reject(new Error('Upload not confirmed. Refresh the folder before trying again. Existing names are never replaced.'));};
    const refuseType = () => {done(); reject(new Error('This type of file is not accepted. Use a document, text, code, image, audio, video or archive file, or put the file in a ZIP.'));};
    request.open('POST', '/workspace/files/upload');
    request.withCredentials = true;
    request.timeout = 60000;
    request.setRequestHeader('Content-Type', 'application/octet-stream');
    request.setRequestHeader('X-CSRFToken', csrf);
    request.setRequestHeader('X-Workspace-Path', encodeURIComponent(path));
    request.setRequestHeader('X-Workspace-Generation', String(generation));
    request.upload.onprogress = event => {if (event.lengthComputable) progress(Math.floor(event.loaded * 100 / Math.max(1, event.total)));};
    request.onerror = request.ontimeout = request.onabort = fail;
    request.onload = () => {
      if (request.status === 415) {refuseType(); return;}
      done();
      try {
        const value = JSON.parse(request.responseText);
        if (request.status !== 200 || request.responseURL !== new URL('/workspace/files/upload', location.href).href
            || Object.keys(value).sort().join(',') !== 'generation,sha256,size'
            || value.generation !== generation || value.size !== file.size
            || typeof value.sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(value.sha256)) throw new Error();
        resolve();
      } catch (_) {fail();}
    };
    signal.addEventListener('abort', abort, {once: true});
    if (signal.aborted) {done(); fail(); return;}
    request.send(file);
  });
}

export async function uploadFiles(files: File[], folder: string) {
  const state = getState();
  const generation = state.generation, csrf = sessionCsrf(state);
  if (!files.length || !canUpload() || generation === null || !csrf) return;
  if (folder && entryOf(folder)?.kind !== 'directory') return;
  const refused = files.length > UPLOAD_COUNT ? `Upload up to ${UPLOAD_COUNT} files at a time.`
    : files.some(file => !uploadable(file)) ? `${files.find(file => !uploadable(file))!.name || 'This file'} cannot be uploaded. Choose visible files up to 64 MiB each.` : '';
  if (refused) {dispatch({type: 'UPLOAD_FINISH', error: true, message: refused}); return;}
  const mine = getEpoch(), total = files.length;
  let sent = 0;
  for (const file of files) {
    dispatch({type: 'UPLOAD_START', name: file.name, folder, done: sent, total});
    try {
      await run(signal => sendUpload(file, join(folder, file.name), generation, csrf, signal, progress => {
        if (mine === getEpoch()) dispatch({type: 'UPLOAD_PROGRESS', progress});
      }));
    } catch (error) {
      if (mine !== getEpoch()) return;
      dispatch({
        type: 'UPLOAD_FINISH',
        error: true,
        message: `${file.name}: ${(error as Error).message}` + (total - sent > 1 ? ` ${total - sent - 1} more not sent.` : ''),
      });
      if (sent) void list(folder, false, false, true);
      return;
    }
    if (mine !== getEpoch()) return;
    sent++;
  }
  dispatch({type: 'UPLOAD_FINISH', error: false, message: `Uploaded ${total === 1 ? files[0].name : `${total} files`} to ${place(folder)}.`});
  const expanded = getState().expanded;
  if (folder && !expanded.includes(folder)) dispatch({type: 'SET_EXPANDED', expanded: [...expanded, folder]});
  await list(folder, false, false, true);
}

/* The device's file chooser, from an input that is not in the page, so no hidden control remains. */
export function choose() {
  const input = document.createElement('input');
  input.type = 'file'; input.multiple = true; input.accept = `${ATTACHMENT_ACCEPT},audio/*,video/*`;
  input.addEventListener('change', () => void uploadFiles(Array.from(input.files || []), uploadFolder()), {once: true});
  input.click();
}
