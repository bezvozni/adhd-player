# -*- coding: utf-8 -*-
"""Listening to a whole track with PANNs CNN14 (pretrained on Google AudioSet, 527 sound classes).

2026-10-23: a fast way to tell whether a track has vocals. The tagger reads every 5 s window of the WHOLE track
(about 3 s to stream the audio as 32 kHz mono through ffmpeg, about 0.5 s to tag), and its answer feeds the vocal and
calm filters (rules/evidence.full_check) and the taste embeddings (music.embedding). audio_features.py shares the same model.

Calibration (share of 5 s windows where any voice class > 0.3): Strobe 0, Rival Consoles Persona 0, Anyma Syren 0,
Bicep Glue 0 (chops are not "singing") vs Adele Hello 0.24, Charlotte de Witte Overdrive 0.09, Boris Brejcha Gravity
(short sung part) 0.05. Clean tracks give exactly 0, hence FAST_SHARE = 0.04.

2026-10-24: after many stream requests YouTube answered "Sign in to confirm you're not a bot". That check is NOT
bypassed (no cookies, no proxies): audio requests pause for AUDIO_COOLDOWN_H and then go slowly, one at a time.
"""
import os
import subprocess
import threading
import time

import desktop
import ffmpeg_tool

# music.py imports this module at load time, so it must not import music back here (when music.py runs as the
# script, that would load a second copy of it); paths come from this file's folder, the log from music at call time.
HERE = os.path.dirname(os.path.abspath(__file__))
PANNS_CKPT = os.path.join(HERE, "models", "Cnn14_mAP=0.431.pth")  # zenodo.org/record/3987831 (authors' release)
RATE = 32000                 # what PANNs expects
WINDOW_S = 5
BATCH = 16                   # windows per inference call
MAX_TRACK_S = 20 * 60        # hour-long mixes are not tracks
MIN_TRACK_S = 10

FAST_PROB, FAST_SHARE = 0.3, 0.04
VOICE_CLASSES = ("Speech", "Narration, monologue", "Singing", "Choir", "Yodeling", "Chant", "Male singing",
                 "Female singing", "Child singing", "Synthetic singing", "Rapping", "Humming", "Vocal music", "A capella")
# 2026-10-23: lofi / chill is out: it is background music, and the player is for driving music.
# AudioSet genre/instrument classes summed over the whole track: driving vs calm.
ENERGETIC = ("Electronic dance music", "Techno", "House music", "Drum and bass", "Dubstep", "Trance music", "Electro",
             "Electronic music", "Rock music", "Heavy metal", "Punk rock", "Drum", "Drum kit", "Bass drum",
             "Snare drum", "Drum machine", "Grime music", "Breakbeat", "Synthesizer")  # no "Hip hop": lofi has beats
CALM = ("Ambient music", "New-age music", "Lullaby", "Piano", "Electric piano", "Acoustic guitar", "Strum", "Jazz",
        "Background music", "Music for children", "Classical music", "Harp", "Singing bowl", "Plucked string instrument",
        "Guitar", "Soft music", "Sad music", "Tender music", "Happy music")
MIN_ENERGY = 0.3   # calibration: Strobe 0.47/0.36, Persona 0.49/0.12, Syren 1.13/0.08 vs soave lofi 0.20/0.94, 0.19/0.36

AUDIO_MIN_GAP_S, AUDIO_COOLDOWN_H = 15, 2
COOLDOWN = os.path.join(HERE, "cache", "audio.cooldown")   # mtime = when the pause started

_gpu = threading.Lock()          # one model, one GPU: one batch at a time (audio_features.py uses it too)
_tagger = None                   # the loaded AudioTagging model, shared with audio_features.py
_yt_slots = threading.Semaphore(1)
_last_audio = [0.0]


def audio_paused():
    """True while YouTube's "not a bot" pause lasts."""
    return os.path.exists(COOLDOWN) and time.time() - os.path.getmtime(COOLDOWN) < AUDIO_COOLDOWN_H * 3600


