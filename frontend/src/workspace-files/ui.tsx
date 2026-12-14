/* Shared UI primitives and context for workspace Files views. */
import {createContext} from 'react';

export const ViewContext = createContext('');

export const ICON = {
  folder: 'M1.5 4.5h4l1.5 1.5h7.5v7.5h-13z',
  open: 'M1.5 4.5h4l1.5 1.5h7.5v1.5 M1.5 13.5l2-6h12l-2 6z M1.5 4.5v9',
  file: 'M3.5 1.5h6l3 3v10h-9z M9.5 1.5v3h3',
};

export const ICON_UPLOAD = 'M8 11V2.5 M4.5 6L8 2.5L11.5 6 M2.5 10.5v3h11v-3';

export const Icon = ({path, filled = false}: {path: string; filled?: boolean}) => (
  <svg className="files-icon" width="14" height="14" viewBox="0 0 16 16"
    fill={filled ? 'currentColor' : 'none'} fillOpacity={filled ? 0.35 : undefined}
    stroke="currentColor" strokeWidth="1.4" aria-hidden="true">
    <path d={path}/>
  </svg>
);
