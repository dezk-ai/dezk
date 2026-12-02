/* One row for each connector. A closed row shows the connector's name, one status line and at most one
 * action. The browser keeps one row of the list open, and a closed row's forms stay mounted, so a partly entered
 * form and a connector's own reads carry on. A hidden row also keeps its content mounted. */
import {useState, type ReactNode} from 'react';

export type Tone = 'ok' | 'off' | 'warn';
export type Status = {text: string; tone: Tone};

export function ConnectorRow({id, list, name, glyph, status, label, open = false, hidden = false, action, children}: {id?: string; list: string; name: string; glyph: ReactNode; status: Status;
    label?: string; open?: boolean; hidden?: boolean; action?: ReactNode; children: ReactNode}) {
  const [opened, setOpened] = useState(open);
  return <section id={id} className="connector connection-provider" data-tone={status.tone} aria-label={label} hidden={hidden}>
    <details name={list} open={open} onToggle={event => setOpened(event.currentTarget.open)}>
      <summary>
        <span className="connector-tile" aria-hidden={typeof glyph === 'string' || undefined}>{glyph}</span>
        <h3 className="connector-name">{name}</h3>
        <span className="connector-status"><span className="connector-mark" aria-hidden="true"></span>{status.text}</span>
      </summary>
      <div className="connector-body">{children}</div>
    </details>
    {action && !opened && <div className="connector-action">{action}</div>}
  </section>;
}
