# -*- coding: utf-8 -*-
"""Volume likes in the music database, and the old volume routes' work when no volume owner runs.

Every raise the listener makes while a track plays is stored in `volume_changes` with the second within the track and
the queue occurrence, so strong moments can be found later (2026-12-08). Since #285 the worker's volume owner
(volume/owner.py) makes these likes itself, from the flow's own decisions: `record_like` writes them with their source
(a tap of the key or the hand on the Windows volume) and their size in dB. An older page still sends its own likes
(`record_volume_change`, source 'page'), and while no owner runs the old routes read and set Windows here as before
(`current`, `wait_volume_change`, `set_volume`).
"""
import math
import time

import desktop
import music

VIDEO_MAX = 200


def number(value, cast=float):
    """`value` as a number, or None for missing, boolean or non-numeric values."""
    try:
        return None if value is None or isinstance(value, bool) else cast(value)
    except (TypeError, ValueError):
        return None


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def volume_table(con):
    """volume_changes, with the second within the track (pos_s), the queue occurrence, and since #285 who made the
    raise (source: hand, key or page) and its size: net_db, and windows_db, gain_db and heard_db right after it."""
    con.execute("create table if not exists volume_changes(videoId text, at text, level int, delta int, direction text)")
    cols = {r[1] for r in con.execute("pragma table_info(volume_changes)")}
    for c, kind in (("pos_s", "real"), ("queue_id", "integer"), ("source", "text"), ("net_db", "real"),
                    ("windows_db", "real"), ("gain_db", "real"), ("heard_db", "real")):
        if c not in cols:
            con.execute(f"alter table volume_changes add column {c} {kind}")


def _insert(row):
    con = music.db()
    try:
        with music._lock:
            volume_table(con)
            con.execute("insert into volume_changes(videoId,at,level,delta,direction,pos_s,queue_id,source,net_db,"
                        "windows_db,gain_db,heard_db) values(?,datetime('now'),?,NULL,?,?,?,?,?,?,?,?)",
                        (row["videoId"], row["level"], row["direction"], row["pos"], row["queue_id"], row["source"],
                         row["net_db"], row["windows_db"], row["gain_db"], row["heard_db"]))
            con.commit()
    finally:
        con.close()


def _db(value):
    return round(float(value), 3) if _finite(value) else None


def _pos(value):
    value = number(value)
    return round(value, 3) if value is not None and math.isfinite(value) and value >= 0 else None


def record_like(row):
    """One like the volume owner made (volume/owner.py, on its recorder thread): {videoId, level (Windows percent or
    None), direction, pos, queue_id, source ('hand' or 'key'), net_db, windows_db, gain_db, heard_db}. delta stays
    NULL: the size is in the dB columns."""
    level = number(row.get("level"), float)
    _insert({"videoId": str(row.get("videoId") or "")[:VIDEO_MAX],
             "level": round(level) if level is not None and math.isfinite(level) else None,
             "direction": row.get("direction") if row.get("direction") in ("up", "down") else None,
             "pos": _pos(row.get("pos")), "queue_id": number(row.get("queue_id"), int),
             "source": str(row.get("source") or "")[:20] or None,
             "net_db": _db(row.get("net_db")), "windows_db": _db(row.get("windows_db")),
             "gain_db": _db(row.get("gain_db")), "heard_db": _db(row.get("heard_db"))})


def record_volume_change(videoId, level, direction=None, pos=None, queue_id=None, source="page"):
    """A like an older page sends (POST /api/volume-event, or a `level` set through POST /api/volume), with the
    second within the track and the queue occurrence. delta is NULL: the difference to the row before meant nothing
    (a tap may not move Windows, and rows of other tracks lie between)."""
    try:
        level = int(level)
    except (TypeError, ValueError):
        return
    _insert({"videoId": str(videoId or "")[:VIDEO_MAX], "level": level,
             "direction": direction if direction in ("up", "down") else None, "pos": _pos(pos),
             "queue_id": number(queue_id, int), "source": source, "net_db": None, "windows_db": None,
             "gain_db": None, "heard_db": None})


# ---- the old routes' bodies (server.py), checked before anything is set or recorded ----

def _number_field(body, key):
    value = body.get(key)
    if value is None:
        return None
    if not _finite(value):
        raise ValueError(f"{key} must be a finite number")
    return float(value)


def parse_set(body):
    """POST /api/volume: {"db": f}, {"level": f, "videoId": str, "silent": bool} or {} (only read). A bool, a string
    or a number that is not finite in db or level raises ValueError (the route answers 400)."""
    if not isinstance(body, dict):
        raise ValueError("body must be a JSON object")
    db = _number_field(body, "db")
    level = _number_field(body, "level")
    if db is not None:
        return {"db": db}
    if level is not None:
        video = body.get("videoId")
        return {"level": level, "videoId": video if isinstance(video, str) else "", "silent": bool(body.get("silent"))}
    return {}


def parse_event(body):
    """POST /api/volume-event from an older page: {videoId, level, direction, pos, queue_id}, or None when level is
    null (an older page sends that before its first read). Wrong types raise ValueError (the route answers 400)."""
    if not isinstance(body, dict):
        raise ValueError("body must be a JSON object")
    level = _number_field(body, "level")
    pos = _number_field(body, "pos")
    queue_id = body.get("queue_id")
    if not (queue_id is None or _finite(queue_id) or isinstance(queue_id, str)):
        raise ValueError("queue_id must be a number, a string or null")
    for key in ("videoId", "direction"):
        if body.get(key) is not None and not isinstance(body.get(key), str):
            raise ValueError(f"{key} must be a string")
    if level is None:
        return None
    return {"videoId": body.get("videoId") or "", "level": level, "direction": body.get("direction"), "pos": pos,
            "queue_id": queue_id}


# ---- the old routes while no volume owner runs (tests, or an owner that failed to start) ----

def current():
    """{"volume": 0..100 or None, "db": decibels or None}, read on the calling thread (no owner runs)."""
    return {"volume": desktop.system_volume(), "db": desktop.system_volume_db()}


def wait_volume_change(seen, timeout=10.0, every=0.25):
    """The Windows volume once it differs from `seen` dB (or after `timeout` s): {"volume", "db"}. Only while no
    owner runs; the owner answers /api/volume-wait from its own state.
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
    """POST /api/volume while no owner runs: set the volume by `db` or by `level` (0..100); a `level` set for a
    playing track is recorded unless `silent`. Returns the volume after the change."""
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
