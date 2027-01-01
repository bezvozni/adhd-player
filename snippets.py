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
    is left out."""
    if duration_s:
        parts = [(k, t) for k, t in parts if 0 <= t < duration_s - .5]
    if not parts:
        return None, []
    chains, labels = [], []
    for i, (_, t) in enumerate(parts):
        chains.append(f'[0:a]atrim=start={t:.3f}:duration={SNIPPET_S},asetpts=PTS-STARTPTS,aresample=48000,'
                      f'aformat=channel_layouts=stereo,afade=t=in:d={FADE_S},'
                      f'afade=t=out:st={SNIPPET_S - FADE_S:.3f}:d={FADE_S}[p{i}]')
        labels.append(f'[p{i}]')
    graph = ';'.join(chains) + f";{''.join(labels)}concat=n={len(parts)}:v=0:a=1[out]"
    with tempfile.TemporaryDirectory() as folder:
        src, out = Path(folder, 'in'), Path(folder, 'out.webm')
        src.write_bytes(data)   # a file, not a pipe: ffmpeg reads each part's start by seeking
        subprocess.run([str(ffmpeg), '-nostdin', '-v', 'error', '-i', str(src), '-vn', '-filter_complex', graph,
                        '-map', '[out]', '-c:a', 'libopus', '-b:a', BITRATE, '-f', 'webm', str(out)],
                       capture_output=True, timeout=120, check=True,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        blob = out.read_bytes()
    # A part shorter than SNIPPET_S (the recording ended) still takes its place; from_s assumes whole parts, so only
    # the last part may be short.
    return blob, [dict(kind=k, at_s=round(t, 3), from_s=round(i * SNIPPET_S, 3)) for i, (k, t) in enumerate(parts)]


def connect(path=None, readonly=False):
    if readonly:
        con = sqlite3.connect(f'file:{Path(path or player_paths.SNIPPETS).as_posix()}?mode=ro', uri=True, timeout=5)
        return con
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


def have(con, made_by):
    """The recordings that already have a snippet of this recipe."""
    return {r[0] for r in con.execute('select videoId from snippet where recipe=?', (made_by,))}


def count(con):
    return con.execute('select count(*), coalesce(sum(length(data)), 0) from snippet').fetchone()
