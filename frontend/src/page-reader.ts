/* The page's reader of the chat edge. chat-controller.ts sets it when the chat starts; the open pages and the modules
 * of an extension call it. The window name is the name that the modules of an extension and the browser tests also use.
 * The chat edge authorizes each read; this is a lookup, not a guard. */
export type PageReader = (action: string, values: unknown, signal?: AbortSignal) => Promise<any>;
const NAME = 'platformPageRead';
/** The current reader, or undefined before the chat starts. */
export const pageReader = (): PageReader | undefined => (window as any)[NAME];
export function setPageReader(reader: PageReader) {
  (window as any)[NAME] = reader;
}
