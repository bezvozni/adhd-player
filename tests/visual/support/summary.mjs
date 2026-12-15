// Turns Playwright's merged JSON report into the short summary shown on the workflow run:
// node support/summary.mjs report.json
import { readFileSync } from 'node:fs';

const report = JSON.parse(readFileSync(process.argv[2], 'utf8')), rows = [];
(function walk(suite, path) {
  for (const spec of suite.specs ?? []) {
    for (const test of spec.tests) {
      const last = test.results.at(-1);
      if (test.status === 'expected' || test.status === 'skipped') continue;
      const errors = (last?.errors ?? []).map((e) => (e.message ?? '').replace(/\u001b\[[0-9;]*m/g, ''));
      const claims = errors.flatMap((text) => [...text.matchAll(/^\+\s+"(.*)",?$/gm)].map((m) => m[1].replace(/\\"/g, '"')));
      const picture = errors.some((text) => text.includes('toHaveScreenshot')) ? ['the picture differs from its baseline'] : [];
      const said = [...picture, ...claims];
      rows.push(`| ${[...path, spec.title].join(' › ')} | ${test.projectName} | ${test.status === 'flaky' ? 'only sometimes: ' : ''}${said.join('<br>') || errors[0]?.split('\n')[0] || 'failed'} |`);
    }
  }
  for (const child of suite.suites ?? []) walk(child, child.file === child.title ? path : [...path, child.title]);
})({ suites: report.suites }, []);

const { expected = 0, unexpected = 0, flaky = 0 } = report.stats ?? {};
console.log(`## Visual tests\n\n${expected} passed, ${unexpected} failed, ${flaky} passed only on a retry.\n`);
if (rows.length) console.log('| State | Window | What is wrong |\n|---|---|---|\n' + rows.join('\n') + '\n\nPictures and facts: the `visual-report` artifact of this run.');
