/* ADR 0224: stage the page compiler for the host. It copies the pinned
 * TypeScript native compiler, its standard declarations, the React type
 * declarations and the page-kit interface into .artifacts/page-compiler/, with
 * a manifest that names the compiler's digest. The model worker compiles a
 * bot's page against this folder. A release archives it with the source. */
import {createHash} from 'node:crypto';
import {copyFileSync, cpSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync} from 'node:fs';
import {dirname, join} from 'node:path';
import {fileURLToPath} from 'node:url';

const frontend = dirname(fileURLToPath(import.meta.url));
const modules = join(frontend, 'node_modules');
const target = join(frontend, '..', '.artifacts', 'page-compiler');
const RUNTIME = 1;

const native = readdirSync(join(modules, '@typescript'), {withFileTypes: true})
  .find(entry => entry.isDirectory() && /^typescript-linux-(x64|arm64)$/.test(entry.name));
rmSync(target, {recursive: true, force: true});
if (native === undefined) {
  console.log('stage-page-compiler: no Linux TypeScript compiler; pages are not available on this build.');
  process.exit(0);
}
const pins = JSON.parse(readFileSync(join(frontend, 'page-compiler-notices.json'), 'utf8'));
const nativePackage = join(modules, '@typescript', native.name);
// Keep the upstream notices next to the compiler in the release source archive.
for (const [name, upstream, files] of [
  ['typescript-native', nativePackage, ['LICENSE', 'NOTICE.txt']],
  ['@types/react', join(modules, '@types', 'react'), ['LICENSE']],
  ['csstype', join(modules, 'csstype'), ['LICENSE']],
]) {
  const folder = join(target, 'notices', name);
  mkdirSync(folder, {recursive: true});
  for (const file of files) {
    const staged = join(folder, file);
    copyFileSync(join(upstream, file), staged);
    if (createHash('sha256').update(readFileSync(staged)).digest('hex') !== pins[`${name}/${file}`]) {
      throw new Error(`The page compiler notice for ${name}/${file} differs from its pin.`);
    }
  }
}
const lib = join(nativePackage, 'lib');
mkdirSync(join(target, 'tsc'), {recursive: true});
for (const name of readdirSync(lib)) {
  if (name === 'tsc' || /^lib\.[a-z0-9.]+\.d\.ts$/.test(name) || name === 'lib.d.ts') copyFileSync(join(lib, name), join(target, 'tsc', name));
}
for (const [from, to] of [[join(modules, '@types', 'react'), 'react'], [join(modules, 'csstype'), 'csstype']]) {
  mkdirSync(join(target, 'types', to), {recursive: true});
  for (const name of readdirSync(from)) if (name.endsWith('.d.ts')) copyFileSync(join(from, name), join(target, 'types', to, name));
}
mkdirSync(join(target, 'types', 'page-kit'), {recursive: true});
cpSync(join(frontend, 'src', 'page-kit', 'page-kit.d.ts'), join(target, 'types', 'page-kit', 'index.d.ts'));
const tsc = join(target, 'tsc', 'tsc');
if (!existsSync(tsc)) throw new Error('stage-page-compiler: the compiler binary is missing.');
const version = JSON.parse(readFileSync(join(nativePackage, 'package.json'), 'utf8')).version;
writeFileSync(join(target, 'manifest.json'), JSON.stringify({
  typescript: version, runtime: RUNTIME, tsc_sha256: createHash('sha256').update(readFileSync(tsc)).digest('hex'),
}) + '\n');
