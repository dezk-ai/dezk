/* docs/editions.md: the Vite build, TypeScript transform and seam plugin for a spec that builds its own fixture.
 * A spec of an extension package imports them from this file, because only frontend/ holds
 * node_modules. The plugin resolves the bare imports of an extension module from frontend/. */
export {build, transformWithOxc} from 'vite';
export {extensionModules} from '../../vite.extensions';
