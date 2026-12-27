/* An in-app confirmation for an action that cannot be undone or that affects someone
 * else. The trigger is replaced in place by the question and two buttons, in the
 * full-width style rooms use; Escape or the cancel button keeps things as they were.
 * The confirming button is filled (or bordered in the danger colour) and the cancelling one is
 * bordered, so both read as buttons (owner, 2026-10-23).
 * The browser's own confirm() is not used: it blocks the page and looks unlike the app. */
import {useEffect, useRef, useState, type ReactNode} from 'react';
import {createPortal} from 'react-dom';

type Props = {
  /** The trigger's text, e.g. "Delete". */
  label: ReactNode;
  /** The question, stating the consequence. */
  question: ReactNode;
  /** The confirming button's text. */
  confirm: string;
  /** The cancelling button's text. */
  cancel?: string;
  /** Runs on confirm; omit when the confirming button submits its form. */
  onConfirm?: () => void | Promise<unknown>;
  /** With `wait`, the promise `onConfirm` returns keeps the question open with both buttons disabled until it
   * settles; a rejection leaves the question open for another try. */
  wait?: boolean;
  /** Form submission: the confirming button becomes type=submit with this name and value. */
  submit?: {name: string; value: string};
  className?: string;
  title?: string;
  ariaLabel?: string;
  disabled?: boolean;
  /** Open the existing question when a new keyed trigger comes from a row menu. */
  initiallyOpen?: boolean;
  danger?: boolean;
  id?: string;
  /** The accessible name of the question's group; "Confirm" when omitted. */
  groupLabel?: string;
  /** Optional headline shown above the question in modal mode. */
  heading?: string;
  /** Render the confirmation as a centered modal pop-up instead of replacing the trigger in place. */
  modal?: boolean;
};

type DialogProps = {
  /** Optional headline shown above the question. */
  heading?: string;
  /** The question, stating the consequence. */
  question: ReactNode;
  /** The confirming button's text. */
  confirm: string;
  /** The cancelling button's text. */
  cancel?: string;
  /** Style the confirming button as destructive. */
  danger?: boolean;
  /** Disable the confirming button. */
  disabled?: boolean;
  /** Disable both buttons and ignore Escape/backdrop clicks while an action is in flight. */
  pending?: boolean;
  /** Optional alert message rendered inside the modal. */
  error?: string;
  /** Accessible label fallback when `heading` is omitted. */
  groupLabel?: string;
  onConfirm: () => void;
  onCancel: () => void;
};

export function ConfirmDialog({heading, question, confirm, cancel = 'Keep', danger, disabled, pending = false,
  error, groupLabel = 'Confirm', onConfirm, onCancel}: DialogProps) {
  const yes = useRef<HTMLButtonElement>(null);
  const no = useRef<HTMLButtonElement>(null);
  const modalRef = useRef<HTMLDivElement>(null);
  const onCancelRef = useRef(onCancel);
  onCancelRef.current = onCancel;
  useEffect(() => {
    yes.current?.focus();
  }, []);
  useEffect(() => {
    if (error && !pending) no.current?.focus();
  }, [error, pending]);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        if (!pending) onCancelRef.current();
        return;
      }
      if (event.key !== 'Tab' || !modalRef.current) return;
      if (pending) { event.preventDefault(); return; }
      const buttons = [...modalRef.current.querySelectorAll<HTMLElement>('button:not([disabled])')];
      if (!buttons.length) { event.preventDefault(); return; }
      const first = buttons[0], last = buttons[buttons.length - 1];
      const active = document.activeElement;
      if (event.shiftKey && (active === first || !modalRef.current.contains(active))) {
        event.preventDefault(); last.focus();
      } else if (!event.shiftKey && (active === last || !modalRef.current.contains(active))) {
        event.preventDefault(); first.focus();
      }
    };
    document.addEventListener('keydown', onKey, true);
    return () => document.removeEventListener('keydown', onKey, true);
  }, [pending]);
  return createPortal(<div className="confirm-backdrop" onMouseDown={event => { if (event.target === event.currentTarget && !pending) onCancelRef.current(); }}>
    <div ref={modalRef} className="room-confirm confirm-modal" role="dialog" aria-modal="true" aria-label={heading || groupLabel}>
      {heading && <h3 className="confirm-modal-title">{heading}</h3>}
      <p className="confirm-modal-question">{question}</p>
      {error && <p className="confirm-modal-error" role="alert">{error}</p>}
      <div className="confirm-modal-actions">
        <button ref={yes} type="button"
          className={danger ? 'secondary small-button danger' : 'small-button'} disabled={disabled || pending}
          onClick={() => { if (!pending) onConfirm(); }}>{confirm}</button>
        <button ref={no} type="button" className="secondary small-button" disabled={pending} onClick={() => onCancelRef.current()}>{cancel}</button>
      </div>
    </div>
  </div>, document.body);
}

