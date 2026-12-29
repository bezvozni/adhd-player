"""Sound features of every prepared track, measured while its audio file still exists.

Why (The owner, 2026-12-06, recommendation bench in experiments/2026-12-recommendations): audio is kept almost
only for tracks that were listened through, so skipped tracks had no sound features and the selection
could not learn what a skip sounds like. The download worker now hands every freshly prepared file to
this module before the staging copy is removed.

What is stored (table `audio_features`, one row per track and recipe, float16 blobs):
    panns_whole / panns_first30   527 AudioSet class probabilities (PANNs Cnn14), mean over 10 s windows
    panns_emb                     2048-d PANNs embedding of the whole track
    clap_whole / clap_first30     512-d LAION CLAP audio embedding (L2-normalised); text prompts such as
                                  "calm music for deep focus" are compared later, so new prompts need no
                                  re-analysis
The work runs on one background thread with a bounded queue and uses the GPU when torch sees one. It
never delays a track becoming ready: when the models are missing or the queue is full, the track is
simply left without features. `python audio_features.py backfill` measures archived recordings.
"""
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

import ffmpeg_tool
import music
import voice_audio

RECIPE = 'panns-cnn14+clap-htsat-unfused:v1'
CLAP_MODEL = 'laion/clap-htsat-unfused'
CLAP_RATE, PANNS_RATE = 48000, 32000
WINDOW_S, FIRST_S, MAX_S = 10, 30, 600
QUEUE_LIMIT = 32
COLUMNS = ('panns_whole', 'panns_first30', 'panns_emb', 'clap_whole', 'clap_first30')

_jobs = queue.Queue(maxsize=QUEUE_LIMIT)
_thread = None
_start_lock = threading.Lock()
_models = {}
_state = {'disabled': None, 'done': 0, 'dropped': 0, 'failed': 0}


def ensure(con):
    con.execute("""create table if not exists audio_features(
        videoId text not null, recipe text not null, panns_whole blob, panns_first30 blob, panns_emb blob,
        clap_whole blob, clap_first30 blob, duration_s real, device text, created real,
        primary key(videoId, recipe)) without rowid""")


def status():
    return dict(_state, queued=_jobs.qsize(), recipe=RECIPE)


def has(con, video_id):
    ensure(con)
    return con.execute('select 1 from audio_features where videoId=? and recipe=?',
                       (video_id, RECIPE)).fetchone() is not None


def submit(video_id, data):
    """Queue one recording (bytes) for analysis; never blocks the caller."""
    if _state['disabled'] or not data or str(video_id).startswith('tt:'):
        return False
    _start()
    try:
        _jobs.put_nowait((video_id, bytes(data)))
        return True
    except queue.Full:
        _state['dropped'] += 1
        return False


def _start():
    global _thread
    with _start_lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_run, name='audio-features', daemon=True)
            _thread.start()


def _run():
    while True:
        video_id, data = _jobs.get()
        try:
            con = music.db()
            try:
                with music._lock:
                    done = has(con, video_id)
                if not done:
                    row = analyze(data)
                    if row is not None:
                        store(con, video_id, row)
            finally:
                con.close()
        except Exception as e:  # analysis is optional: log the type only, keep the worker alive
            _state['failed'] += 1
            music.log('audio features: failed', video_id, type(e).__name__)
        finally:
            _jobs.task_done()


def store(con, video_id, row):
    blob = lambda v: None if v is None else np.asarray(v, dtype='<f2').tobytes()
    with music._lock:
        ensure(con)
        con.execute("""insert or replace into audio_features
            (videoId, recipe, panns_whole, panns_first30, panns_emb, clap_whole, clap_first30, duration_s, device, created)
            values(?,?,?,?,?,?,?,?,?,?)""",
                    (video_id, RECIPE, *(blob(row.get(c)) for c in COLUMNS),
                     row.get('duration_s'), row.get('device'), time.time()))
        con.commit()
    _state['done'] += 1


def load(con, video_ids, columns=COLUMNS):
    """{videoId: {column: float32 array}} for the stored rows of the current recipe."""
    ensure(con)
    out = {}
    ids = list(video_ids)
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        sql = (f"select videoId, {', '.join(columns)} from audio_features where recipe=? and videoId in "
               f"({','.join('?' * len(part))})")
        for r in con.execute(sql, (RECIPE, *part)):
            out[r[0]] = {c: np.frombuffer(b, dtype='<f2').astype(np.float32) for c, b in zip(columns, r[1:]) if b}
    return out


