import {cloneElement, type ReactElement} from 'react';
// docs/editions.md (amendment of 2026-11-26): an extension may add a note to the reason field (`text` entry); the open
// edition adds none.
import {extensionText} from './slots';

/** A change's reason and the one submit button it is recorded with, in one
 * footer row at the end of their form. The label names the field and
 * the button is described by it, so neither floats between two forms. */
export function ReasonAction({id,label='Reason for this change',placeholder,multiline=false,children}: {id: string;
  label?: string; placeholder?: string; multiline?: boolean; children: ReactElement<{'aria-describedby'?: string}>}) {
  const note = extensionText('reason.note');
  return <div className="security-action-row">
    <label htmlFor={id}>{label}{note && <> <span className="security-action-note">{note}</span></>}</label>
    <div className="security-action-fields">
      {multiline?<textarea id={id} name="reason" required maxLength={500} rows={2} placeholder={placeholder}/>
        :<input id={id} name="reason" required maxLength={500} placeholder={placeholder}/>}
      {cloneElement(children,{'aria-describedby':id})}
    </div>
  </div>;
}
