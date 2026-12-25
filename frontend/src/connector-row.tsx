/* One row for each connector. A closed row shows the connector's name, one status line and at most one
 * action. By default, a closed or hidden row keeps its forms mounted so a partly entered form and a connector's
 * own reads carry on. Passing `lazy` opts non-critical rows into mounting their body on first open. */
import {useState, type ReactNode} from 'react';

export type Tone = 'ok' | 'off' | 'warn';
export type Status = {text: string; tone: Tone};

export function ConnectorRow({id, list, name, glyph, status, label, open = false, hidden = false, lazy = false, action, children}: {id?: string; list: string; name: string; glyph: ReactNode; status: Status;
    label?: string; open?: boolean; hidden?: boolean; lazy?: boolean; action?: ReactNode; children: ReactNode}) {
  const [opened, setOpened] = useState(open);
  const [everOpened, setEverOpened] = useState(open);
  const showBody = !lazy || open || opened || everOpened;
  return <section id={id} className="connector connection-provider" data-tone={status.tone} data-has-action={action && !opened ? '' : undefined} aria-label={label} hidden={hidden}>
    <details name={list} open={open} onToggle={event => {
      const isOpen = event.currentTarget.open;
      setOpened(isOpen);
      if (isOpen) setEverOpened(true);
    }}>
      <summary>
        <span className="connector-tile" aria-hidden={typeof glyph === 'string' || undefined}>{glyph}</span>
        <h3 className="connector-name">{name}</h3>
        <span className="connector-status"><span className="connector-mark" aria-hidden="true"></span>{status.text}</span>
      </summary>
      {showBody && <div className="connector-body">{children}</div>}
    </details>
    {action && !opened && <div className="connector-action">{action}</div>}
  </section>;
}
