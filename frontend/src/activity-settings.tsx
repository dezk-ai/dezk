/* ADR 0178: the Admin Activity tab and the notice every member sees.
 * Security administrators turn people's presence on or off and set how far back the view shows bot runs.
 * The notice lists exactly what an activity viewer sees and never sees; it never names a viewer
 * to the member who was viewed (ADR 0065). */
import {Fragment, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {InfoTip} from './info-tip';
// docs/editions.md: an extension can replace the notes of this page with slot text; the open edition shows its own text.
import {slotText} from './slots';

export type ActivityNotice = {presence: boolean; retention_days: number; shared: string[]; not_shared: string[]};
export type ActivitySnapshot = {notice: ActivityNotice; retention_choices: number[]; viewers: {name: string; email: string}[]};

const days = (value: number) => value === 1 ? '1 day' : `${value} days`;

export function ActivityNoticeList({notice}: {notice: ActivityNotice}) {
  return <div className="activity-notice">
    <div className="activity-notice-col">
      <p className="activity-notice-heading">Shared with activity viewers</p>
      <ul className="activity-shared">{notice.shared.map(item => <li key={item}>{item}</li>)}</ul>
      {!notice.presence && <p className="muted small activity-notice-note">Presence is off for this company.</p>}
    </div>
    <div className="activity-notice-col">
      <p className="activity-notice-heading">Never shared</p>
      <ul className="activity-not-shared">{notice.not_shared.map(item => <li key={item}>{item}</li>)}</ul>
    </div>
    <p className="muted small activity-notice-foot">The activity view shows agent runs from up to the last {days(notice.retention_days)}. No presence history is kept.</p>
  </div>;
}

/* The member's own view, in the Account modal. */
export function ActivityNoticeSection({notice}: {notice: ActivityNotice}) {
  return <section className="account-section settings-group" id="account-activity-notice" aria-labelledby="account-activity-title">
    <div className="voice-row-label-line">
      <h4 id="account-activity-title" className="voice-group-title">Activity visibility</h4>
      <InfoTip text="People your security administrator makes activity viewers see this about everyone in the company. You are not told who looked."/>
    </div>
    <ActivityNoticeList notice={notice}/>
  </section>;
}

export function ActivitySettings({initial, csrf}: {initial: ActivitySnapshot; csrf: string}) {
  const [data, setData] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState('');
  async function save(change: {presence?: boolean; retention_days?: number}) {
    setBusy(true); setStatus('');
    try {
      const response = await fetch('/company/activity-settings', {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', Accept: 'application/json', 'X-CSRFToken': csrf}, body: JSON.stringify(change)});
      const body = await response.json().catch(() => ({}));
      if (!response.ok) { setStatus(body.error || 'The setting was not saved. Try again.'); return; }
      setData(body); setStatus('Saved. Activity viewers see the change within a few minutes.');
    } catch (_) {
      setStatus('The setting was not saved. Check your connection and try again.');
    } finally { setBusy(false); }
  }
  const {notice} = data;
  // Console v2: two-column rows, a viewers table, and the member notice beside them as a live preview.
  return <div className="activity-settings">
    <div className="activity-settings-main">
      <section className="activity-settings-panel" aria-labelledby="activity-settings-shows" data-has-status={status ? '' : undefined}>
        <h3 id="activity-settings-shows" className="cap">What the Activity page shows</h3>
        <div className="activity-settings-row">
          <div><p className="activity-settings-name">Agent activity</p>
            <p className="muted small">Each agent's state, tool names, run times and failures. No messages or files.</p></div>
          <span className="activity-settings-fixed">Always on</span></div>
        <div className="activity-settings-row">
          <div><p className="activity-settings-name">Presence of people</p>
            <p className="muted small">Whether each person is active, idle, without a signal, or offline. No history is kept. Turn this off if a works council or local law requires it.</p></div>
          <label className="activity-settings-switch"><input type="checkbox" checked={notice.presence} disabled={busy}
            aria-label="Show whether each person is active, idle, without a signal, or offline" onChange={event => save({presence: event.target.checked})}/>
            <span aria-hidden="true">{notice.presence ? 'On' : 'Off'}</span></label></div>
        <div className="activity-settings-row">
          <div><p className="activity-settings-name">Agent run history</p>
            <p className="muted small">How far back a viewer may show agent runs. Nothing is deleted.</p></div>
          <label className="activity-retention"><select value={notice.retention_days} disabled={busy}
            aria-label="Show agent runs from up to the last" onChange={event => save({retention_days: Number(event.target.value)})}>
            {data.retention_choices.map(value => <option key={value} value={value}>{days(value)}</option>)}</select></label></div>
        <p role="status" className="muted small activity-settings-status">{status}</p>
      </section>
      <section className="activity-settings-panel" aria-labelledby="activity-settings-viewers">
        <div className="activity-settings-head"><h3 id="activity-settings-viewers" className="cap">Who can see the Activity page</h3>
          <a className="activity-settings-people" href="#drawer=settings&tab=people">Grant or remove on People ›</a></div>
        <p className="small">{slotText('activity.viewer-help', 'People need the {role} role. Administrator roles do not include it.').split('{role}')
          .map((part, index) => index ? <Fragment key={index}><strong>Activity viewer</strong>{part}</Fragment> : part)}</p>
        {data.viewers.length ? <table className="audit-table activity-viewers"><thead><tr><th>Person</th><th>Email</th></tr></thead>
          <tbody>{data.viewers.map(viewer => <tr key={viewer.email}><td>{viewer.name}</td><td className="muted">{viewer.email}</td></tr>)}</tbody></table>
          : <p className="muted">Nobody has the Activity viewer role yet.</p>}
      </section>
    </div>
    <aside className="activity-settings-panel activity-settings-preview" aria-labelledby="activity-settings-told">
      <h3 id="activity-settings-told" className="cap">What members are told</h3>
      <p className="muted small">Each member sees this in their Account menu. It changes with your settings and never names the viewers.</p>
      <ActivityNoticeList notice={notice}/>
    </aside>
  </div>;
}

export function mountActivitySettings(root: HTMLElement, data: ActivitySnapshot, csrf: string) {
  const view = createRoot(root);
  view.render(<ActivitySettings initial={data} csrf={csrf}/>);
  return {clear: () => view.unmount()};
}
