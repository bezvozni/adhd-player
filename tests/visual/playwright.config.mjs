// Visual tests of the player page (tests/visual/README.md). The same states run in three window shapes, all in
// parallel; CI splits them over several machines with --shard.
import { defineConfig } from '@playwright/test';
import { FONT_CONFIG } from './support/fonts.mjs';

const CI = !!process.env.CI;
const SCREEN = { width: 1920, height: 1080 };
const IGNORE = ['layout.spec.mjs', 'frames.spec.mjs'];

export default defineConfig({
  testDir: '.',
  globalSetup: './support/setup.mjs',
  testMatch: '*.spec.mjs',
  outputDir: 'results',
  fullyParallel: true,
  forbidOnly: CI,
  retries: 0,                       // a state that only sometimes tells the truth is a finding, not noise
  timeout: 45_000,
  reporter: CI ? [['list'], ['github'], ['blob']] : [['list'], ['html', { outputFolder: 'report', open: 'never' }]],
  // One baseline per state and window shape. Pictures are compared where the baselines were made (Linux, the
  // pinned Chromium, the fonts from this folder's packages); on other systems only the claims are judged.
  snapshotPathTemplate: 'baselines/{projectName}/{arg}{ext}',
  ignoreSnapshots: process.platform !== 'linux',
  expect: {
    timeout: 10_000,
    // A handful of pixels, not a share of the window: one changed digit must fail in a window of any size.
    // support/screenshot.css: what differs by milliseconds from run to run stays out of the picture (#538).
    toHaveScreenshot: { animations: 'disabled', caret: 'hide', scale: 'css', maxDiffPixels: 8, stylePath: './support/screenshot.css' },
  },
  use: {
    contextOptions: { screen: SCREEN },   // the window is smaller than the screen, as on a desk
    colorScheme: 'dark',
    locale: 'en-US',
    timezoneId: 'UTC',
    serviceWorkers: 'block',
    trace: 'retain-on-failure',
    launchOptions: {
      args: ['--autoplay-policy=no-user-gesture-required', '--mute-audio', '--font-render-hinting=none'],
      env: { ...process.env, FONTCONFIG_FILE: FONT_CONFIG },   // support/fonts.mjs
    },
  },
  projects: [
    { name: 'wide', testIgnore: IGNORE, use: { viewport: { width: 1400, height: 900 } } },       // a large window: the timeline
    { name: 'small', testIgnore: IGNORE, use: { viewport: { width: 1100, height: 620 } } },      // a small window: the timeline, less room
    { name: 'docked', testIgnore: IGNORE, use: { viewport: { width: 400, height: 1040 } } },     // docked at the screen edge: the playlist
    // How well the window uses its room (#378): layout.spec.mjs sets a window and a screen of its own for every size.
    { name: 'layout', testMatch: 'layout.spec.mjs' },
    // Smooth frames (#491): measured alone on its machine, with FRAMES=1 (the Frames job of visual.yml), because tests
    // running beside it would take its frames. It sets its own windows.
    ...(process.env.FRAMES ? [{ name: 'frames', testMatch: 'frames.spec.mjs' }] : []),
  ],
});
