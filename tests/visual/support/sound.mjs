// What is really heard. Every fixture track is a pure tone of its own pitch, and the page's audio elements are
// tapped with an analyser before the page code runs, so a test can ask the browser itself whether sound comes
// out, how loud it is and whose it is. Nothing here reads the page's own variables.

export const TONE_LEVEL = 0.5;                       // amplitude of every fixture tone
export const TONE_RMS = TONE_LEVEL / Math.SQRT2;     // what an analyser measures at full volume
export const SILENCE = 0.0005;                       // below this nothing is heard (the page's lowest gain gives 0.0035)

// A mono 8-bit WAV. `hz` 0 gives a silent file.
export function toneWav(seconds, hz, rate = 8000) {
  const samples = Math.round(seconds * rate), wav = Buffer.alloc(44 + samples);
  wav.write('RIFF', 0); wav.writeUInt32LE(36 + samples, 4); wav.write('WAVEfmt ', 8);
  wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(rate, 24); wav.writeUInt32LE(rate, 28); wav.writeUInt16LE(1, 32); wav.writeUInt16LE(8, 34);
  wav.write('data', 36); wav.writeUInt32LE(samples, 40);
  for (let i = 0; i < samples; i++) {
    wav[44 + i] = 128 + (hz ? Math.round(127 * TONE_LEVEL * Math.sin(2 * Math.PI * hz * i / rate)) : 0);
  }
  return wav;
}

// Runs in the page before any of its scripts: every `new Audio()` the page makes is routed through an analyser.
// The element behaves as before (the Web Audio specification requires that), so volume, mute and pause all show
// in the measurement.
export function installEar() {
  const NativeAudio = window.Audio, taps = [];
  let context = null;
  window.Audio = function (...args) {
    const audio = new NativeAudio(...args);
    context ??= new AudioContext();
    const analyser = context.createAnalyser();
    analyser.fftSize = 8192; analyser.smoothingTimeConstant = 0;
    context.createMediaElementSource(audio).connect(analyser);
    analyser.connect(context.destination);
    taps.push({ audio, analyser });
    return audio;
  };
  window.Audio.prototype = NativeAudio.prototype;
  window.__ear = {
    measure: () => taps.map(({ audio, analyser }) => {
      const wave = new Float32Array(analyser.fftSize), bins = new Float32Array(analyser.frequencyBinCount);
      analyser.getFloatTimeDomainData(wave); analyser.getFloatFrequencyData(bins);
      let sum = 0, peak = 0;
      for (const value of wave) sum += value * value;
      for (let i = 1; i < bins.length; i++) if (bins[i] > bins[peak]) peak = i;
      let src = '';
      try { src = new URL(audio.currentSrc).search } catch { /* no source yet */ }
      return { src, level: Math.sqrt(sum / wave.length), hz: peak * context.sampleRate / analyser.fftSize,
        paused: audio.paused, ended: audio.ended, position: audio.currentTime, volume: audio.volume, muted: audio.muted,
        duration: Number.isFinite(audio.duration) ? audio.duration : null, ready: audio.readyState };
    }),
    // Move the track that plays to another position, as if that much of it had been heard. A negative position
    // counts from the end of the track.
    async jump(position) {
      const audio = taps.map((tap) => tap.audio).find((a) => !a.paused && !a.ended);
      if (!audio || (position < 0 && !Number.isFinite(audio.duration))) return false;
      const seeked = new Promise((done) => audio.addEventListener('seeked', done, { once: true }));
      audio.currentTime = position < 0 ? Math.max(0, audio.duration + position) : position;
      await seeked;
      return true;
    },
    // Stop the clock of the track that plays, at one position, without pausing it: for pictures that must repeat.
    async hold(position) {
      const audio = taps.map((tap) => tap.audio).find((a) => !a.paused && !a.ended);
      if (!audio) return false;
      audio.playbackRate = 0;
      if (Math.abs(audio.currentTime - position) > 0.001) {
        const seeked = new Promise((done) => audio.addEventListener('seeked', done, { once: true }));
        audio.currentTime = position;
        await seeked;
      }
      audio.dispatchEvent(new Event('timeupdate'));
      return true;
    },
  };
}

// Two measurements a moment apart: sound counts as heard only when it is there in both.
export async function listen(page, tracks) {
  const first = await page.evaluate(() => window.__ear.measure());
  await page.waitForTimeout(250);
  const second = await page.evaluate(() => window.__ear.measure());
  const sounding = second.map((now, i) => ({ ...now, before: first[i] }))
    .filter(tap => tap.before && tap.level > SILENCE && tap.before.level > SILENCE);
  const loudest = sounding.sort((a, b) => b.level - a.level)[0] ?? null;
  const track = loudest ? tracks.find(t => Math.abs(t.hz - loudest.hz) <= Math.max(8, t.hz * 0.02)) ?? null : null;
  return {
    audible: !!loudest,
    voices: sounding.length,                     // more than one means two tracks sound at once
    level: loudest?.level ?? 0,
    track: track?.videoId ?? null,
    title: track?.title ?? null,
    hz: loudest ? Math.round(loudest.hz) : null,
    position: loudest?.position ?? null,
    moving: loudest ? loudest.position > loudest.before.position : false,
    volume: loudest?.volume ?? null,
    duration: loudest?.duration ?? null,
    elements: second.map(({ src, level, paused, position, volume, ready }) =>
      ({ src, level: +level.toFixed(4), paused, position: +position.toFixed(2), volume: +volume.toFixed(4), ready })),
  };
}
