// Offline test of what a failed run turns into (findings.mjs), against a recorded report:
//   node --test tests/visual/support/findings.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { findingsFrom, plan, NEW_ISSUES_PER_RUN, LABEL, AGENT_LABEL } from './findings.mjs';

const report = JSON.parse(readFileSync(new URL('./fixtures/failed-report.json', import.meta.url), 'utf8'));
const findings = findingsFrom(report);
const by = (key) => findings.find((finding) => finding.key === key);

test('the same thing seen in three windows or three walks is one finding', () => {
  assert.deepEqual(findings.map((finding) => finding.key).sort(), [
    'picture:paused',
    'picture:queue-empty',
    'state:queue-empty|silence has a reason in the window',
    'walk|silence has a reason in the window',
  ]);
  assert.deepEqual(by('picture:paused').windows, ['wide', 'small', 'docked']);
  assert.equal(by('walk|silence has a reason in the window').sightings.length, 3);
});

test('a walk that passed on its retry is not a finding', () => {
  const seeds = by('walk|silence has a reason in the window').sightings.map((sighting) => sighting.test);
  assert.equal(seeds.includes('walk 999'), false);
});

test('a finding says what is wrong, what was heard and shown, and how to repeat it', () => {
  const state = by('state:queue-empty|silence has a reason in the window');
  assert.match(state.why, /nothing is heard and the window does not say why/);
  assert.match(state.seen, /^heard: nothing \| shown: title "No track ready"/);
  const walk = by('walk|silence has a reason in the window');
  assert.ok(walk.seed > 0);
  assert.match(walk.sightings[0].steps[0], /^1\. /);
  assert.match(walk.sightings[0].repeat, /^WALK_SEED=\d+ WALKS=1 npx playwright test walks --project=small$/);
});

test('a new finding opens an issue that carries its mark', () => {
  const actions = plan(findings, [], { run: 'https://example.test/run/1' });
  assert.deepEqual(actions.map((action) => action.do), ['open', 'open', 'open', 'open']);
  for (const action of actions) assert.deepEqual(action.labels, [LABEL, AGENT_LABEL], 'a new issue goes to the agents\' task loop too');
  const walk = actions.find((action) => action.key.startsWith('walk|'));
  assert.equal(walk.title, 'Visual tests: a walk through the player breaks this: silence has a reason in the window');
  assert.match(walk.body, /<!-- visual-finding: walk\|silence has a reason in the window -->/);
  assert.match(walk.body, /\[this run\]\(https:\/\/example\.test\/run\/1\)/);
  assert.match(walk.body, /Repeat it: `cd tests\/visual && WALK_SEED=\d+ WALKS=1 npx playwright test walks --project=small`/);
  const state = actions.find((action) => action.key.startsWith('state:'));
  assert.match(state.body, /npx playwright test -g "the worker has nothing ready: the queue is empty" --project=wide/);
});

test('a finding that has an open issue gets a comment there and no second issue', () => {
  const first = plan(findings, []).find((action) => action.key === 'picture:paused');
  const actions = plan(findings, [{ number: 7, body: 'something else' }, { number: 12, body: first.body }]);
  assert.deepEqual(actions.find((action) => action.key === 'picture:paused'), { ...actions.find((action) => action.key === 'picture:paused'), do: 'comment', number: 12 });
  assert.equal(actions.filter((action) => action.do === 'open').length, 3);
});

test('one run opens a few issues at most and leaves the rest for the next run', () => {
  const many = Array.from({ length: NEW_ISSUES_PER_RUN + 3 }, (_, i) => ({ ...by('picture:paused'), key: 'picture:state-' + i, name: 'state-' + i }));
  const actions = plan(many, []);
  assert.equal(actions.filter((action) => action.do === 'open').length, NEW_ISSUES_PER_RUN);
  assert.equal(actions.filter((action) => action.do === 'wait').length, 3);
});

test('a report without failures has no findings', () => {
  assert.deepEqual(findingsFrom({ suites: [{ specs: [{ title: 'a track plays', tests: [{ projectName: 'wide', status: 'expected', results: [{ errors: [] }] }] }] }] }), []);
});
