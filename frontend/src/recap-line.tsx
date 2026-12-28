/* The "Where was I" line (ADR 0106 amendment, Proposed): one quiet line over the end of the conversation. The list gets
 * the same room at its end (chat-mount.tsx), so the line moves nothing and the text under it can be scrolled clear. */
import {closeRecap, type Recap, type RecapItem} from './recap';

export function RecapLine({recap, open, onClose}: {recap: Recap; open: (to: RecapItem['to'], opener: HTMLElement) => void; onClose: () => void}) {
  return <div className="chat-recap" role="group" aria-label="Catch-up">
    {/* In a narrow chat the items scroll sideways, so the line keeps its height. What waits for the member is first. */}
    <div className="chat-recap-items">
      <span className={'chat-recap-lead muted' + (recap.items.some(item => item.news) ? '' : ' alone')}>{recap.lead}</span>
      {recap.items.map(item => <button key={item.key} type="button" className={'chat-recap-item ' + item.kind} title={item.detail || undefined}
        onClick={event => open(item.to, event.currentTarget)}>
        {item.text}{item.name && <> “<bdi>{item.name}</bdi>”</>}{item.after}</button>)}
    </div>
    <button type="button" className="icon chat-recap-close" aria-label="Dismiss" title="Dismiss"
      onClick={() => { closeRecap(); onClose(); }}><span aria-hidden="true">×</span></button>
  </div>;
}