def audio32(vid):
    """Whole track, mono float32 at 32 kHz, straight from the stream into memory; None when unavailable."""
    import numpy as np, yt_dlp
    if audio_paused():
        return None
    try:
        info = None
        with _yt_slots:
            wait = AUDIO_MIN_GAP_S - (time.time() - _last_audio[0])
            if wait > 0:
                time.sleep(wait)
            _last_audio[0] = time.time()
            try:
                with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "format": "worstaudio/bestaudio/best"}) as ydl:
                    info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)
            except Exception as e:
                if "not a bot" in str(e):
                    import music
                    open(COOLDOWN, "w").close()
                    music.log(f"audio: YouTube asks to confirm 'not a bot' — audio paused for {AUDIO_COOLDOWN_H} h (no bypass)")
                raise
        if (info.get("duration") or 0) > MAX_TRACK_S:
            return None
        hdr = "".join(f"{k}: {v}\r\n" for k, v in (info.get("http_headers") or {}).items())
        raw = subprocess.run([str(ffmpeg_tool.ffmpeg()), "-v", "error", "-headers", hdr, "-i", info["url"], "-vn", "-ac", "1",
                              "-ar", str(RATE), "-f", "f32le", "-"],
                             capture_output=True, timeout=300, check=True, creationflags=desktop.NO_WINDOW).stdout
        a = np.frombuffer(raw, dtype=np.float32)
        return a if len(a) > RATE * MIN_TRACK_S else None
    except Exception:
        return None


def _windows(a):
    import numpy as np
    w = RATE * WINDOW_S
    return np.stack([a[i:i + w] for i in range(0, len(a) - w + 1, w)])


def _tag(win):
    """PANNs over the windows: (clip-wise class probabilities per window, mean embedding). Loads the model once."""
    global _tagger
    import numpy as np, torch
    with _gpu:
        if _tagger is None:
            from panns_inference import AudioTagging
            _tagger = AudioTagging(checkpoint_path=PANNS_CKPT, device="cuda" if torch.cuda.is_available() else "cpu")
        with torch.no_grad():
            outs = [_tagger.inference(win[i:i + BATCH]) for i in range(0, len(win), BATCH)]
    return np.concatenate([o[0] for o in outs]), np.concatenate([o[1] for o in outs]).mean(0)


def _normalised(emb):
    import numpy as np
    return emb / (np.linalg.norm(emb) + 1e-9)


def embedding_of(a):
    """L2-normalised PANNs embedding of a whole track's 32 kHz samples."""
    return _normalised(_tag(_windows(a))[1])


def voice_fast(vid):
    """-> {"share": share of 5 s windows with a voice class > FAST_PROB, "voice_s": their seconds,
    "tags": top AudioSet labels of the whole track (genre/mood hints), "energy", "calm", "duration_s",
    "_emb": the float16 embedding bytes} or None (no audio)."""
    import numpy as np
    a = audio32(vid)
    if a is None:
        return None
    p, emb = _tag(_windows(a))
    emb = _normalised(emb)
    from panns_inference import labels
    vi = [labels.index(c) for c in VOICE_CLASSES]
    on = p[:, vi].max(1) > FAST_PROB
    mean = p.mean(0)
    tags = {labels[i]: round(float(mean[i]), 3) for i in np.argsort(-mean)[:12]}
    lab = {l: i for i, l in enumerate(labels)}
    energy = float(sum(mean[lab[c]] for c in ENERGETIC if c in lab))
    calm = float(sum(mean[lab[c]] for c in CALM if c in lab))
    return {"share": round(float(on.mean()), 3), "voice_s": float(on.sum() * WINDOW_S), "tags": tags,
            "energy": round(energy, 4), "calm": round(calm, 4), "duration_s": round(len(a) / RATE),
            "_emb": emb.astype(np.float16).tobytes()}


def energetic(f):
    """Driving, not lulling: enough energetic AudioSet mass and not less than the calm mass."""
    e, c = f.get("energy") or 0, f.get("calm") or 0
    return e >= MIN_ENERGY and e >= c
