/** A deadline for one passive read or one caller's wait for shared authorization.
 * Cancel this caller without canceling another caller's authorization flight.
 */
export const READ_TIMEOUT_MS = 15000;
export async function readWithTimeout<T>(read: (signal: AbortSignal) => Promise<T>, parent?: AbortSignal, timeoutMs = READ_TIMEOUT_MS): Promise<T> {
  const controller = new AbortController();
  const abort = () => controller.abort(parent?.reason ?? new DOMException('Read canceled.', 'AbortError'));
  const expire = () => controller.abort(new DOMException('Read timed out.', 'TimeoutError'));
  let canceled!: () => void;
  const cancellation = new Promise<never>((_, reject) => {
    canceled = () => reject(controller.signal.reason);
    controller.signal.addEventListener('abort', canceled, {once: true});
  });
  const timer = setTimeout(expire, timeoutMs);
  parent?.addEventListener('abort', abort, {once: true});
  if (parent?.aborted) abort();
  try {
    if (controller.signal.aborted) return await cancellation;
    return await Promise.race([read(controller.signal), cancellation]);
  } finally {
    clearTimeout(timer);
    parent?.removeEventListener('abort', abort);
    controller.signal.removeEventListener('abort', canceled);
  }
}
