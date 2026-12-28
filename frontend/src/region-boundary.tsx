/* A crash in one region of the page shows a plain message there, and the other regions stay.
 * The console line names the region and the kind of error only. An error's own message can hold text of the
 * member, so it is not logged; for the same reason each root with a region uses CONTENT_FREE_ROOT, because React logs
 * the whole error by default. */
import {Component, type ErrorInfo, type ReactNode} from 'react';
import {createPortal} from 'react-dom';
import type {RootOptions} from 'react-dom/client';

const kindOf = (error: unknown) => error instanceof Error ? error.constructor.name : typeof error;

export const CONTENT_FREE_ROOT: RootOptions = {
  // The boundary logs what it caught.
  onCaughtError: () => {},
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
};

export class RegionBoundary extends Component<Props, {failed: boolean}> {
  state = {failed: false};
  static getDerivedStateFromError() { return {failed: true}; }
  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error('[page] region stopped:', this.props.name, kindOf(error), info.componentStack);
  }
  componentDidUpdate(previous: Props) {
    if (this.state.failed && previous.resetKey !== this.props.resetKey) this.setState({failed: false});
  }
  render() {
    if (!this.state.failed) return this.props.children;
    const {name, whole, className, into, item} = this.props;
    const Tag = item ? 'li' : 'div';
    const message = <Tag className={'region-stopped' + (className ? ' ' + className : '')} role="alert">
      <p>{name} stopped working. {whole ? 'Reload it to continue.' : 'The rest of the page still works.'}</p>
      <button type="button" className="secondary small-button" onClick={() => location.reload()}>Reload</button>
    </Tag>;
    return into ? createPortal(message, into) : message;
  }
}
