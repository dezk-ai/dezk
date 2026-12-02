// The ADR 0120 revision delta shown before a network policy save. The editor
// posts its form to the preview URL, shows the findings grouped by class, and
// submits the same form with the confirmation token the preview returned.
export type Finding = {class: string; subject: string; kind: string; value: string; detail: string};
export type Delta = {schema: number; findings: Finding[]; counts: Record<string, number>; refused: boolean; truncated: boolean};
export type Preview = {delta: Delta; confirm: string; key: string};

export const CLASS_LABELS: Record<string, string> = {
  'mode-widened': 'Default policy widened',
  'new-hostname': 'Newly reachable hostnames',
  'new-address': 'Newly reachable IP ranges',
  'private-reach': 'Private or internal ranges',
  'platform-adjacent': 'Platform ranges (refused)',
  'credentialed-reach': 'Services the platform calls with credentials',
  restriction: 'Access removed',
};
const CLASS_ORDER = Object.keys(CLASS_LABELS);

export async function fetchPreview(url: string, form: HTMLFormElement, key: string): Promise<Preview> {
  const body = new FormData(form);
  body.delete('confirm');
  const response = await fetch(url, {method: 'POST', body, credentials: 'same-origin', headers: {Accept: 'application/json'}});
  const payload = await response.json().catch(() => ({}));
  if (!response.ok || !payload.delta) throw new Error(payload.error || 'The change could not be reviewed.');
  return {delta: payload.delta as Delta, confirm: String(payload.confirm), key};
}

// ADR 0120 observe mode: a change with no widening class and no platform
// finding can be observed before it is enforced; `reason` says why not.
export const WIDENING_CLASSES = ['mode-widened', 'new-hostname', 'new-address'];
export function observable(delta: Delta): boolean {
  return !delta.refused && WIDENING_CLASSES.every(cls => !(delta.counts[cls] > 0)) && !(delta.counts['platform-adjacent'] > 0);
}
export type Observe = {enabled: boolean; reason: string; onObserve: () => void};

// Without `onConfirm` the panel only informs (an egress access request's
// delta is confirmed by the Approve button beside it, not here).
export function DeltaPanel({preview, error, busy, onConfirm, idPrefix, observe}: {preview: Preview | null; error: string; busy: boolean;
  onConfirm?: () => void; idPrefix: string; observe?: Observe}) {
  if (error) return <p className="error" role="alert">{error}</p>;
  if (busy) return <p className="muted small" role="status">Reviewing the change…</p>;
  if (!preview) return null;
  const {delta} = preview;
  const classes = CLASS_ORDER.filter(cls => delta.counts[cls] > 0);
  const subjects = (cls: string) => new Set(delta.findings.filter(item => item.class === cls).map(item => item.subject)).size;
  return <section className="network-delta" id={`${idPrefix}-delta`} aria-labelledby={`${idPrefix}-delta-title`}>
    <h4 id={`${idPrefix}-delta-title`}>{onConfirm ? 'Review the change' : 'What this approval changes'}</h4>
    {delta.refused && <p className="error" role="alert">This change admits an address range that overlaps a platform range. It cannot be saved; remove or narrow that IP rule.</p>}
    {!classes.length && <p className="muted small">No member’s reachable destinations change.{onConfirm ? ' Confirm to save the revision.' : ''}</p>}
    {classes.map(cls => {
      const items = delta.findings.filter(item => item.class === cls);
      const values = [...new Set(items.map(item => item.value))];
      return <div key={cls} className="network-delta-class">
        <strong>{CLASS_LABELS[cls]} · {delta.counts[cls]}</strong>
        <p className="muted small">{values.slice(0, 12).join(', ')}{values.length > 12 ? `, and ${values.length - 12} more` : ''}
          {subjects(cls) ? ` — ${subjects(cls)} ${subjects(cls) === 1 ? 'member' : 'members'}` : ''}</p>
      </div>;
    })}
    {delta.truncated && <p className="muted small">The list is shortened; the counts are complete.</p>}
    <p className="muted small">This review informs you; it does not block a save except for platform ranges. Running computers pick up the change within a few minutes.</p>
    {!delta.refused && (onConfirm || observe) && <div className="network-delta-actions">{onConfirm && <button type="button" id={`${idPrefix}-confirm`} onClick={onConfirm}>Confirm save</button>}
      {observe && <button type="button" className="secondary" id={`${idPrefix}-observe`} disabled={!observe.enabled} onClick={observe.onObserve}>Observe this restriction</button>}
      {observe && !observe.enabled && <span className="muted small">{observe.reason}</span>}</div>}
    {observe && observe.enabled && <p className="muted small">A trial keeps the current rules in force and lists, for fourteen days, the connections the new restriction would have blocked. Nothing changes for members during the trial.</p>}
  </section>;
}
