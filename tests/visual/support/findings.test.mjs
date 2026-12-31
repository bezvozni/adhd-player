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

// The layout measure (layout.spec.mjs, #378): a claim that fails in one state at several window sizes is one finding,
// and its issue says the sizes and how to repeat the size, also a drawn one.
test('a layout claim failing at several sizes is one finding that names the sizes', () => {
  const failure = (size, suite) => ({
    title: suite,
    specs: [{ title: 'a track plays', tests: [{ projectName: 'layout', status: 'unexpected', results: [{ errors: [{ message:
      `Error: the layout of "a track plays" in a window of ${size} on 1920×1080 (list) uses its room well (list · empty 76.9% (all empty 80.1%) · overlaps 0 · cut 0)\n\n` +
      'expect(received).toEqual(expected) // deep equality\n\n- Expected  - 1\n+ Received  + 3\n\n- Array []\n+ Array [\n' +
      '+   "the window has no large empty area: an empty area of 400×800 px at (0, 212) covers 76.9% of the window, more than 12.0%",\n+ ]' }] }] }] }],
  });
  const layout = findingsFrom({ suites: [{ title: 'layout.spec.mjs', suites: [failure('400×1040', '400×1040 on 1920×1080'), failure('350×824', '350×824 on 1920×1080 (drawn: LAYOUT_SEED=11 LAYOUT_SIZES=6)')] }] });
  assert.equal(layout.length, 1);
  assert.equal(layout[0].key, 'layout:a track plays|the window has no large empty area');
  assert.deepEqual(layout[0].sizes, ['400×1040 on 1920×1080', '350×824 on 1920×1080']);
  const [action] = plan(layout, []);
  assert.equal(action.title, 'Window layout: "the window has no large empty area" fails while a track plays');
  assert.match(action.body, /window sizes: 400×1040 on 1920×1080, 350×824 on 1920×1080/);
  assert.match(action.body, /Repeat it: `cd tests\/visual && npx playwright test layout -g "400×1040 on 1920×1080"`/);
  assert.match(action.body, /covers 76\.9% of the window/);
  const drawn = plan([{ ...layout[0], sightings: layout[0].sightings.slice(1) }], [])[0];
  assert.match(drawn.body, /LAYOUT_SEED=11 LAYOUT_SIZES=6 npx playwright test layout -g "350×824 on 1920×1080"/);
});

test('a marked claim that holds now opens no issue: the pull request that fixed it shows it', () => {
  const report = { suites: [{ title: '400×1040 on 1920×1080', specs: [{ title: 'a track plays', tests: [{ projectName: 'layout', status: 'unexpected', results: [{ errors: [{ message:
    'Error: the layout of "a track plays" in a window of 400×1040 on 1920×1080 (list) uses its room well (list · empty 5.0%)\n\n- Array []\n+ Array [\n' +
    '+   "the window has no large empty area: holds now, so issue #382 looks fixed. Remove its mark from layout.spec.mjs.",\n+ ]' }] }] }] }] }] };
  assert.deepEqual(findingsFrom(report), []);
});

// #407: a dense screen is part of the size, so its finding says how to repeat it at that density.
test('a layout finding on a dense screen names its density', () => {
  const report = { suites: [{ title: '1920×1040 on 1920×1080 at 2×', specs: [{ title: 'the music video is large', tests: [{ projectName: 'layout', status: 'unexpected', results: [{ errors: [{ message:
    'Error: the layout of "the music video is large" in a window of 1920×1040 on 1920×1080 at 2× (timeline) uses its room well (timeline · empty 6.2% · blurred 1)\n\n- Array []\n+ Array [\n' +
    '+   "no picture is shown larger than its detail: #track-screens paints its 480×360 picture at 3.48 screen px per px (788×457 px at (498, 88)), more than 1.15",\n+ ]' }] }] }] }] }] };
  const [finding] = findingsFrom(report);
  assert.equal(finding.key, 'layout:the music video is large|no picture is shown larger than its detail');
  assert.deepEqual(finding.sizes, ['1920×1040 on 1920×1080 at 2×']);
  assert.match(plan([finding], [])[0].body, /npx playwright test layout -g "1920×1040 on 1920×1080 at 2×"/);
});
