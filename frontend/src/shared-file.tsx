/* ADR 0280: the public page of a shared file mounts the chat's preview of the kept copy. */
import {createRoot} from 'react-dom/client';
import {SharedFile} from './file-preview';
import type {SharedFileData} from './page-preview';

export function mountSharedFile(container: HTMLElement, file: SharedFileData) {
  const root = createRoot(container);
  root.render(<SharedFile file={file}/>);
  return {unmount: () => root.unmount()};
}
