// Random walks through the player (support/walk.mjs). After every step the window has a few seconds to tell the
// truth about the sound again: the same claims as in states.spec.mjs, no pictures. A walk that fails names its
// seed and its steps; `WALK_SEED=<seed> WALKS=1 npx playwright test walks` repeats it.
import { test, expect, TRACKS } from './support/player.mjs';
import { judge } from './support/truth.mjs';
import { plan, seeds, told, STEPS } from './support/walk.mjs';

const SETTLES_WITHIN = 8_000;   // longer than any notice the page shows after a delay

const act = {
  skip: ({ standin }) => standin.press('altx'),
  undo: async ({ standin }) => { await standin.press('altx'); await standin.press('altx') },
  end: ({ page }) => page.evaluate(() => window.__ear.jump(-1)),
  pause: ({ standin }) => standin.press('pausetoggle'),
  resume: ({ standin }) => standin.press('pausetoggle'),
  like: ({ standin }) => standin.press('altc'),
  silence: ({ standin }) => { standin.holdNext() },
  answer: ({ standin }) => standin.releaseNext(),
  lose: ({ standin }) => { const next = TRACKS.find((t) => !standin.started.has(t.videoId)); if (next) standin.loseAudio(next.videoId) },
  volume: ({ standin }, { level }) => { standin.setWindows(level) },
  wait: ({ page }) => page.waitForTimeout(2000),
};

test('a seed always gives the same walk', () => {
  expect(plan(20261214)).toEqual(plan(20261214));
  expect(plan(1)).not.toEqual(plan(2));
  for (const { step } of plan(7, 200)) expect(Object.keys(STEPS)).toContain(step);
});

test.describe('walks', () => {
  test.describe.configure({ retries: process.env.WALK_SEED ? 1 : 0 });   // a new path counts when it fails twice

  for (const seed of seeds()) {
    test(`walk ${seed}`, async ({ player, standin, page }, info) => {
      test.setTimeout(180_000);
      const steps = plan(seed), done = [];
      // A file that is missing makes the page say so in its console; that is the page working.
      player.expectError(/Failed to load resource|404/);
      await player.open();
      const truth = async (after) => {
        let facts, wrong = [];
        const until = Date.now() + SETTLES_WITHIN;
        do {
          facts = await player.facts();
          wrong = judge(facts).filter((verdict) => !verdict.ok);
          if (!wrong.length) return;
          await page.waitForTimeout(400);
        } while (Date.now() < until);
        await info.attach('walk.json', { body: JSON.stringify({ seed, steps, done: done.length, facts, wrong }, null, 2), contentType: 'application/json' });
        const picture = info.outputPath('walk.png');
        await page.screenshot({ path: picture });
        await info.attach('walk.png', { path: picture, contentType: 'image/png' });
        const said = (part) => part.text ? `"${part.text}"` : 'nothing';
        expect(wrong.map((verdict) => `${verdict.claim}: ${verdict.why}`),
          `the walk ${seed} tells the truth about the sound after ${after} ` +
          `(heard: ${facts.sound.audible ? `"${facts.sound.title ?? facts.sound.hz + ' Hz'}"` : 'nothing'} | shown: title ${said(facts.shows.title)}, ` +
          `status ${said(facts.shows.status)}, queue line ${said(facts.shows.buffer)}, marked playing: ${facts.shows.playing})\n` +
          `Steps so far:\n${told(done)}\nRepeat: WALK_SEED=${seed} WALKS=1 npx playwright test walks --project=${info.project.name}`).toEqual([]);
      };
      await truth('opening the player');
      for (const step of steps) {
        done.push(step);
        await act[step.step]({ player, standin, page }, step);
        await truth(`step ${done.length}, "${STEPS[step.step].says}"`);
      }
    });
  }
});
