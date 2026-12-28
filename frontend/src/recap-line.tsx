/* The "Where was I" pill bar (ADR 0106 amendment, Proposed): a floating row over the end of the conversation. The list
 * gets the same room at its end (chat-mount.tsx), so the bar moves nothing and the text under it can be scrolled clear. */
import {closeRecap, type Recap, type RecapItem} from './recap';

export function RecapLine({recap, open, onClose}: {recap: Recap; open: (to: RecapItem['to'], opener: HTMLElement) => void; onClose: () => void}) {
  return <div className="chat-recap" role="group" aria-label="Catch-up">
    {/* In a narrow chat the items scroll sideways, so the bar keeps its height. What waits for the member is first. */}
    <div className="chat-recap-items">
      <span className={'chat-recap-lead' + (recap.items.some(item => item.news) ? '' : ' alone')}>
        <svg className="chat-recap-icon" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
          <circle cx="8" cy="8" r="6"/>
          <path d="M8 4.75V8l2.25 1.5"/>
        </svg>
        {recap.lead}
      </span>
      {recap.items.map(item => <button key={item.key} type="button" className={'chat-recap-item ' + item.kind} title={item.detail || undefined}
        onClick={event => open(item.to, event.currentTarget)}>
        <span className="chat-recap-item-text">{item.text}{item.name && <> “<bdi>{item.name}</bdi>”</>}{item.after}</span></button>)}
    </div>
    <button type="button" className="icon chat-recap-close" aria-label="Dismiss" title="Dismiss"
      onClick={() => { closeRecap(); onClose(); }}>
      <svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden="true" focusable="false">
        <path d="M2.5 2.5l7 7M9.5 2.5l-7 7"/>
      </svg>
    </button>
  </div>;
}
