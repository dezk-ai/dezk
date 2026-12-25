import {dismissToast, useToasts} from './toast';

export function ToastStack() {
  const toasts = useToasts();
  if (!toasts.length) return null;
  return <div id="app-toast-stack" className="app-toast-stack" aria-live="polite">
    {toasts.map(item => (
      <div
        key={item.id}
        className={'app-toast app-toast-' + item.tone}
        role="status"
        aria-live={item.tone === 'error' ? 'assertive' : 'polite'}
      >
        <span className="app-toast-dot" aria-hidden="true"/>
        <span className="app-toast-text">{item.text}</span>
        <button
          type="button"
          className="icon app-toast-dismiss"
          aria-label="Dismiss notification"
          onClick={() => dismissToast(item.id)}
        >
          <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true" focusable="false">
            <path d="M4 4l8 8M12 4l-8 8"/>
          </svg>
        </button>
      </div>
    ))}
  </div>;
}
