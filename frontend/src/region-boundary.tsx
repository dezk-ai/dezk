/* A crash in one region of the page shows a plain message there, and the other regions stay.
 * The console line names the region and the kind of error only. An error's own message can hold text of the
 * member, so it is not logged; for the same reason each root with a region uses CONTENT_FREE_ROOT, because React logs
 * the whole error by default. */
import {Component, type ErrorInfo, type ReactNode} from 'react';
import {createPortal} from 'react-dom';
import type {RootOptions} from 'react-dom/client';

const ALLOWED_ERROR_NAMES = new Set([
  'Error', 'TypeError', 'RangeError', 'SyntaxError', 'ReferenceError', 'URIError', 'EvalError',
  'DOMException', 'AbortError', 'QuotaExceededError', 'SecurityError', 'NotAllowedError',
  'NotFoundError', 'NetworkError', 'InvalidStateError', 'DataCloneError', 'TimeoutError',
  'EncodingError', 'OperationError', 'UnknownError', 'ConstraintError', 'TransactionInactiveError',
  'VersionError', 'NotSupportedError', 'HierarchyRequestError', 'IndexSizeError', 'WrongDocumentError',
]);
const kindOf = (error: unknown) => {
  if (error instanceof Error) {
    return typeof error.name === 'string' && ALLOWED_ERROR_NAMES.has(error.name) ? error.name : 'Error';
  }
  return typeof error;
};

const FLOATING_STACK_ID = 'region-stopped-stack';
function getFloatingStack(): HTMLElement | null {
  if (typeof document === 'undefined' || !document.body) return null;
  let stack = document.getElementById(FLOATING_STACK_ID);
  if (!stack) {
    stack = document.createElement('div');
    stack.id = FLOATING_STACK_ID;
    stack.className = 'region-stopped-stack';
    document.body.appendChild(stack);
  }
  return stack;
}

export const CONTENT_FREE_ROOT: RootOptions = {
  // RegionBoundary logs what it catches; keep other boundaries visible.
  onCaughtError: (error, info) => {
    if (!(info.errorBoundary instanceof RegionBoundary)) {
      console.error('[page] caught:', kindOf(error), info.componentStack);
    }
  },
  onUncaughtError: error => console.error('[page] stopped:', kindOf(error)),
  onRecoverableError: error => console.error('[page] recovered:', kindOf(error)),
};

type Props = {
  /** The region in the words of the message, such as "The conversation". */
  name: string;
  /** The whole page: nothing else of it works. */
  whole?: boolean;
  children: ReactNode;
  /** The class of the region, so the message takes its place in the layout. */
  className?: string;
  /** Where the message shows, for a region that draws only through portals. */
  into?: Element | null;
  /** The message is an item of the list that it shows in. */
  item?: boolean;
  /** Another value, such as another conversation, draws the region again. */
  resetKey?: string;
  /** Runs when the region catches an error and stops rendering its children. */
  onStopped?: () => void;
};

export class RegionBoundary extends Component<Props, {failed: boolean; dismissed: boolean}> {
  state = {failed: false, dismissed: false};
  static getDerivedStateFromError() { return {failed: true, dismissed: false}; }
  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error('[page] region stopped:', this.props.name, kindOf(error), info.componentStack);
    this.props.onStopped?.();
  }
  componentDidUpdate(previous: Props) {
    if ((this.state.failed || this.state.dismissed) && previous.resetKey !== this.props.resetKey) {
      this.setState({failed: false, dismissed: false});
    }
  }
  render() {
    if (!this.state.failed) return this.props.children;
    const {name, whole, className, into, item} = this.props;
    const floating = Boolean(className?.split(/\s+/).includes('floating'));
    if (floating && this.state.dismissed) return null;
    const Tag = item ? 'li' : 'div';
    const message = <Tag className={'region-stopped' + (className ? ' ' + className : '')} role="alert">
      <div className="region-stopped-head">
        <p>{name} stopped working.{whole ? ' Reload it to continue.' : ''}</p>
        {floating && <button type="button" className="icon region-stopped-dismiss" aria-label={`Dismiss ${name} notice`}
          onClick={() => this.setState({dismissed: true})}>
          <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true" focusable="false">
            <path d="M4 4l8 8M12 4l-8 8"/>
          </svg>
        </button>}
      </div>
      <div className="region-stopped-actions">
        {!whole && <button type="button" className="secondary small-button" onClick={() => this.setState({failed: false, dismissed: false})}>Try again</button>}
        <button type="button" className="secondary small-button" onClick={() => location.reload()}>Reload page</button>
      </div>
    </Tag>;
    const target = floating ? (getFloatingStack() ?? into) : into;
    return target ? createPortal(message, target) : message;
  }
}
