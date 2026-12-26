import {test} from '@playwright/test';
import {execFileSync} from 'node:child_process';
import {mkdirSync, mkdtempSync, rmSync} from 'node:fs';
import {resolve, join} from 'node:path';
import {tmpdir} from 'node:os';
import {buildCallers, buildPills, measureCaller, measurePill} from './harness/polling-measure';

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
// docs/editions.md: an extension's specs measure the status pills of its own modules.
const pillBaseline = '22b3ddc2cf98efb6e7c301ab5288ce3bfeae0ba4';
// Historical comparison is local evidence; current-source assertions always run.
// Ordinary CI must not need an old commit outside its shallow checkout.
const pillVersions = process.env.BW274_COMPARE === '1' ? ['baseline', 'current'] : ['current'];
let bundles: Map<string, string>;
let pillBundles: Map<string, string>;
let temporary: string;
test.beforeAll(async () => {
  test.setTimeout(120_000);
  temporary = mkdtempSync(join(tmpdir(), 'bw262-callers-'));
  const pillsDir = join(temporary, 'pills');
  mkdirSync(pillsDir, {recursive: true});
  bundles = await buildCallers(temporary, versions, comparing);
  pillBundles = await buildPills(pillsDir, pillVersions, pillBaseline);
});
test.afterAll(() => { if (temporary) rmSync(temporary, {recursive: true}); });

for (const [label, ref] of versions) for (const [caller, interval] of Object.entries(callers)) {
  test(`actual polling caller ${label}: ${caller}`, async ({page}, testInfo) => {
    await measureCaller(page, testInfo, bundles.get(label)!, label, ref, caller, interval);
  });
}

for (const label of pillVersions) for (const kind of ['status', 'model'] as const) {
  test(`actual global pill ${label}: ${kind}`, async ({page}, testInfo) => {
    await measurePill(page, testInfo, pillBundles.get(label)!, label, kind, pillBaseline);
  });
}
