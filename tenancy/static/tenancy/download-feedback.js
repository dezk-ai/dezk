// UI feedback only. File access still uses the existing authenticated routes.
// An extension may register a watcher that reports the end of a save (`watchDownloads`).
let watcher = null;
export function watchDownloads(value) { watcher = value; }

export function startDownload(url, name, notify) {
  const address = new URL(url, location.href);
  if (address.origin !== location.origin) throw new Error('This download is not from this site.');
  // Late results must not complete a newer attempt at the same file.
  if (address.protocol !== 'blob:') address.searchParams.set('download', crypto.randomUUID());
  let active = true, timer, stop;
  const cleanup = () => {
    active = false;
    clearTimeout(timer);
    stop?.();
  };
  const finish = status => { if (!active) return; cleanup(); notify(status); };
  stop = watcher?.listen(address.href, finish);
  notify({busy: true, message: 'Starting download…'});
  try {
    const link = document.createElement('a');
    link.href = address.href; link.download = name; link.rel = 'noopener';
    document.body.append(link); link.click(); link.remove();
    if (active) {
      const wait = watcher?.wait() ?? {message: 'Download started — check your downloads.', ms: 1500};
      notify({busy: true, message: wait.message});
      timer = setTimeout(() => finish({busy: false, message: 'Download started — check your downloads to confirm.'}), wait.ms);
    }
  } catch (error) { cleanup(); throw error; }
  return cleanup;
}
