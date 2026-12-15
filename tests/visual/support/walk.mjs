// A walk: a sequence of what a listener and a worker can do, drawn from a seed. The fixed states of
// states.spec.mjs cover the situations somebody thought of; a walk reaches the ones nobody wrote down. The same
// seed always gives the same steps, so a walk that found something can be repeated.

// A small seeded generator (mulberry32): Math.random cannot be seeded.
export function dice(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6D2B79F5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// What can happen. `can` says when a step makes sense, `then` what it changes for the steps after it, `weight`
// how often it is drawn. The page replaced in place is left out until issue #92 is fixed: a replacement while no
// track plays leaves the page silent, and a walk would report that known defect again and again.
export const STEPS = {
  skip: { says: 'the listener skips the track', weight: 6, can: (now) => !now.paused },
  undo: { says: 'the listener skips and at once takes it back', weight: 1, can: (now) => !now.paused },
  end: { says: 'the track plays to its end', weight: 3, can: (now) => !now.paused },
  pause: { says: 'the listener pauses', weight: 2, can: (now) => !now.paused, then: (now) => { now.paused = true } },
  resume: { says: 'the listener resumes', weight: 6, can: (now) => now.paused, then: (now) => { now.paused = false } },
  like: { says: 'the listener likes the track', weight: 1, can: (now) => !now.paused },
  silence: { says: 'the worker stops answering', weight: 2, can: (now) => !now.silent, then: (now) => { now.silent = true } },
  answer: { says: 'the worker answers again', weight: 5, can: (now) => now.silent, then: (now) => { now.silent = false } },
  lose: { says: 'the file of the next track goes missing', weight: 1, can: () => true },
  volume: { says: 'the system volume moves', weight: 1, can: () => true },
  wait: { says: 'two seconds pass', weight: 1, can: () => true },
};

export function plan(seed, length = 12) {
  const roll = dice(seed), now = { paused: false, silent: false }, steps = [];
  while (steps.length < length) {
    const open = Object.entries(STEPS).filter(([, step]) => step.can(now));
    let pick = roll() * open.reduce((sum, [, step]) => sum + step.weight, 0);
    const [name, step] = open.find(([, s]) => (pick -= s.weight) < 0) ?? open.at(-1);
    step.then?.(now);
    steps.push(name === 'volume' ? { step: name, level: 15 + Math.floor(roll() * 80) } : { step: name });
  }
  return steps;
}

export const told = (steps) => steps.map(({ step, level }, i) => `${i + 1}. ${STEPS[step].says}${level == null ? '' : ' to ' + level + '%'}`).join('\n');

// The seeds of this run. WALK_SEED starts a new series (a scheduled run passes its run number); without it the
// same few walks repeat, so a pull request is not failed by a path nobody has seen before.
export function seeds(env = process.env) {
  const first = env.WALK_SEED ? Number(BigInt(env.WALK_SEED) % 2147483647n) : 1;
  const count = Number(env.WALKS || 2);
  return Array.from({ length: count }, (_, i) => first + i);
}
