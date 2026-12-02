/* ADR 0224: the runtime implements every name and prop that page-kit.d.ts declares,
 * so a page that compiles on the host finds what it imports. `npm run build` checks it. */
import * as Kit from './index';
import type * as Declared from 'page-kit';

export const conformance: typeof Declared = Kit;
