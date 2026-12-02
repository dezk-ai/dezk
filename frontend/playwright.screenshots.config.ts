import {defineConfig} from '@playwright/test';
// ADR 0154 slide screenshots rendered from the product UI with sample data; not part of `npm test`.
export default defineConfig({
  testDir: './screenshots', fullyParallel: true, timeout: 60000,
  use: {headless: true, viewport: {width: 1280, height: 720}, deviceScaleFactor: 2, colorScheme: 'light'},
});
