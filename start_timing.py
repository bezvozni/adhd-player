# -*- coding: utf-8 -*-
"""How long the listener heard silence before each track start, and where the time went (issue #287).

The page keeps one record per silence. It opens when the listener leaves a track (or the page opens) and closes when
the next track sounds, or when a pause, another window or closing the page ends it first. The page sends it with
navigator.sendBeacon to POST /api/start-timing, never through its event chain. The worker notes how long its own
/api/next and /api/audio answers take (begin and end below), joins the ones whose time overlaps the silence by the
clock the page and the worker share on this machine, and writes one line to the worker log:

  player: start silence_ms=... cause=... ended=... (the tokens of LINE, in that order, '-' for an empty value)

dev/SPEC.md 2.1 says how to read the line and grep for it. The line carries ids and numbers only, never a title or an
artist, because worker log lines get quoted in issues. Nothing here opens the database or takes music._lock.
"""
import collections
import math
import re
import threading
import time

CAUSES = ("first", "end", "early", "alt_x", "unplayable", "undo", "resume", "swap", "retry")
ENDINGS = ("playing", "paused", "yielded", "closed")
PENDING = ("event", "next")
LIMIT = 1e8   # milliseconds (27 hours): a page number above it, or below 0, is not a measurement
SLACK = 0.2   # seconds: a request that reached the worker this close to the silence still belongs to it
SAFE = re.compile(r"[^A-Za-z0-9:._-]+")   # whatever else is in an id or a failure code becomes '_'

# The page's numbers, in milliseconds or counts.
NUMBERS = ("silence_ms", "named_ms", "worker_ms", "event_ms", "next_ms", "next_calls", "load_ms", "audio_ms",
           "primed_ms", "tries", "empty", "failed", "skips", "page_ms")
# The tokens of the line, in their fixed order.
LINE = ("silence_ms", "cause", "ended", "named_ms", "worker_ms", "event_ms", "next_ms", "next_calls", "pending",
        "srv_next_ms", "srv_next_calls", "srv_next_open", "load_ms", "audio_ms", "preloaded", "ready", "primed_ms",
        "storage", "seek", "served", "arrived_ms", "tries", "empty", "failed", "fail", "skips", "page_ms", "late_ms",
        "up_s", "v")

# A track that had sounded and then stopped to wait for its audio (issue #371): the page sends one record per stall
# with kind 'stall'. ended: 'playing' (it played on) or 'left' (a skip, a pause or its end came first).
STALL_ENDINGS = ("playing", "left")
STALL_LINE = ("stall_ms", "ended", "at_ms", "after_ms", "held", "up_s", "v")
# How the page's window drew a change of track (issue #569): one record per change, with kind 'frames', over the 2 s
# after the new track came on show (span_ms: how long it watched, shorter when the next change came first; cause
# restore: a skip taken back). frames: frames drawn; late: those more than 25 ms after the one before; worst_ms:
# the longest gap; first_ms: to the first frame after the change; press_ms: from the skip key's press to that frame;
# busy_ms, script_ms, layout_ms: main-thread time in Long Animation Frames (frames over 50 ms), in scripts of 5 ms or
# more, and in rendering (rAF callbacks, style, layout and paint), inside the watch ('-' where the browser has none);
# animations the compositor runs alone (the page flip, the queue's slide) can drop frames these cannot see; top: the longest script (its function and file); size: the window in CSS pixels; dpr: pixel density x
# 100; shown: whether the window was visible.
FRAMES_CAUSES = ("skip", "end", "first", "restore", "other")
FRAMES_LINE = ("cause", "span_ms", "frames", "late", "worst_ms", "first_ms", "press_ms", "busy_ms", "script_ms",
               "layout_ms", "top", "long", "loads", "size", "dpr", "shown", "up_s", "v")
