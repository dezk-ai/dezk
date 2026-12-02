import {test} from '@playwright/test';
import {execFileSync} from 'node:child_process';
import {mkdtempSync, rmSync} from 'node:fs';
import {resolve, join} from 'node:path';
import {tmpdir} from 'node:os';
import {buildCallers, measureCaller} from './harness/polling-measure';

const root = resolve(import.meta.dirname, '../..');
const comparing = process.env.BW262_COMPARE === '1';
const versions = comparing ? [
  ['before', '05e3aa76b73b15b8f3d3977bb49e9a643c08a521'],
  ['after', '39b4bb0f346c5781eb4f5b0af99f7847e6ad1869'],
  ['current', execFileSync('git', ['rev-parse', 'HEAD'], {cwd: root, encoding: 'utf8'}).trim()],
] : [['current', 'working-tree']];
const callers = {
  relay: 15_000, cards: 15_000, alerts: 10_000, announcements: 60_000,
  release: 10 * 60_000, apps: 15_000, approvals: 3000,
  rooms: 60_000, reviews: 60_000, maintenance: 5000,
  // docs/editions.md: an extension's specs measure the callers of its own modules.
};
let bundles: Map<string, string>;
let temporary: string;
test.beforeAll(async () => {
  temporary = mkdtempSync(join(tmpdir(), 'bw262-callers-'));
  bundles = await buildCallers(temporary, versions, comparing);
});
test.afterAll(() => { if (temporary) rmSync(temporary, {recursive: true}); });

for (const [label, ref] of versions) for (const [caller, interval] of Object.entries(callers)) {
  test(`actual polling caller ${label}: ${caller}`, async ({page}, testInfo) => {
    await measureCaller(page, testInfo, bundles.get(label)!, label, ref, caller, interval);
  });
}
