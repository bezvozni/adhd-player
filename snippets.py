"""A few seconds of every archived recording, on the PC's disk, so that a skip can sound at once (#543).

The owner, 2027-01-01: the listener skims as fast as they like, and no press may wait for the network. Today a track
can be offered only while its whole file is in the disk cache (about 1,250 of 54,700 recordings). Each recording
therefore keeps its moments (moments.find, #542: its start and up to two signature passages), SNIPPET_S each, cut from
the original bytes into one small Opus file, the parts one after another: one request and one blob hold them all.
`parts` says, for each, its kind, where it begins in the recording (at_s) and in the snippet (from_s).

The store is its own SQLite file beside the music database (player_paths.SNIPPETS): about 110 KB a recording, some
6 GB for the archive, which must not weigh on the database every request reads. One writer fills it (the backfill,
audio_features.py); readers open it read-only. This module keeps bytes; it finds nothing (moments does) and fetches
nothing (drive_audio does).
"""
import json
import math
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path

import player_paths

SNIPPET_S = 3.0      # s per part; moments.LENGTH_S
BITRATE = '96k'      # Opus: clean for a few seconds, about 12 KB a second
FADE_S = .02         # each part fades in and out this fast, so a cut never clicks
FORMAT = 'opus-webm-96k:v1'


def cut(data, parts, ffmpeg, duration_s=None):
    """(one Opus/WebM file of the parts one after another, [{kind, at_s, from_s}]); (None, []) without parts.

    parts: [(kind, start_s)] in the order they are to sound. A part that would start within half a second of the end
    is left out; one cut short by the end keeps its real length, and the parts after it move up (from_s)."""
    if duration_s:
        parts = [(k, t) for k, t in parts if 0 <= t < duration_s - .5]
    if not parts:
        return None, []
    chains, labels, placed, at = [], [], [], 0.
    for i, (kind, t) in enumerate(parts):
        length = min(SNIPPET_S, duration_s - t) if duration_s else SNIPPET_S
        # Timestamps from zero first: atrim counts on the stream's clock, moments on the samples.
        chains.append(f'[0:a]asetpts=PTS-STARTPTS,atrim=start={t:.3f}:duration={length:.3f},asetpts=PTS-STARTPTS,'
                      f'aresample=48000,aformat=channel_layouts=stereo,afade=t=in:d={FADE_S},'
                      f'afade=t=out:st={max(0., length - FADE_S):.3f}:d={FADE_S}[p{i}]')
        labels.append(f'[p{i}]')
        placed.append(dict(kind=kind, at_s=round(t, 3), from_s=round(at, 3)))
        at += length
    graph = ';'.join(chains) + f";{''.join(labels)}concat=n={len(parts)}:v=0:a=1[out]"
    # ignore_cleanup_errors: on Windows a virus scanner may still hold the output when the folder goes
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        src, out = Path(folder, 'in'), Path(folder, 'out.webm')
        src.write_bytes(data)   # a file, not a pipe: an .m4a may keep its index at the end, which a pipe cannot reach
        subprocess.run([str(ffmpeg), '-nostdin', '-v', 'error', '-i', str(src), '-vn', '-filter_complex', graph,
                        '-map', '[out]', '-c:a', 'libopus', '-b:a', BITRATE, '-f', 'webm', str(out)],
                       capture_output=True, timeout=120, check=True,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        blob = out.read_bytes()
    return blob, placed


def preflight(ffmpeg):
    """None when this ffmpeg can cut snippets (libopus among them), else why not: a pass over the archive checks this
    once, rather than downloading every recording to fail on each."""
    import io
    import math
    import struct
    import wave
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b''.join(struct.pack('<h', int(8000 * math.sin(i / 8))) for i in range(8000 * 4)))
    try:
        blob, _ = cut(buf.getvalue(), [('head', 0.0)], ffmpeg, 4.0)
        return None if blob else 'no output'
    except Exception as e:   # no ffmpeg, no libopus, a filter this build lacks
        detail = getattr(e, 'stderr', b'') or b''
        return f'{type(e).__name__}: {detail.decode("utf-8", "replace").strip()[:200]}'.strip(': ')


def connect(path=None, readonly=False, timeout=5):
    if readonly:
        return sqlite3.connect(Path(path or player_paths.SNIPPETS).resolve().as_uri() + '?mode=ro', uri=True,
                               timeout=timeout)
    con = sqlite3.connect(path or player_paths.SNIPPETS, timeout=30)
    con.execute('pragma journal_mode=wal')
    ensure(con)
    return con


def ensure(con):
    con.execute("""create table if not exists snippet(
        videoId text primary key, recipe text not null, parts text not null, data blob not null, created real)
        without rowid""")


def recipe(finder_version):
    """What made a snippet: the moments' version and this module's format. A new one of either re-cuts the archive."""
    return f'{finder_version}+{FORMAT}'


def store(con, video_id, made_by, blob, parts):
    con.execute('insert or replace into snippet values(?,?,?,?,?)',
                (video_id, made_by, json.dumps(parts), sqlite3.Binary(blob), time.time()))
    con.commit()


def get(con, video_id, made_by=None):
    """(bytes, parts) of one recording, or None; made_by None takes whatever recipe is stored."""
    sql, args = 'select data, parts from snippet where videoId=?', [video_id]
    if made_by:
        sql, args = sql + ' and recipe=?', args + [made_by]
    row = con.execute(sql, args).fetchone()
    return (bytes(row[0]), json.loads(row[1])) if row else None


def _number(value):
    """A finite number of seconds, or None (no NaN, inf, bool or a number too big for a float)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except (OverflowError, ValueError):
        return None
    return round(value, 2) if math.isfinite(value) else None


def parts(con, video_ids):
    """{videoId: [{kind, at_s, from_s}, ...]} of the recordings that have a snippet, in the file's order: where each
    part begins in the recording (at_s) and in the snippet (from_s), #557. Reads only the parts, never the audio; a
    broken row, or a part without both times, costs only itself."""
    ids = list(dict.fromkeys(video_ids))
    found = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        rows = con.execute(f"select videoId, parts from snippet where videoId in ({','.join('?' * len(chunk))})", chunk)
        for vid, raw in rows:
            try:
                listed = json.loads(raw)
            except (TypeError, ValueError):
                continue
            good = []
            for p in listed if isinstance(listed, list) else []:
                if not isinstance(p, dict):
                    continue
                at, at_file = _number(p.get('at_s')), _number(p.get('from_s'))
                if at is not None and at_file is not None and isinstance(p.get('kind'), str):
                    good.append({'kind': p['kind'][:20], 'at_s': at, 'from_s': at_file})
            if good:
                found[vid] = sorted(good, key=lambda p: p['from_s'])
    return found


def moments(con, video_ids):
    """{videoId: [start of each signature moment, s]} of the recordings that have a snippet, the head left out, in
    order (#556: the skip wind lands on them)."""
    return moments_of(parts(con, video_ids))


def moments_of(found):
    """moments() from parts() already read."""
    out = {}
    for vid, listed in found.items():
        times = sorted(p['at_s'] for p in listed if p['kind'].startswith('moment'))
        if times:
            out[vid] = times
    return out


def have(con, made_by):
    """The recordings that already have a snippet of this recipe."""
    return {r[0] for r in con.execute('select videoId from snippet where recipe=?', (made_by,))}


def count(con):
    return con.execute('select count(*), coalesce(sum(length(data)), 0) from snippet').fetchone()
