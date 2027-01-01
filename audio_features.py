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
simply left without features. `python audio_features.py backfill` measures archived recordings: decoding and the
CLAP input features run in a few low-priority CPU processes, the models in the main process (#476).
"""
import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

import ffmpeg_tool
import moments
import music
import player_paths
import snippets
import voice_audio

RECIPE = 'panns-cnn14+clap-htsat-unfused:v1'
CLAP_MODEL = 'laion/clap-htsat-unfused'
CLAP_RATE, PANNS_RATE = 48000, 32000
WINDOW_S, FIRST_S, MAX_S = 10, 30, 600
QUEUE_LIMIT = 32
CLAP_BATCH, PANNS_BATCH = 8, 16   # the player's own path, on a GPU it shares
BACKFILL_CLAP_BATCH = 32          # the backfill has the GPU to itself
FAILED_IN_A_ROW = 50   # the backfill stops when this many recordings fail one after another (login gone, disk full)
WANTED_REFRESH_S = 120   # how often the backfill asks again which tracks the player needs measured now
WANTED_PLAYS = 200       # the latest plays the backfill measures first
WANTED_LOOKUPS = 500     # at most this many tracks archived since the start are looked up per refresh
COLUMNS = ('panns_whole', 'panns_first30', 'panns_emb', 'clap_whole', 'clap_first30')
SNIPPET_RECIPE = snippets.recipe(moments.VERSION)   # what the backfill's snippets are made by (#543)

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


def _load_models(require_panns=True):
    """Load PANNs and CLAP once; a missing piece disables this module (the player works without it).

    The backfill may pass require_panns=False: without the PANNs checkpoint it stores CLAP alone and leaves the
    PANNs columns empty (#476). The player's own path keeps requiring both.
    """
    if _models or _state['disabled']:
        return bool(_models) and (_models['panns'] is not None or not require_panns)
    try:
        import torch
        from transformers import ClapModel, ClapProcessor
        device = 'cuda' if torch.cuda.is_available() else 'cpu'
        ckpt = _panns_path()
        tagger = voice_audio._tagger
        if tagger is None and ckpt is not None:
            from panns_inference import AudioTagging
            tagger = AudioTagging(checkpoint_path=str(ckpt), device=device)
            voice_audio._tagger = tagger
        if tagger is None and require_panns:
            raise FileNotFoundError('PANNs checkpoint')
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
    for i in range(0, len(win), PANNS_BATCH):
        p, e = _models['panns'].inference(win[i:i + PANNS_BATCH])
        probs.append(p)
        embs.append(e)
    return np.concatenate(probs), np.concatenate(embs)


def clap_inputs(processor, win):
    """The CLAP model's inputs for 10 s windows (CPU work: the mel features), as numpy arrays.

    Every window is exactly the model's 10 s, so the processor neither pads nor crops at random: computing the
    windows together or in batches gives the same features.
    """
    inputs = processor(audios=list(win), sampling_rate=CLAP_RATE, return_tensors='np')
    return {k: np.asarray(v) for k, v in inputs.items()}


def _clap_from_inputs(inputs, size=None):
    torch = _models['torch']
    size = size or CLAP_BATCH
    out = []
    n = len(next(iter(inputs.values())))
    for i in range(0, n, size):
        batch = {k: torch.from_numpy(np.ascontiguousarray(v[i:i + size])).to(_models['device'])
                 for k, v in inputs.items()}
        with torch.no_grad():
            out.append(_models['clap'].get_audio_features(**batch).float().cpu().numpy())
    e = np.concatenate(out)
    return e / (np.linalg.norm(e, axis=1, keepdims=True) + 1e-9)


def _clap(win):
    return _clap_from_inputs(clap_inputs(_models['processor'], win))


def _unit(v):
    return v / (np.linalg.norm(v) + 1e-9)


def prepare(data, processor, panns=True):
    """The CPU half of the analysis: decoded windows and CLAP inputs, or None when the audio is under a second."""
    clap_audio = decode(data, CLAP_RATE)
    if clap_audio.size < CLAP_RATE:
        return None
    return {'clap': clap_inputs(processor, windows(clap_audio, CLAP_RATE)),
            'panns': windows(decode(data, PANNS_RATE), PANNS_RATE) if panns else None,
            'duration_s': clap_audio.size / CLAP_RATE}


def embed(prepared, clap_batch=None):
    """The model half: one feature row from prepare()'s output (PANNs columns empty when PANNs is not loaded)."""
    first = int(np.ceil(FIRST_S / WINDOW_S))
    row = {'duration_s': prepared['duration_s'], 'device': _models['device']}
    with voice_audio._gpu:  # one GPU shared with the other model users
        if _models['panns'] is not None and prepared['panns'] is not None:
            probs, embs = _panns(prepared['panns'])
            row.update(panns_whole=probs.mean(0), panns_first30=probs[:first].mean(0), panns_emb=embs.mean(0))
        clap = _clap_from_inputs(prepared['clap'], clap_batch)
    row.update(clap_whole=_unit(clap.mean(0)), clap_first30=_unit(clap[:first].mean(0)))
    return row


def analyze(data):
    """Feature row for one recording, or None when the models are unavailable or the audio is empty."""
    if not _load_models():
        return None
    prepared = prepare(data, _models['processor'])
    return None if prepared is None else embed(prepared)


_prep = {}


def _prep_init():
    """A backfill CPU process: low priority, its own CLAP processor (no model, no GPU)."""
    lower_priority()
    try:
        import torch
        torch.set_num_threads(1)
    except ImportError:
        pass
    from transformers import ClapProcessor
    _prep['processor'] = ClapProcessor.from_pretrained(CLAP_MODEL, local_files_only=True)


def _prep_one(data, panns, snip=False):
    return prepare(data, _prep['processor'], panns), (_snippet_or_none(data) if snip else None)


def _prep_here(data, panns, snip=False):
    """_prep_one in this process (processes=0): the loaded processor, prepare() looked up at call time."""
    return prepare(data, _models['processor'], panns), (_snippet_or_none(data) if snip else None)


def _snip_one(data):
    """A CPU process of the snippets-only pass (lower_priority is its initializer): no models, only the snippet."""
    return None, _snippet_or_none(data)


def snippet(data, ffmpeg=None):
    """(blob, parts) of one recording (#543): its moments (moments.find) cut by snippets.cut; (None, []) when it is
    under LENGTH_S. parts carry each moment's score and sources, so a later finder can be compared with this one."""
    ffmpeg = ffmpeg or ffmpeg_tool.ffmpeg()
    samples = moments.decode(data, ffmpeg)
    if len(samples) < moments.RATE * moments.LENGTH_S:
        return None, []
    found = moments.find(samples)
    names = ['head' if m['kind'] == 'head' else f'moment{i}' for i, m in enumerate(found)]
    blob, parts = snippets.cut(data, list(zip(names, (m['start_s'] for m in found))), ffmpeg,
                               len(samples) / moments.RATE)
    by_name = dict(zip(names, found))
    for part in parts:
        part.update(score=by_name[part['kind']]['score'], sources=by_name[part['kind']]['sources'])
    return blob, parts


def _snippet_or_none(data):
    """(blob, parts); None when the recording is too short for one; {'failed': error type} when it could not be
    made. A snippet is optional, the features are not: the caller counts failures and stops cutting after a run."""
    try:
        blob, parts = snippet(data)
        return (blob, parts) if blob else None
    except Exception as e:   # ffmpeg failed or the audio is odd
        return {'failed': type(e).__name__}


def lower_priority():
    """Below-normal priority for this process; on Windows its children (ffmpeg, the CPU processes) inherit it."""
    try:
        import psutil
        psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS if os.name == 'nt' else 10)
        return True
    except Exception:
        return False


def _cached_copy(drive_audio, r):
    """The disk cache's copy of a drive_audio row (videoId, name, file_id, size, sha256) if it is exactly that
    recording, else None. Read without touching the file: the cache's own order of use stays the player's."""
    try:
        path = drive_audio._disk_path(r[4], r[1])
        if path.stat().st_size != r[3]:
            return None
        data = path.read_bytes()
    except (OSError, ValueError):
        return None
    return data if len(data) == r[3] and hashlib.sha256(data).hexdigest() == r[4] else None


def _write_progress(path, values):
    """Best effort: on Windows the replace fails while someone reads the file; that write is skipped."""
    if not path:
        return
    try:
        tmp = Path(str(path) + '.tmp')
        tmp.write_text(json.dumps(values), encoding='utf-8')
        os.replace(tmp, path)
    except OSError:
        pass



def _features_done(complete=''):
    """The condition (one parameter: the recipe) that a recording `d` is measured already."""
    return f"exists (select 1 from audio_features f where f.videoId=d.videoId and f.recipe=? {complete})"


SNIPPET_DONE = "exists (select 1 from snip.snippet s where s.videoId=d.videoId and s.recipe=?)"


def _order_sql(con, complete='', done=None):
    """The backfill's start-up order: tracks the listener played (the selection compares the next track with them),
    then the pool the selection picks from, then the rest of the archive, newest first. Each `in (select ...)` is
    read once: plays has no videoId index, and a per-recording exists() scanned it for every recording, minutes
    on the PC, with a read snapshot that kept the WAL from being checkpointed."""
    first = [f'd.videoId in (select videoId from {t}) desc' for t in ('plays', 'pool') if
             con.execute("select 1 from sqlite_master where type='table' and name=?", (t,)).fetchone()]
    return f"""select d.videoId, d.name, d.file_id, d.size, d.sha256 from drive_audio d
        where not {done or _features_done(complete)}
        order by {', '.join(first + ['d.verified_at desc'])}"""


def wanted_now(con):
    """The tracks the player needs measured now, most needed first: the latest plays (the selection compares the
    next track with the session's plays), the play queue, and the options last offered (the file beside the
    database that player.py keeps). Tracks already measured are left out by the caller."""
    ids = []
    tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    if 'plays' in tables:
        ids += [r[0] for r in con.execute('select videoId from plays order by id desc limit ?', (WANTED_PLAYS,))]
    if 'play_queue' in tables and 'videoId' in {r[1] for r in con.execute('pragma table_info(play_queue)')}:
        ids += [r[0] for r in con.execute('select videoId from play_queue')]
    try:
        answer = json.loads((Path(music.DB).parent / 'last-options.json').read_text(encoding='utf-8'))['answer']
        ids += [t['videoId'] for key in ('tracks', 'exploration', 'spare') for t in answer.get(key) or []]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return ids


def _ordered(con, rows, wanted, refresh_s, complete, report, done=None, param=RECIPE):
    """The backfill's recordings in order; every refresh_s seconds the tracks wanted(con) names go first, among
    them ones archived after the start. A wanted() that fails leaves the order as it was.

    What was measured before the start is known from `rows` (the recordings without features then), so a wanted
    list of thousands costs no database reads; only a track archived since the start is looked up, and one not
    archived yet (a track just played) is looked up again at the next refresh."""
    by_id = {r[0]: r for r in rows}
    looked_up = {r[0] for r in con.execute('select videoId from drive_audio')}
    queued, pending = set(), []
    rest = iter(rows)
    asked = None
    while True:
        if wanted and (asked is None or time.monotonic() - asked >= refresh_s):
            asked = time.monotonic()
            try:
                ids = [v for v in dict.fromkeys(wanted(con)) if v and v not in queued]
                new = [v for v in ids if v not in by_id and v not in looked_up][:WANTED_LOOKUPS]
                if new:
                    found = {r[0]: r for r in con.execute(f"""select d.videoId, d.name, d.file_id, d.size,
                        d.sha256, {done or _features_done(complete)} from drive_audio d
                        where d.videoId in (select value from json_each(?))""", (param, json.dumps(new)))}
                    looked_up.update(found)   # archived: measured already, or queued below; never asked again
                    by_id.update((v, r[:5]) for v, r in found.items() if not r[5])
                # wanted() gives its whole list, most needed first, each time: it replaces the one still waiting
                pending = [by_id[v] for v in ids if v in by_id][::-1]
                report['wanted'] = len(pending)
            except Exception as e:
                music.log('audio features: wanted tracks unreadable', type(e).__name__)
        if pending:
            r = pending.pop()
            queued.add(r[0])
            yield r
            continue
        r = next(rest, None)
        while r is not None and r[0] in queued:
            r = next(rest, None)
        if r is None:
            return
        queued.add(r[0])
        yield r


def backfill(limit=None, workers=4, processes=None, require_panns=True, progress=None, wanted=None,
             refresh_s=None, snippets_too=False, snippets_only=False, snippets_path=None):
    """Measure the Drive archive's recordings that have no features yet.

    Downloads run on `workers` threads; decoding and the CLAP input features on `processes` low-priority CPU
    processes (0: one thread in this process, for tests); the models in this process. Every download is a whole
    recording in RAM, so at most workers*2+processes recordings are downloaded or prepared ahead of the models.

    The order is read once at the start, so every `refresh_s` seconds the backfill also asks `wanted(con)` (default
    wanted_now) which tracks the player needs now, such as a track just played or just offered, and measures those
    next: the listener should not wait hours for the track they are hearing (the owner, 2027-01-01, #476).

    snippets_too: each recording downloaded for its features also gets its snippet (#543), from the same bytes, when
    it has none of SNIPPET_RECIPE yet. snippets_only: no models; the recordings without a snippet, a copy in the disk
    cache read instead of Drive, for the ones measured before snippets existed. Snippets go to their own store
    (snippets.py, snippets_path or player_paths.SNIPPETS).
    """
    import drive_audio
    from collections import deque
    from concurrent.futures import BrokenExecutor, ProcessPoolExecutor, ThreadPoolExecutor
    from itertools import islice
    if not lower_priority():
        music.log('audio features: backfill runs at normal priority (psutil missing or refused)')
    if processes is None:
        processes = max(1, min(6, (os.cpu_count() or 2) // 3))
    if not snippets_only and not _load_models(require_panns):
        print('disabled:', _state['disabled'])
        return
    panns = not snippets_only and _models['panns'] is not None
    if snippets_only:
        snippets_too = False   # --snippets-only is the snippets alone; --snippets with it adds nothing
    if snippets_too or snippets_only:
        why = snippets.preflight(ffmpeg_tool.ffmpeg())
        if why:
            music.log('audio features: snippets cannot be cut', why)
            print('snippets cannot be cut:', why, flush=True)
            if snippets_only:
                return
            snippets_too = False   # the features go on without them
    snip_con = snippets.connect(snippets_path) if snippets_too or snippets_only else None
    snip_state = {'on': snippets_too, 'failed_in_a_row': 0}
    con = music.db()
    ensure(con)
    # A row stored without PANNs (--clap-only-ok) is measured again once the PANNs checkpoint is there.
    complete = 'and f.panns_whole is not null' if panns else ''
    done_sql, param = (SNIPPET_DONE, SNIPPET_RECIPE) if snippets_only else (None, RECIPE)
    if snippets_only:
        con.execute('attach database ? as snip', (str(snippets_path or player_paths.SNIPPETS),))
    have = snippets.have(snip_con, SNIPPET_RECIPE) if snippets_too and not snippets_only else set()
    # Tracks the listener played come first (the selection compares the next track with them), then the pool the
    # selection picks from, then the rest of the archive, newest first.
    rows = con.execute(_order_sql(con, complete, done_sql), (param,)).fetchall()
    if limit:
        rows = rows[:limit]
    started, done, failed, skipped, in_a_row = time.time(), 0, 0, 0, 0
    report = dict(total=len(rows), done=0, failed=0, skipped=0, panns=panns, processes=processes, workers=workers,
                  started=started, snippets=0)
    if processes:
        # One math thread per CPU process: several processes each starting a thread per core ran 8x slower on the
        # PC. The children read these when they import numpy, so they are set before the pool starts them.
        for name in ('OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
            os.environ[name] = '1'
        if snippets_only:
            prep = ProcessPoolExecutor(processes, initializer=lower_priority)
            run = lambda vid, data: prep.submit(_snip_one, data)
        else:
            prep = ProcessPoolExecutor(processes, initializer=_prep_init)
            run = lambda vid, data: prep.submit(_prep_one, data, panns, snip_state['on'] and vid not in have)
    else:
        prep = ThreadPoolExecutor(1)
        if snippets_only:
            run = lambda vid, data: prep.submit(lambda: (None, _snippet_or_none(data)))
        else:
            run = lambda vid, data: prep.submit(_prep_here, data, panns, snip_state['on'] and vid not in have)

    def read(r):
        """The recording's bytes: for snippets alone, the disk cache's copy when it has one (checked), else Drive."""
        if snippets_only:
            data = _cached_copy(drive_audio, r)
            if data is not None:
                return data
        return drive_audio.remote_bytes(r[1], r[2], r[3], r[4])

    def fetch(r):  # a download thread: read the recording, then hand it to the CPU processes
        try:
            return r[0], run(r[0], read(r))
        except Exception as e:  # the read failed, or the CPU processes are gone (counted in the loop below)
            return r[0], e

    wanted = wanted_now if wanted is None else wanted
    refresh_s = WANTED_REFRESH_S if refresh_s is None else refresh_s
    todo = _ordered(con, rows, wanted, refresh_s, complete, report, done_sql, param)
    downloads = ThreadPoolExecutor(workers)
    ahead = deque(downloads.submit(fetch, r) for r in islice(todo, workers * 2 + processes))
    try:
        while ahead:
            vid, prepared = ahead.popleft().result()
            nxt = next(todo, None)
            if nxt is not None:
                ahead.append(downloads.submit(fetch, nxt))
            try:
                if isinstance(prepared, Exception):
                    raise prepared
                prepared, snip = prepared.result()
                if isinstance(snip, dict):   # the snippet failed
                    music.log('audio features: snippet failed', vid, snip['failed'])
                    report['snippets_failed'] = report.get('snippets_failed', 0) + 1
                    if snippets_only:
                        raise RuntimeError(f"snippet failed: {snip['failed']}")   # counted and stopped below
                    snip_state['failed_in_a_row'] += 1
                    if snip_state['failed_in_a_row'] >= FAILED_IN_A_ROW and snip_state['on']:
                        snip_state['on'] = False
                        report['snippets_stopped'] = f"{FAILED_IN_A_ROW} failed in a row, last {snip['failed']}"
                        music.log('audio features: snippets stopped', report['snippets_stopped'])
                        print('snippets stopped:', report['snippets_stopped'], flush=True)
                    snip = None
                elif snip is not None:
                    snip_state['failed_in_a_row'] = 0
                if snip_con is not None and snip is not None:
                    snippets.store(snip_con, vid, SNIPPET_RECIPE, *snip)
                    report['snippets'] += 1
                if snippets_only:
                    if snip is None:   # too short, or ffmpeg could not cut it
                        skipped += 1
                    else:
                        done += 1
                elif prepared is None:  # under a second of audio: nothing to measure
                    skipped += 1
                else:
                    store(con, vid, embed(prepared, BACKFILL_CLAP_BATCH))
                    done += 1
                in_a_row = 0
            except Exception as e:  # one bad recording is skipped; a run of them, or lost CPU processes, stop it
                failed += 1
                in_a_row += 1
                music.log('audio features: backfill failed', vid, type(e).__name__)
                if in_a_row >= FAILED_IN_A_ROW or isinstance(e, BrokenExecutor):
                    report['stopped'] = f'{in_a_row} failed in a row, last {type(e).__name__}'
                    print(f'stopped: {in_a_row} recordings failed in a row ({type(e).__name__})', flush=True)
                    break
            seen = done + failed + skipped
            if seen % 20 == 0 or not ahead:
                rate = (time.time() - started) / max(1, seen)
                report.update(done=done, failed=failed, skipped=skipped, s_per_track=round(rate, 3),
                              updated=time.time(), hours_left=round(rate * (len(rows) - seen) / 3600, 2))
                _write_progress(progress, report)
                if seen % 100 == 0:
                    print(f"{done}/{len(rows)} tracks, {failed} failed, {rate:.2f} s per track, "
                          f"~{report['hours_left']:.1f} h left", flush=True)
    finally:  # stopping early: work that has not started is dropped, not waited for
        for future in ahead:
            future.cancel()
        downloads.shutdown(wait=True, cancel_futures=True)
        prep.shutdown(wait=True, cancel_futures=True)
        con.close()
        if snip_con is not None:
            snip_con.close()
    report.update(done=done, failed=failed, skipped=skipped, finished=time.time())
    _write_progress(progress, report)
    print(f'done: {done} of {len(rows)}, {failed} failed, in {(time.time() - started) / 60:.1f} min', flush=True)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='Measure sound features of the archived Drive recordings.')
    parser.add_argument('command', nargs='?', choices=['backfill'])
    parser.add_argument('limit', nargs='?', type=int)
    parser.add_argument('--workers', type=int, default=4, help='parallel downloads')
    parser.add_argument('--processes', type=int, help='CPU processes for decoding and CLAP inputs')
    parser.add_argument('--clap-only-ok', action='store_true', help='without the PANNs checkpoint, store CLAP alone')
    parser.add_argument('--progress', help='JSON file the backfill keeps its progress in')
    parser.add_argument('--snippets', action='store_true',
                        help='also cut each downloaded recording\'s snippet (its start and signature moments, #543)')
    parser.add_argument('--snippets-only', action='store_true',
                        help='no models: cut the snippets of the recordings that have none (disk cache, else '
                             'Drive); --snippets adds nothing to it')
    args = parser.parse_args(argv)
    if args.command != 'backfill':
        print(__doc__)
        return
    backfill(args.limit, workers=args.workers, processes=args.processes, require_panns=not args.clap_only_ok,
             progress=args.progress, snippets_too=args.snippets, snippets_only=args.snippets_only)


if __name__ == '__main__':
    main()
