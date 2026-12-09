# -*- coding: utf-8 -*-
"""Windows volume for the page: wait for a change, and record each raise as an engagement cue.

The page mirrors the real Windows volume (it holds `/api/volume-wait` open), and every raise by hand or by the volume
key is stored in `volume_changes` with the second within the track and the queue occurrence, so strong moments can
be found later (2026-12-08). The volume flow itself lives in player.html (dev/volume-flow.md).
"""
import time

import desktop
import music

_last_volume = [None]   # the level of the previous recorded change, for its delta


def number(value, cast=float):
    """`value` as a number, or None for missing, boolean or non-numeric values."""
    try:
        return None if value is None or isinstance(value, bool) else cast(value)
    except (TypeError, ValueError):
        return None


def volume_table(con):
    """volume_changes, with the second within the track (pos_s) and the queue occurrence."""
    con.execute("create table if not exists volume_changes(videoId text, at text, level int, delta int, direction text)")
    cols = {r[1] for r in con.execute("pragma table_info(volume_changes)")}
    for c, kind in (("pos_s", "real"), ("queue_id", "integer")):
        if c not in cols:
            con.execute(f"alter table volume_changes add column {c} {kind}")


def current():
    """{"volume": 0..100 or None, "db": decibels or None}."""
    return {"volume": desktop.system_volume(), "db": desktop.system_volume_db()}


def wait_volume_change(seen, timeout=10.0, every=0.25):
    """The Windows volume once it differs from `seen` dB (or after `timeout` s): {"volume", "db"}.
    Windows' own change event wakes the wait at once; `every` is only the fallback re-read (e.g. after a device switch)."""
    deadline = time.monotonic() + timeout
    db = desktop.system_volume_db()
    while db is not None and seen is not None and abs(db - seen) <= 0.01:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        desktop.wait_volume_event(min(every, left))
        db = desktop.system_volume_db()
    return {"volume": desktop.system_volume(), "db": db}


def set_volume(body):
    """POST /api/volume: set the volume by `db` or by `level` (0..100); a `level` set for a playing track is recorded
    unless `silent`. Returns the volume after the change."""
    if isinstance(body, dict) and isinstance(body.get("db"), (int, float)):
        desktop.set_system_volume_db(body["db"])
        level = desktop.system_volume()
    elif isinstance(body, dict) and "level" in body:
        level = desktop.set_system_volume(body.get("level"))
        if body.get("videoId") and not body.get("silent"):
            record_volume_change(body["videoId"], level)
    else:
        level = desktop.system_volume()
    return {"volume": level, "db": desktop.system_volume_db()}


def record_volume_change(videoId, level, direction=None, pos=None, queue_id=None):
    """Persist a volume change while a track is playing (an engagement cue), with the second within the track and the
    queue occurrence. The volume key raises what the listener hears, so the page says direction="up" itself."""
    try:
        level = int(level)
    except (TypeError, ValueError):
        return
    pos = number(pos)
    pos = round(pos, 3) if pos is not None and pos >= 0 else None
    queue_id = number(queue_id, int)
    prev = _last_volume[0]
    delta = None if prev is None else level - prev
    if direction not in ("up", "down"):
        direction = None if delta is None else ("up" if delta > 0 else ("down" if delta < 0 else "same"))
    con = music.db()
    with music._lock:
        volume_table(con)
        con.execute("insert into volume_changes(videoId,at,level,delta,direction,pos_s,queue_id) "
                    "values(?,datetime('now'),?,?,?,?,?)", (videoId or "", level, delta, direction, pos, queue_id))
        con.commit()
    con.close()
    _last_volume[0] = level