export function ConfirmButton({label, question, confirm, cancel = 'Keep', onConfirm, submit, className = 'secondary',
  title, ariaLabel, disabled, danger, id, initiallyOpen = false, groupLabel = 'Confirm', wait = false, heading, modal = false}: Props) {
  const [asking, setAsking] = useState(initiallyOpen);
  const [pending, setPending] = useState(false);
  const yes = useRef<HTMLButtonElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);
  useEffect(() => {
    if (!modal && asking) yes.current?.focus();
    else if (!asking && returnFocus.current) {returnFocus.current = false; trigger.current?.focus();}
  }, [asking, modal]);
  useEffect(() => {
    if (!asking) return;
    const onClosed = () => {
      if (trigger.current?.closest('#agent-settings')) {
        returnFocus.current = false;
        setAsking(false);
      }
    };
    window.addEventListener('platform:agent-settings-closed', onClosed);
    return () => window.removeEventListener('platform:agent-settings-closed', onClosed);
  }, [asking]);
  const triggerButton = <button ref={trigger} id={id} type="button" className={className} title={title} aria-label={ariaLabel}
    disabled={disabled} onClick={() => setAsking(true)}>{label}</button>;
  if (!asking) return triggerButton;
  const keep = () => {if (pending) return; returnFocus.current = true; setAsking(false);};
  const run = () => {
    const result = onConfirm?.();
    if (!wait || !(result instanceof Promise)) { setAsking(false); return; }
    setPending(true);
    result.then(() => setAsking(false), () => undefined).finally(() => setPending(false));
  };
  if (modal) {
    const submitForm = () => {
      const form = trigger.current?.form;
      if (form && submit) {
        let input: HTMLInputElement | null = null;
        if (submit.name) {
          input = document.createElement('input');
          input.type = 'hidden'; input.name = submit.name; input.value = submit.value ?? '';
          form.appendChild(input);
        }
        setAsking(false);
        try { form.requestSubmit(); }
        finally { input?.remove(); }
        return;
      }
      if (!pending) run();
    };
    return <>
      {triggerButton}
      <ConfirmDialog heading={heading} question={question} confirm={confirm} cancel={cancel}
        danger={danger} disabled={disabled} pending={pending} groupLabel={groupLabel}
        onConfirm={submit ? submitForm : run} onCancel={keep}/>
    </>;
  }
  return <span className="room-confirm" role="group" aria-label={groupLabel}
    onKeyDown={event => {if (event.key === 'Escape') {event.preventDefault(); event.stopPropagation(); keep();}}}>
    <span className="small">{question}</span>
    <button ref={yes} type={submit ? 'submit' : 'button'} name={submit?.name} value={submit?.value}
      className={danger ? 'secondary small-button danger' : 'small-button'} disabled={disabled || pending}
      onClick={submit ? undefined : () => { if (!pending) run(); }}>{confirm}</button>
    <button type="button" className="secondary small-button" disabled={pending} onClick={keep}>{cancel}</button>
  </span>;
}
