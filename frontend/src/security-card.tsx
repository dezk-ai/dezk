import type {ReactNode} from 'react';

/** One card of the Security page: its id, title and description, then its controls. */
export function Card({id,title,description,children}: {id: string; title: string; description: string; children: ReactNode}) {
  return <section className="security-card" id={id}><div className="security-card-head"><h2>{title}</h2><p className="muted">{description}</p></div>{children}</section>;
}
