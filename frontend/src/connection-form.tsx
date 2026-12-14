/* The in-place forms of Connections, shared by the open providers and by the providers of an extension
 * (docs/editions.md): a provider's action posts in place and shows its result beside the provider's connections. */
import {createContext, useContext, useRef} from 'react';
import type {FormEvent, ReactNode} from 'react';

const NAME_PATTERN = '[A-Za-z0-9._-]+';
export type Answer = {notice: string; ok: boolean; connections?: unknown};
// A provider's actions post in place and show their result beside the provider's
// connections. A native post reloaded the page, which then opened at the top.
export const InPlace = createContext<{apply: (data: Answer) => void; tell: (text: string, error: boolean) => void} | null>(null);
export function Form({action, csrf, children, className = '', id, done}: {action: string; csrf: string; children: ReactNode; className?: string; id?: string; done?: (answer: Answer) => void}) {
  const place = useContext(InPlace);
  const busy = useRef(false);
  // Outside a provider the post stays native.
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    if (!place) return;
    event.preventDefault();
    if (busy.current) return;
    const form = event.currentTarget, body = new URLSearchParams();
    new FormData(form, (event.nativeEvent as SubmitEvent).submitter).forEach((value, key) => { if (typeof value === 'string') body.append(key, value); });
    // A pasted token leaves the page with the request and does not stay in the field.
    form.querySelectorAll<HTMLInputElement>('input[type=password]').forEach(input => { input.value = ''; });
    busy.current = true; form.setAttribute('aria-busy', 'true'); place.tell('Saving…', false);
    try {
      const response = await fetch(action, {method: 'POST', body, credentials: 'same-origin', headers: {Accept: 'application/json'}});
      const data = await response.json().catch(() => null);
      if (!response.ok || typeof data?.notice !== 'string') throw new Error(response.status === 404
        ? 'This connection is no longer available. It may have changed in another window.'
        : 'The change was not confirmed. Reload Connections to see the current state.');
      place.apply(data); place.tell(data.notice, !data.ok); done?.(data);
    } catch (error) { place.tell((error as Error).message, true); }
    finally { busy.current = false; form.removeAttribute('aria-busy'); }
  };
  return <form method="post" action={action} className={className} id={id} onSubmit={submit}>
    <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>{children}</form>;
}
export function NameInput({value = '', placeholder = 'work, personal, …'}: {value?: string; placeholder?: string}) {
  return <input name="name" defaultValue={value} maxLength={63} pattern={NAME_PATTERN} placeholder={placeholder} aria-label="Connection name"/>;
}
