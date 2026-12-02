import {existsSync} from 'node:fs';
import {resolve} from 'node:path';
import type {Plugin} from 'vite';

/* docs/editions.md: the frontend seam of the two editions. Each entry bundle that reads a slot (src/slots.tsx) first
 * imports its own extension entry `@extensions/NAME`: the chat bundle `@extensions/chat` and the Security bundle
 * `@extensions/security`. A tree that holds the commercial frontend folder (EXTENSION_ROOT, the commercial repository)
 * resolves NAME to NAME.ts in that folder, which loads only the commercial modules whose slot entries that bundle reads,
 * and a missing file fails the build. A tree without the folder (the dezk export) resolves each entry to src/no-extensions.ts.
 * A bare import of a commercial module (react) resolves from frontend/, which holds node_modules.
 * tsconfig.json maps the same names for the type check. This is packaging, not a security boundary. */
const FRONTEND = import.meta.dirname;
const EXTENSION_ROOT = resolve(FRONTEND, '../dezk_enterprise/frontend');
const PREFIX = '@extensions/';
const NO_EXTENSIONS = resolve(FRONTEND, 'src/no-extensions.ts');

export function extensionModules(): Plugin {
  const commercial = existsSync(EXTENSION_ROOT);
  return {name: 'dezk-extension-modules', enforce: 'pre', async resolveId(source, importer, options) {
    if (source.startsWith(PREFIX)) {
      const name = source.slice(PREFIX.length);
      if (!/^[a-z0-9_-]+$/.test(name)) this.error(`Invalid extension entry ${source}.`);
      if (!commercial) return NO_EXTENSIONS;
      const found = resolve(EXTENSION_ROOT, name + '.ts');
      if (!existsSync(found)) this.error(`The extension entry ${name} is not in ${EXTENSION_ROOT}.`);
      return found;
    }
    if (importer?.startsWith(EXTENSION_ROOT + '/') && !/^[./\0]/.test(source)) {
      return this.resolve(source, resolve(FRONTEND, 'src/index.tsx'), {...options, skipSelf: true});
    }
    return null;
  }};
}
