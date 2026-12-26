import {defineConfig} from '@playwright/test';
import {existsSync} from 'node:fs';
import {resolve} from 'node:path';

// docs/editions.md: each edition runs the specs of its own bundle.
// A tree that holds the frontend folder of the extension package builds the commercial bundle, so it runs only the
// commercial specs there. The dezk export has no such folder: it builds the open bundle and runs the open specs.
const commercial = resolve(import.meta.dirname, '../dezk_enterprise/frontend/tests');
// Cap local workers so concurrent agent runs do not oversubscribe CPU/RAM; override with PW_WORKERS (e.g. 3 or 50%) or --workers=N.
function parseLocalWorkers(raw: string | undefined): number | string {
  if (raw === undefined || raw.trim() === '') return 2;
  const trimmed = raw.trim();
  if (/^\d+%$/.test(trimmed)) return trimmed;
  if (/^[1-9]\d*$/.test(trimmed)) return Number(trimmed);
  throw new Error(`Invalid PW_WORKERS=${JSON.stringify(raw)}; expected a positive integer or percentage (e.g. 2 or 50%).`);
}
const localWorkers = parseLocalWorkers(process.env.PW_WORKERS);
export default defineConfig({
  fullyParallel: true, timeout: 30000,
  workers: process.env.CI ? undefined : localWorkers,
  use: {headless: true},
  projects: [existsSync(commercial) ? {name: 'commercial', testDir: commercial} : {name: 'open', testDir: './tests'}],
  // CI keeps the dot output and saves per-test durations for the job artifact.
  reporter: process.env.CI ? [['dot'], ['json', {outputFile: 'playwright-report/results.json'}]] : 'list',
});
