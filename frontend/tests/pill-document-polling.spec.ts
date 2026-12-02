import {test} from '@playwright/test';
import {mkdtempSync, rmSync} from 'node:fs';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {buildPills, measurePill} from './harness/polling-measure';

// docs/editions.md: an extension's specs measure the status pills of its own modules.
const baseline = '22b3ddc2cf98efb6e7c301ab5288ce3bfeae0ba4';
// Historical comparison is local evidence; current-source assertions always run.
// Ordinary CI must not need an old commit outside its shallow checkout.
const versions = process.env.BW274_COMPARE === '1' ? ['baseline', 'current'] : ['current'];
let bundles: Map<string, string>;
let temporary: string;
test.beforeAll(async () => {
  temporary = mkdtempSync(join(tmpdir(), 'pill274-'));
  bundles = await buildPills(temporary, versions, baseline);
});
test.afterAll(() => {if (temporary) rmSync(temporary, {recursive: true});});

for (const label of versions) for (const kind of ['status', 'model'] as const) {
  test(`actual global pill ${label}: ${kind}`, async ({page}, testInfo) => {
    await measurePill(page, testInfo, bundles.get(label)!, label, kind, baseline);
  });
}
