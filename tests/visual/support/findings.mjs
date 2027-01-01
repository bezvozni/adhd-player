// Turns a failed run of the visual tests into issues, so that a scheduled run that finds something tells somebody:
//   node support/findings.mjs report.json [--dry-run]
// A finding is one thing that is wrong: a claim that does not hold in a state, a claim that a walk broke, a
// picture that differs. The same finding seen in three windows, or in five walks, is one finding. A finding that
// already has an open issue gets a comment there; a new one gets an issue, a few per run at most.
// findingsFrom() and plan() are pure and tested offline (findings.test.mjs); only main() talks to GitHub.
import { readFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';
import { CLAIMS } from './truth.mjs';
import { LAYOUT_CLAIMS } from './layout.mjs';

export const LABEL = 'visual-finding';
// A new issue also carries the label that the agents' task loop takes work from, so a finding reaches an agent that
// prepares a fix as a draft pull request. Only new issues get it: a comment on an existing issue changes no labels.
export const AGENT_LABEL = 'agent-ready';
export const NEW_ISSUES_PER_RUN = 5;
const mark = (key) => `<!-- visual-finding: ${key} -->`;
const plain = (text) => (text ?? '').replace(/\u001b\[[0-9;]*m/g, '');
const claimOf = (line) => [...Object.keys(CLAIMS), ...Object.keys(LAYOUT_CLAIMS)].find((claim) => line.startsWith(claim + ': '));

// The failed claims of one error, as they are listed in the difference that expect() prints.
function claimsIn(text) {
  return [...text.matchAll(/^\+\s+"(.*)",?$/gm)].map((m) => m[1].replace(/\\"/g, '"')).flatMap((line) => {
    const claim = claimOf(line);
    // A marked claim that holds now is a fix that kept its mark: the pull request's own check shows it, no issue.
    return claim && !line.startsWith(claim + ': holds now, so issue #') ? [{ claim, why: line.slice(claim.length + 2) }] : [];
  });
}

// What one error of one failed test says, as findings without their place.
function read(text, title) {
  const state = /the window "([^"]+)" tells the truth about the sound \(([^\n]*)\)/.exec(text);
  if (state) return claimsIn(text).map(({ claim, why }) => ({ key: `state:${state[1]}|${claim}`, kind: 'state', name: state[1], claim, why, seen: state[2] }));
  const walk = /the walk (\d+) tells the truth about the sound after ([^\n]*?) \((heard: [^\n]*)\)\nSteps so far:\n([\s\S]*?)\nRepeat: ([^\n]*)/.exec(text);
  if (walk) {
    return claimsIn(text).map(({ claim, why }) => ({ key: `walk|${claim}`, kind: 'walk', claim, why,
      seed: Number(walk[1]), after: walk[2], seen: walk[3], steps: walk[4].split('\n').map((line) => line.trim()), repeat: walk[5].trim() }));
  }
  // layout.spec.mjs (#378): one finding for a state and a claim, whatever window sizes show it.
  const layout = /the layout of "([^"]+)" in a window of (\d+×\d+ on \d+×\d+(?: at [\d.]+×)?) \((\w+)\) uses its room well \(([^\n]*)\)/.exec(text);
  if (layout) return claimsIn(text).map(({ claim, why }) => ({ key: `layout:${layout[1]}|${claim}`, kind: 'layout', name: layout[1], claim, why, size: layout[2], seen: `${layout[2]} window: ${layout[4]}` }));
  const picture = /the picture of the state "([^"]+)"/.exec(text);
  if (picture) return [{ key: `picture:${picture[1]}`, kind: 'picture', name: picture[1], why: /(\d+ pixels[^\n]*different)/.exec(text)?.[1] ?? 'the picture differs from its baseline' }];
  return [{ key: `test:${title}`, kind: 'test', name: title, why: text.split('\n').find((line) => line.trim())?.replace(/^Error: /, '') ?? 'failed' }];
}

// Every failed test of a merged JSON report, grouped into findings. A test that passed on a retry is not one.
export function findingsFrom(report) {
  const found = new Map();
  (function walk(suite) {
    for (const spec of suite.specs ?? []) {
      for (const test of spec.tests) {
        if (test.status !== 'unexpected') continue;
        for (const error of test.results.at(-1)?.errors ?? []) {
          for (const finding of read(plain(error.message), spec.title)) {
            const known = found.get(finding.key) ?? { ...finding, windows: [], sightings: [] };
            if (!known.windows.includes(test.projectName)) known.windows.push(test.projectName);
            known.sightings.push({ window: test.projectName, test: spec.title, why: finding.why, seen: finding.seen, steps: finding.steps, repeat: finding.repeat, size: finding.size, suite: suite.title });
            if (finding.size && !known.sizes?.includes(finding.size)) known.sizes = [...(known.sizes ?? []), finding.size];
            found.set(finding.key, known);
          }
        }
      }
    }
    for (const child of suite.suites ?? []) walk(child);
  })({ suites: report.suites ?? [] });
  return [...found.values()];
}

const titleOf = (f) => ({
  state: `Visual tests: in the state "${f.name}" this does not hold: ${f.claim}`,
  layout: `Window layout: "${f.claim}" fails while ${f.name}`,
  walk: `Visual tests: a walk through the player breaks this: ${f.claim}`,
  picture: `Visual tests: the picture of the state "${f.name}" differs from its baseline`,
  test: `Visual tests: "${f.name}" fails`,
}[f.kind]);

