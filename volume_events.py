# -*- coding: utf-8 -*-
"""Windows volume for the page: wait for a change, and record each raise as an engagement cue.

The page mirrors the real Windows volume (it holds `/api/volume-wait` open), and every raise by hand or by the volume
key is stored in `volume_changes` with the second within the track and the queue occurrence, so strong moments can
be found later (2026-12-08). The volume flow itself lives in player.html (dev/volume-flow.md).
"""
import queue
import threading
import time

import desktop
import music

_last_volume = [None]   # the level of the previous recorded change, for its delta
_order = threading.RLock()         # one row at a time takes its delta from _last_volume and joins the queue
_rows = queue.SimpleQueue()        # rows waiting for the writer thread (#91)
_writer = {"thread": None}


def number(value, cast=float):
    """`value` as a number, or None for missing, boolean or non-numeric values."""
    try:
        return None if value is None or isinstance(value, bool) else cast(value)
    except (TypeError, ValueError, OverflowError):   # OverflowError: int() of an infinity the JSON body may carry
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
            queue_volume_change(body["videoId"], level)
    else:
        level = desktop.system_volume()
    return {"volume": level, "db": desktop.system_volume_db()}


def volume_row(videoId, level, direction=None, pos=None, queue_id=None):
    """The volume_changes row for one change, or None for a level that is not a number 0..100 (stored as a whole
    percent). Its delta is
    taken from the previous row in the order the changes arrived, so two at once cannot both get no delta (#91). The
    previous level moves on when the row is taken, not when it is stored: a delta is the change the listener made,
    whether or not the row before it could be written."""
    level = number(level, int)
    if level is None or not 0 <= level <= 100:
        return None
    pos = number(pos)
    pos = round(pos, 3) if pos is not None and pos >= 0 else None
    queue_id = number(queue_id, int)
    with _order:
        prev = _last_volume[0]
        _last_volume[0] = level
    delta = None if prev is None else level - prev
    if direction not in ("up", "down"):
        direction = None if delta is None else ("up" if delta > 0 else ("down" if delta < 0 else "same"))
    return (videoId if isinstance(videoId, str) else "", level, delta, direction, pos, queue_id)


def write_volume_rows(rows):
    con = music.db()
    try:
        with music._lock:
            try:
                volume_table(con)
                for row in rows:
                    con.execute("insert into volume_changes(videoId,at,level,delta,direction,pos_s,queue_id) "
                                "values(?,datetime('now'),?,?,?,?,?)", row)
                con.commit()
            except Exception:
                con.rollback()   # none of these rows, so they can be tried again one by one
                raise
    finally:
        try:
            con.close()
        except Exception:   # the rows are committed: a failing close must not have them tried again
            pass


def record_volume_change(videoId, level, direction=None, pos=None, queue_id=None):
    """Persist a volume change while a track is playing (an engagement cue), with the second within the track and the
    queue occurrence, before returning. The volume key raises what the listener hears, so the page says direction="up"
    itself. The worker's routes use queue_volume_change, which does not wait for the database; this one is for callers
    that can wait."""
    row = volume_row(videoId, level, direction, pos, queue_id)
    if row is not None:
        write_volume_rows([row])


def _write_queued(waiting):
    """The writer thread: store the rows of `waiting` (the queue it was started for), all that wait in one go."""
    while True:
        rows = [waiting.get()]
        while True:
            try:
                rows.append(waiting.get_nowait())
            except queue.Empty:
                break
        try:
            write_volume_rows(rows)
            continue
        except Exception:
            pass
        lost, error = 0, None
        for row in rows:   # one row that cannot be stored does not take the others with it
            try:
                write_volume_rows([row])
            except Exception as e:
                lost, error = lost + 1, e
        if lost:
            try:
                music.log(f"volume: {lost} volume change(s) not stored: {error}")
            except Exception:   # the next rows still get their turn
                pass


def queue_volume_change(videoId, level, direction=None, pos=None, queue_id=None):
    """POST /api/volume-event: take the row now and let one writer thread store it. The page gets its answer at once,
    however long the database or music._lock is busy: each held answer kept one of the browser's six connections to
    the worker, and the next track's audio could not be requested (#91)."""
    with _order:   # the delta and the place in the queue are taken together, so the rows are stored in that order
        row = volume_row(videoId, level, direction, pos, queue_id)
        if row is None:
            return
        _rows.put(row)
        writer = _writer["thread"]
        if writer is None or not writer.is_alive():
            _writer["thread"] = threading.Thread(target=_write_queued, args=(_rows,), name="volume-changes", daemon=True)
            _writer["thread"].start()
