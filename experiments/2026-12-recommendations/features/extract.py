#!/usr/bin/env python3
"""Interpretable audio features for the recommendation bench (Essentia, no model downloads).

Usage:
    python3 extract.py AUDIO_DIR OUT.jsonl [--jobs 4]

AUDIO_DIR holds one audio file per track, named `<track key>.<ext>` (any format ffmpeg decodes).
For every file it writes one JSON line: {"key": ..., "features": {...}}.

Two windows are measured, because skips happen early:
  whole  the full track (what keeps you listening)
  intro  the first 30 s  (what makes you skip)

Only Essentia's classic algorithms are used (MusicExtractor without SVM models), so it runs offline
on a CPU. ML taggers (Discogs-EffNet, CLAP) are a later variant: their model files are not reachable
from the cloud sandbox yet.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor

INTRO_S = 30

# Essentia pool keys -> short names. Means of frame-level descriptors unless noted.
KEYS = {
    "rhythm.bpm": "bpm",
    "rhythm.danceability": "danceability",
    "rhythm.onset_rate": "onset_rate",
    "rhythm.beats_loudness.mean": "beats_loudness",
    "lowlevel.average_loudness": "avg_loudness",
    "lowlevel.dynamic_complexity": "dynamic_complexity",
    "lowlevel.loudness_ebu128.integrated": "lufs",
    "lowlevel.loudness_ebu128.loudness_range": "loudness_range",
    "lowlevel.spectral_centroid.mean": "centroid",
    "lowlevel.spectral_flux.mean": "flux",
    "lowlevel.spectral_complexity.mean": "spectral_complexity",
    "lowlevel.spectral_entropy.mean": "spectral_entropy",
    "lowlevel.spectral_flatness_db.mean": "flatness_db",
    "lowlevel.zerocrossingrate.mean": "zcr",
    "lowlevel.dissonance.mean": "dissonance",
    "lowlevel.pitch_salience.mean": "pitch_salience",
    "lowlevel.spectral_energyband_low.mean": "band_low",
    "lowlevel.spectral_energyband_middle_low.mean": "band_mid_low",
    "lowlevel.spectral_energyband_middle_high.mean": "band_mid_high",
    "lowlevel.spectral_energyband_high.mean": "band_high",
    "lowlevel.hfc.mean": "hfc",
    "tonal.chords_changes_rate": "chord_change_rate",
    "tonal.hpcp_entropy.mean": "hpcp_entropy",
    "tonal.key_edma.strength": "key_strength",
    "tonal.tuning_diatonic_strength": "diatonic_strength",
}


def decode(src, dst, seconds=None):
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", src, "-ac", "1", "-ar", "44100"]
    if seconds:
        cmd += ["-t", str(seconds)]
    subprocess.run(cmd + [dst], check=True)


def measure(wav):
    import essentia
    essentia.log.infoActive = False
    essentia.log.warningActive = False
    import essentia.standard as es
    pool, _ = es.MusicExtractor(lowlevelStats=["mean", "stdev"], rhythmStats=["mean"],
                                tonalStats=["mean"])(wav)
    names = set(pool.descriptorNames())
    out = {}
    for key, short in KEYS.items():
        if key in names:
            value = pool[key]
            out[short] = float(value) if not hasattr(value, "__len__") else float(value[0])
    if "lowlevel.mfcc.mean" in names:
        for i, v in enumerate(pool["lowlevel.mfcc.mean"][1:8], 1):
            out[f"mfcc{i}"] = float(v)
    if "tonal.key_edma.scale" in names:
        out["minor"] = 1.0 if pool["tonal.key_edma.scale"] == "minor" else 0.0
    if "metadata.audio_properties.length" in names:
        out["length_s"] = float(pool["metadata.audio_properties.length"])
    return out


def one(path):
    key = os.path.splitext(os.path.basename(path))[0]
    with tempfile.TemporaryDirectory() as tmp:
        whole, intro = os.path.join(tmp, "whole.wav"), os.path.join(tmp, "intro.wav")
        try:
            decode(path, whole)
            decode(path, intro, INTRO_S)
            feats = {f"whole_{k}": v for k, v in measure(whole).items()}
            feats.update({f"intro_{k}": v for k, v in measure(intro).items() if k != "length_s"})
        except Exception as e:  # a broken file must not stop the batch
            return {"key": key, "error": str(e)[:200]}
    return {"key": key, "features": feats}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio_dir")
    ap.add_argument("out")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 2)
    a = ap.parse_args()
    done = set()
    if os.path.exists(a.out):
        with open(a.out, encoding="utf-8") as f:
            done = {json.loads(line)["key"] for line in f if line.strip()}
    files = [os.path.join(a.audio_dir, n) for n in sorted(os.listdir(a.audio_dir))
             if os.path.splitext(n)[0] not in done]
    with open(a.out, "a", encoding="utf-8") as f, ProcessPoolExecutor(a.jobs) as ex:
        for i, row in enumerate(ex.map(one, files), 1):
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            print(f"{i}/{len(files)} {row['key']} {'ERR ' + row['error'] if 'error' in row else 'ok'}",
                  file=sys.stderr)


if __name__ == "__main__":
    main()