SIZE = re.compile(r"\d{1,5}x\d{1,5}")
# #587: the change's long frames, <offset>+<ms>r<rendering ms>s<scripts>b<blocking ms>, and what it loaded, f (a frame)
# or i (a picture) <offset>[+<ms> to its load's end, when that came inside the watch], each a comma-separated list;
# "none" when the page looked and found nothing.
LONG_FRAMES = re.compile(r"-?\d{1,6}\+\d{1,6}r-?\d{1,6}s\d{1,4}b\d{1,6}(,-?\d{1,6}\+\d{1,6}r-?\d{1,6}s\d{1,4}b\d{1,6}){0,3}")
LOADS = re.compile(r"[fi]-?\d{1,6}(\+\d{1,6})?(,[fi]-?\d{1,6}(\+\d{1,6})?){0,7}")


def _listed(value, pattern):
    if value == "":
        return "none"
    return value if isinstance(value, str) and pattern.fullmatch(value) else None

# A video of the track card (issue #497): the page sends one record per /video frame it made, when the video is first
# shown or when the frame goes before that. screen: which video; ended: 'shown', 'left' (the track, the screen or the
# block's version went first), 'failed' (YouTube said it cannot play) or 'poor' (found too poor for a screen while this
# frame lived); frame: 1 for the screen's first frame, more for one made again after the screen lost its place; at_s:
# where in the song this screen was built; made_ms: from then to the frame; ready_ms, playing_ms: from the frame to
# YouTube's player being ready and the video playing; end_ms: from the frame to its end (shown, or gone); lines: the
# stream's quality then. The times count a hidden window or a paused song too: the video waits then.
VIDEO_SCREENS = ("clip", "live")
VIDEO_ENDINGS = ("shown", "left", "failed", "poor")
VIDEO_LINE = ("screen", "ended", "frame", "at_s", "made_ms", "ready_ms", "playing_ms", "end_ms", "lines", "up_s", "v")

# A skip key command the page got (issue #445): one record per `altx`, with kind 'key'. did: what the page did with it,
# 'skip', 'restore' (a second tap under 200 ms after the first, by the press times), 'later' (kept while a skip still
# waits for its next track to sound; it skips that track once it sounds, with a 'skip' line of its own, #479),
# 'paused' (ignored: the emergency pause) or 'empty' (ignored: no track). 'waiting' (ignored while a skip waited) comes
# only from a page before #479. 'twin' (ignored: the exe's key window had already handed the page this press, #540):
# its to_worker_ms is how long the worker kept a press the page no longer waited for.
# The held skip key (#544) leaves lines with cmd 'skimstart' and 'skimstop': 'skim' (the window shows: it skims, each
# step a skip with no line of its own), 'pause' (the window hidden or the music paused: it paused or resumed), 'stop'
# (every skimstop but a twin), 'empty' or 'twin'; a hold already over when its start came leaves 'skip'.
# #575: altx comes as the key goes down, and cmd 'altxundo' when right Ctrl turned out to be part of a shortcut: 'undo'
# (the press's skip taken back, or the undo came before its altx), 'empty' (too late, or no press time); an altx whose
# undo came first leaves 'undone'.
# via: how the page got it, 'window' (the exe's key window, no worker) or 'worker' (the long poll); press_ms: from the
# key press to the page (at, page), whichever way it came.
KEY_DID = ("skip", "restore", "later", "waiting", "paused", "empty", "twin", "skim", "pause", "stop", "undo", "undone")
KEY_VIA = ("window", "worker")
KEY_LINE = ("cmd", "did", "via", "press_ms", "to_worker_ms", "to_page_ms", "gap_ms", "up_s", "v")

_notes = collections.deque(maxlen=128)   # the worker's latest /api/next and /api/audio answers
_notes_lock = threading.Lock()           # guards the deque only; never music._lock


def begin(kind, video_id="", source=""):
    """A request of `kind` ('next' or 'audio') reached the worker; end() marks when its answer was ready."""
    note = {"kind": kind, "v": str(video_id or ""), "started": time.time(), "ms": None, "source": source}
    with _notes_lock:
        _notes.append(note)
    return note


def end(note, source=None):
    """The answer is ready (for audio: the bytes, before they are sent). `source` says where the bytes came from."""
    note["ms"] = (time.time() - note["started"]) * 1000
    if source is not None:
        note["source"] = source


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return int(round(value)) if 0 <= value <= LIMIT else None