def decode(data, rate):
    result = subprocess.run([str(ffmpeg_tool.ffmpeg()), '-nostdin', '-v', 'error', '-i', 'pipe:0', '-vn', '-t', str(MAX_S),
                             '-ac', '1', '-ar', str(rate), '-f', 'f32le', 'pipe:1'], input=data,
                            capture_output=True, timeout=60, check=True,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return np.frombuffer(result.stdout, dtype='<f4')


def windows(samples, rate, limit_s=None):
    """Non-overlapping 10 s windows (the last partial one zero-padded); at least one."""
    if limit_s:
        samples = samples[:int(limit_s * rate)]
    w = WINDOW_S * rate
    n = max(1, int(np.ceil(len(samples) / w)))
    padded = np.zeros(n * w, dtype=np.float32)
    padded[:len(samples)] = samples
    return padded.reshape(n, w)


def _panns_path():
    for p in (Path(voice_audio.PANNS_CKPT), Path(music.HERE, 'cache', 'rec-lab', 'models', Path(voice_audio.PANNS_CKPT).name)):
        if p.exists():
            return p
    return None


def _load_models():
    """Load PANNs and CLAP once; a missing piece disables this module (the player works without it)."""
    if _models or _state['disabled']:
        return bool(_models)
    try:
        import torch
        from panns_inference import AudioTagging
        from transformers import ClapModel, ClapProcessor
        device = 'cuda' if torch.cuda.is_available() else 'cpu'
        ckpt = _panns_path()
        if ckpt is None:
            raise FileNotFoundError('PANNs checkpoint')
        tagger = voice_audio._tagger
        if tagger is None:
            tagger = AudioTagging(checkpoint_path=str(ckpt), device=device)
            voice_audio._tagger = tagger
        clap = ClapModel.from_pretrained(CLAP_MODEL, local_files_only=True).to(device).eval()
        processor = ClapProcessor.from_pretrained(CLAP_MODEL, local_files_only=True)
        _models.update(torch=torch, device=device, panns=tagger, clap=clap, processor=processor)
        return True
    except Exception as e:
        _state['disabled'] = type(e).__name__ + (f': {e}' if isinstance(e, FileNotFoundError) else '')
        music.log('audio features: disabled', _state['disabled'])
        return False


def _panns(win):
    probs, embs = [], []
    for i in range(0, len(win), 16):
        p, e = _models['panns'].inference(win[i:i + 16])
        probs.append(p)
        embs.append(e)
    return np.concatenate(probs), np.concatenate(embs)


def _clap(win):
    torch = _models['torch']
    out = []
    for i in range(0, len(win), 8):
        inputs = _models['processor'](audios=list(win[i:i + 8]), sampling_rate=CLAP_RATE, return_tensors='pt')
        inputs = {k: v.to(_models['device']) for k, v in inputs.items()}
        with torch.no_grad():
            out.append(_models['clap'].get_audio_features(**inputs).float().cpu().numpy())
    e = np.concatenate(out)
    return e / (np.linalg.norm(e, axis=1, keepdims=True) + 1e-9)


def _unit(v):
    return v / (np.linalg.norm(v) + 1e-9)


def analyze(data):
    """Feature row for one recording, or None when the models are unavailable or the audio is empty."""
    if not _load_models():
        return None
    clap_audio = decode(data, CLAP_RATE)
    if clap_audio.size < CLAP_RATE:
        return None
    panns_audio = decode(data, PANNS_RATE)
    first = int(np.ceil(FIRST_S / WINDOW_S))
    with voice_audio._gpu:  # one GPU shared with the other model users
        probs, embs = _panns(windows(panns_audio, PANNS_RATE))
        clap = _clap(windows(clap_audio, CLAP_RATE))
    return {'panns_whole': probs.mean(0), 'panns_first30': probs[:first].mean(0), 'panns_emb': embs.mean(0),
            'clap_whole': _unit(clap.mean(0)), 'clap_first30': _unit(clap[:first].mean(0)),
            'duration_s': clap_audio.size / CLAP_RATE, 'device': _models['device']}


def backfill(limit=None, workers=4):
    """Measure the Drive archive's recordings that have no features yet.

    The analysis is slower than the downloads and every download is a whole recording in RAM, so at most
    workers*2 downloads run or wait ahead of the analysis; the next one starts when the analysis takes one.
    """
    import drive_audio
    con = music.db()
    ensure(con)
    rows = con.execute("""select d.videoId, d.name, d.file_id, d.size, d.sha256 from drive_audio d
        where not exists (select 1 from audio_features f where f.videoId=d.videoId and f.recipe=?)
        order by d.verified_at desc""", (RECIPE,)).fetchall()
    if limit:
        rows = rows[:limit]
    from collections import deque
    from concurrent.futures import ThreadPoolExecutor
    from itertools import islice
    started, done = time.time(), 0

    def fetch(r):
        try:
            return r[0], drive_audio.remote_bytes(r[1], r[2], r[3], r[4])
        except Exception as e:
            music.log('audio features: backfill read failed', r[0], type(e).__name__)
            return r[0], None

    todo = iter(rows)
    with ThreadPoolExecutor(workers) as pool:
        ahead = deque(pool.submit(fetch, r) for r in islice(todo, workers * 2))
        try:
            while ahead:
                vid, data = ahead.popleft().result()
                nxt = next(todo, None)
                if nxt is not None:
                    ahead.append(pool.submit(fetch, nxt))
                if data is None:
                    continue
                row = analyze(data)
                if row is None and _state['disabled']:
                    print('disabled:', _state['disabled'])
                    break
                if row is not None:
                    store(con, vid, row)
                    done += 1
                if done and done % 50 == 0:
                    rate = (time.time() - started) / done
                    print(f'{done}/{len(rows)} tracks, {rate:.2f} s per track, ~{rate * (len(rows) - done) / 3600:.1f} h left',
                          flush=True)
        finally:  # stopping early: downloads that have not started are dropped, not waited for
            for future in ahead:
                future.cancel()
    con.close()
    print(f'done: {done} of {len(rows)} in {(time.time() - started) / 60:.1f} min')


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'backfill':
        backfill(int(sys.argv[2]) if len(sys.argv) > 2 else None)
    else:
        print(__doc__)