function told(f, run) {
  const first = f.sightings[0], lines = [];
  if (f.kind === 'layout') lines.push(`Seen in ${run ? `[this run](${run})` : 'a run'} of the layout measure (#378), window size${f.sizes.length > 1 ? 's' : ''}: ${f.sizes.join(', ')}.`, '');
  else lines.push(`Seen in ${run ? `[this run](${run})` : 'a run'} of the visual tests, window${f.windows.length > 1 ? 's' : ''}: ${f.windows.join(', ')}.`, '');
  lines.push('**What is wrong:** ' + first.why, '');
  if (first.seen) lines.push('**Heard and shown:** ' + first.seen, '');
  if (f.kind === 'layout') {
    const drawn = /\(drawn: ([^)]+)\)/.exec(first.suite ?? '')?.[1];
    lines.push('Repeat it: `cd tests/visual && ' + (drawn ? drawn + ' ' : '') + 'npx playwright test layout -g "' + first.size + '"`', '',
      'The `visual-report` artifact of the run has the picture and the measures (`layout.json`). A fix makes the window use its room better at these sizes; it must not trade the claim for another one.', '');
  } else if (f.kind === 'walk') lines.push(`**The walk** (seed ${f.seed}), wrong after ${f.after}:`, '', ...first.steps, '', 'Repeat it: `cd tests/visual && ' + first.repeat + '`', '');
  else if (first.window === 'frames') lines.push('Repeat it, alone on the machine: `cd tests/visual && FRAMES=1 npx playwright test -g "' + first.test.replace(/"/g, '\\"') + '" --project=frames --workers=1`', '',
    'The `visual-report` artifact of the run has `frames.json`: the late frames and the scripts of the long ones (#491).', '');
  else lines.push('Repeat it: `cd tests/visual && npx playwright test -g "' + first.test.replace(/"/g, '\\"') + '" --project=' + first.window + '`', '');
  if (f.kind === 'picture') lines.push('The expected, actual and difference pictures are in the `visual-report` artifact of the run. If the new look is right, record the baseline again (tests/visual/README.md).', '');
  return lines.join('\n');
}

// What to do about the findings, given the open issues that carry the label: a comment where the finding already
// has its issue, a new issue otherwise, and no more than `limit` new issues in one run.
export function plan(findings, open, { run = '', limit = NEW_ISSUES_PER_RUN } = {}) {
  const actions = [];
  let opened = 0;
  for (const finding of findings) {
    const issue = open.find((candidate) => (candidate.body ?? '').includes(mark(finding.key)));
    if (issue) actions.push({ do: 'comment', number: issue.number, key: finding.key, body: 'Seen again.\n\n' + told(finding, run) });
    else if (opened++ < limit) {
      actions.push({ do: 'open', key: finding.key, title: titleOf(finding), labels: [LABEL, AGENT_LABEL],
        body: told(finding, run) + '\nFound by the scheduled visual tests (tests/visual/README.md). A fix removes what is wrong and, for a walk, adds the walk as a named state.\n\n' + mark(finding.key) + '\n' });
    } else actions.push({ do: 'wait', key: finding.key, title: titleOf(finding) });
  }
  return actions;
}

function main([file, flag]) {
  const dry = flag === '--dry-run', run = process.env.RUN_URL ?? '';
  const gh = (args, input) => execFileSync('gh', args, { input, encoding: 'utf8', stdio: ['pipe', 'pipe', 'inherit'] });
  const findings = findingsFrom(JSON.parse(readFileSync(file, 'utf8')));
  if (!findings.length) { console.log('No findings in this report.'); return }
  const open = dry ? [] : JSON.parse(gh(['issue', 'list', '--label', LABEL, '--state', 'open', '--limit', '200', '--json', 'number,body']));
  const actions = plan(findings, open, { run });
  if (!dry && actions.some((action) => action.do === 'open')) {
    gh(['label', 'create', LABEL, '--force', '--color', 'D4C5F9', '--description', 'Found by the scheduled visual tests']);
    // The task loop owns its label: create it only where it is missing, never change its colour or description.
    const labels = JSON.parse(gh(['label', 'list', '--search', AGENT_LABEL, '--limit', '100', '--json', 'name']));
    if (!labels.some((label) => label.name === AGENT_LABEL)) gh(['label', 'create', AGENT_LABEL, '--color', '0E8A16', '--description', 'Ready for an agent to take']);
  }
  for (const action of actions) {
    if (action.do === 'open') {
      console.log(`New issue: ${action.title}`);
      if (!dry) console.log(gh(['issue', 'create', '--title', action.title, ...action.labels.flatMap((label) => ['--label', label]), '--body-file', '-'], action.body).trim());
    } else if (action.do === 'comment') {
      console.log(`Seen again, comment on #${action.number}: ${action.key}`);
      if (!dry) gh(['issue', 'comment', String(action.number), '--body-file', '-'], action.body);
    } else console.log(`Left for the next run (${NEW_ISSUES_PER_RUN} new issues a run at most): ${action.title}`);
  }
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) main(process.argv.slice(2));