def _signed(value):
    """A difference that may be below 0, such as a press that reached the page before an earlier one (#445)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return int(round(value)) if -LIMIT <= value <= LIMIT else None


def _choice(value, allowed):
    return value if isinstance(value, str) and value in allowed else None


def _flag(value):
    return ("true" if value else "false") if isinstance(value, bool) else None


def _token(value, size):
    return (SAFE.sub("_", value)[:size] or None) if isinstance(value, str) else None


def _ready(value):
    """HTMLMediaElement.readyState: 0 (nothing) to 4 (enough to play through)."""
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 4 else None


def _joined(kind, began, ended, now, video_id=None):
    """(note, ms of it inside [began, ended]) for each noted request of `kind` whose time overlaps the silence,
    oldest first. A request that began before the leave and was answered inside the silence counts too."""
    with _notes_lock:
        notes = list(_notes)
    found = []
    for note in notes:
        if note["kind"] != kind or (video_id is not None and _token(note["v"], 40) != video_id):
            continue
        stop = now if note["ms"] is None else note["started"] + note["ms"] / 1000
        if note["started"] > ended + SLACK or stop < began - SLACK:
            continue
        found.append((note, max(0.0, min(stop, ended) - max(note["started"], began)) * 1000))
    return found


def record(body, now=None, up_s=None):
    """The worker log line for one start record from the page, or None when the body is not such a record.
    `now` is when the record arrived (time.time()); `up_s` is how long the worker has run."""
    if not isinstance(body, dict):
        return None
    values = {key: _number(body.get(key)) for key in NUMBERS}
    silence = values["silence_ms"]
    if silence is None:
        return None
    now = time.time() if now is None else now
    left_at = body.get("left_at")
    # The page's Date.now() at the leave. The arrival time would be wrong when the beacon itself waited in the
    # browser's connection queue, which is one of the delays this record is there to show.
    known = (not isinstance(left_at, bool) and isinstance(left_at, (int, float)) and math.isfinite(left_at)
             and now - 2 * 86400 <= left_at / 1000 <= now + 60)
    began = left_at / 1000 if known else now - silence / 1000
    heard = began + silence / 1000   # the first sound, or the pause or close that ended the silence
    named = values["named_ms"]
    # The worker's /api/next answers count while the page still waited for a track to be named, as the page's next_ms.
    nexts = _joined("next", began, began + named / 1000 if named is not None else heard, now)
    video_id = _token(body.get("v"), 40)
    preloaded = _flag(body.get("preloaded"))
    audio = _joined("audio", began, heard, now, video_id) if video_id else []
    if audio:
        first = audio[0][0]
        took = first["ms"] if first["ms"] is not None else (now - first["started"]) * 1000
        served = f"{_token(first['source'], 20) or '-'}:{int(took)}" + ("+" if first["ms"] is None else "")
        arrived = int(round((first["started"] - began) * 1000))
    else:
        served = None if video_id is None else "before" if preloaded == "true" else "none"
        arrived = None
    values.update(
        cause=_choice(body.get("cause"), CAUSES), ended=_choice(body.get("ended"), ENDINGS),
        pending=_choice(body.get("pending"), PENDING),
        srv_next_ms=int(max((ms for _, ms in nexts), default=0)), srv_next_calls=len(nexts),
        srv_next_open=sum(1 for note, _ in nexts if note["ms"] is None),
        preloaded=preloaded, ready=_ready(body.get("ready")),
        storage=_token(body.get("storage"), 20), seek=_flag(body.get("seek")),
        served=served, arrived_ms=arrived, fail=_token(body.get("fail"), 30),
        late_ms=max(0, int(round((now - heard) * 1000))) if known else None,
        up_s=int(up_s) if isinstance(up_s, (int, float)) and math.isfinite(up_s) else None, v=video_id)
    return "player: start " + " ".join(f"{key}={'-' if values.get(key) is None else values[key]}" for key in LINE)


def stall(body, up_s=None):
    """The worker log line for one stall of a track that had already sounded (issue #371), or None when the body is
    not a stall record. stall_ms: how long it stood still; at_ms: where in the track; after_ms: how long after its
    first sound; held: whether its whole file was in the page's memory (#346)."""
    if not isinstance(body, dict) or body.get("kind") != "stall":
        return None
    values = {key: _number(body.get(key)) for key in ("stall_ms", "at_ms", "after_ms")}
    if values["stall_ms"] is None:
        return None
    values.update(ended=_choice(body.get("ended"), STALL_ENDINGS), held=_flag(body.get("held")),
                  up_s=int(up_s) if isinstance(up_s, (int, float)) and math.isfinite(up_s) else None,
                  v=_token(body.get("v"), 40))
    return "player: stall " + " ".join(f"{key}={'-' if values.get(key) is None else values[key]}" for key in STALL_LINE)


def frames(body, up_s=None):
    """The worker log line for how the window drew one change of track (issue #569), or None when the body is not a
    frames record."""
    if not isinstance(body, dict) or body.get("kind") != "frames":
        return None
    cause = _choice(body.get("cause"), FRAMES_CAUSES)
    if cause is None:
        return None
    values = {key: _number(body.get(key)) for key in ("span_ms", "frames", "late", "worst_ms", "first_ms", "press_ms",
                                                      "busy_ms", "script_ms", "layout_ms", "dpr")}
    size = body.get("size")
    values.update(cause=cause, top=_token(body.get("top"), 60), long=_listed(body.get("long"), LONG_FRAMES),
                  loads=_listed(body.get("loads"), LOADS),
                  size=size if isinstance(size, str) and SIZE.fullmatch(size) else None, shown=_flag(body.get("shown")),
                  up_s=int(up_s) if isinstance(up_s, (int, float)) and math.isfinite(up_s) else None,
                  v=_token(body.get("v"), 40))
    return "player: frames " + " ".join(f"{key}={'-' if values.get(key) is None else values[key]}" for key in FRAMES_LINE)


def video(body, up_s=None):
    """The worker log line for one video of the track card (issue #497), or None when the body is not a video record."""
    if not isinstance(body, dict) or body.get("kind") != "video":
        return None
    screen, ended = _choice(body.get("screen"), VIDEO_SCREENS), _choice(body.get("ended"), VIDEO_ENDINGS)
    if screen is None or ended is None:
        return None
    values = {key: _number(body.get(key)) for key in ("frame", "at_s", "made_ms", "ready_ms", "playing_ms", "end_ms", "lines")}
    values.update(screen=screen, ended=ended,
                  up_s=int(up_s) if isinstance(up_s, (int, float)) and math.isfinite(up_s) else None,
                  v=_token(body.get("v"), 40))
    return "player: video " + " ".join(f"{key}={'-' if values.get(key) is None else values[key]}" for key in VIDEO_LINE)


def key(body, up_s=None):
    """The worker log line for one skip key command the page got (issue #445), or None when the body is not a key
    record. to_worker_ms: from the key press to the worker (at, got); to_page_ms: from the worker to the page (got,
    page), all in ms since the epoch on the one computer; gap_ms: from the press before, below 0 when this press came
    first and reached the page second. A command from an older
    keys.py has no press time, and its to_worker_ms and gap_ms are '-'."""
    if not isinstance(body, dict) or body.get("kind") != "key":
        return None
    did = _choice(body.get("did"), KEY_DID)
    if did is None:
        return None
    at, got, page = (body.get(name) for name in ("at", "got", "page"))
    stamp = lambda value: not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
    between = lambda a, b: _number(b - a) if stamp(a) and stamp(b) else None
    values = dict(cmd=_token(body.get("cmd"), 20), did=did, via=_choice(body.get("via"), KEY_VIA) or "worker",
                  press_ms=between(at, page), to_worker_ms=between(at, got), to_page_ms=between(got, page),
                  gap_ms=_signed(body.get("gap_ms")),
                  up_s=int(up_s) if isinstance(up_s, (int, float)) and math.isfinite(up_s) else None,
                  v=_token(body.get("v"), 40))
    return "player: key " + " ".join(f"{key}={'-' if values.get(key) is None else values[key]}" for key in KEY_LINE)
