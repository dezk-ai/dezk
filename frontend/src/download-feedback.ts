import {startDownload as start, watchDownloads as watch} from '../../tenancy/static/tenancy/download-feedback.js';

export type DownloadStatus = {message: string; busy: boolean; error?: boolean};
/** A client that reports the end of a save (download-feedback.js). */
export type DownloadWatcher = {listen: (url: string, finish: (status: DownloadStatus) => void) => () => void;
  wait: () => {message: string; ms: number} | null};
export const startDownload = start as (url: string, name: string, notify: (status: DownloadStatus) => void) => () => void;
export const watchDownloads = watch as (watcher: DownloadWatcher) => void;
