import {createRoot} from 'react-dom/client';
import {dismissToast, useToasts} from './toast';

export function ToastStack() {
  const toasts = useToasts();
  return <div id="app-toast-stack" className="app-toast-stack">
    {toasts.map(item => (
      <div
        key={item.id}
        className={'app-toast app-toast-' + item.tone}
        role={item.announce ? (item.tone === 'error' ? 'alert' : 'status') : undefined}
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

export function mountToastStack(container: HTMLElement) {
  const root = createRoot(container);
  root.render(<ToastStack/>);
  return {unmount: () => root.unmount()};
}
