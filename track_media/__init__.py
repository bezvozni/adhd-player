# -*- coding: utf-8 -*-
"""What the player's track block shows about the current track: its music video, a live performance, the lyrics
(timed line by line, word times estimated) with a Russian translation, and Genius notes on the lines.

  lookup(v, artist, title, duration) -> the answer of GET /api/track-media, at once from the cache

What is missing is looked up on ONE background thread, a track at a time, most recent request first, in the order
lyrics, clip, live, genius, translation; each part is saved as soon as it is done, so the page sees progress on its
next poll. The finders live in lyrics.py (YouTube Music, LRCLIB), videos.py (YouTube Music search), genius.py
(genius.com) and translate.py (Google Translate's keyless endpoint); http.py is their one HTTP helper.

Cache: one JSON file per track in cache/track-media/ (sha1 of v), at most MAX_FILES files. A part found is kept
FOUND_S, "not found" MISSING_S; a failed lookup answers null and is tried again after RETRY_S.
"""
import copy
import hashlib
import json
import os
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path

import music
import ytsearch

from . import genius, lyrics, translate, videos

PARTS = ("lyrics", "clip", "live", "genius", "translation")
FOUND_S = 30 * 86400
MISSING_S = 3 * 86400
RETRY_S = 30 * 60
MAX_FILES = 600
MAX_QUEUE = 50
YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")
BACKGROUND = True   # False: nothing starts a thread; run_queued() does the work (tests)

_queue = OrderedDict()   # v -> (artist, title, duration), most recent request first
_running = set()
_cond = threading.Condition()
_thread = [None]


# ---------------- the answer ----------------

def lookup(v, artist="", title="", duration=None):
    """The contract's answer for this track from the cache; what is missing or due is queued for the background."""
    answer, due = plan(v, read(v), time.time())
    if due:
        schedule(v, artist or "", title or "", duration)
    return answer


def plan(v, entry, now):
    """(answer, whether anything needs a lookup) for a cache entry."""
    parts = entry.get("parts") or {}
    answer, due = {"v": v, "pending": []}, False
    for part in PARTS[:4]:
        value, needed, pending = status(parts.get(part), now)
        answer[part] = value
        due = due or needed
        if pending:
            answer["pending"].append(part)
    # The translation covers the lyrics and the notes shown now; it waits while either is still being looked up.
    texts = translate.texts_of(answer["lyrics"], answer["genius"])
    record = parts.get("translation") or {}
    if record.get("of") == fingerprint(texts):
        value, needed, _ = status(record, now)
    else:
        value, needed = None, any(texts)
    due = due or needed
    if {"lyrics", "genius"} & set(answer["pending"]) or (needed and value is None):
        answer["pending"].append("translation")
    answer["lyrics"], answer["genius"] = merged(answer["lyrics"], answer["genius"], value or {})
    return answer, due


def status(record, now):
    """(value to show, needs a lookup, pending) of one cached part."""
    record = record or {}
    value = record.get("value")
    if record.get("failed_at") and now - record["failed_at"] < RETRY_S:
        return value, False, False
    found_at = record.get("found_at")
    if found_at is not None and now - found_at < (FOUND_S if value is not None else MISSING_S):
        return value, False, False
    return value, True, value is None


def merged(found_lyrics, found_genius, ru):
    """Copies of the lyrics and Genius blocks with the Russian added and each note's lyric line."""
    lyr = copy.deepcopy(found_lyrics)
    if lyr and len(ru.get("lines") or []) == len(lyr["lines"]):
        for line, text in zip(lyr["lines"], ru["lines"]):
            if text:
                line["ru"] = text
    gen = copy.deepcopy(found_genius)
    if gen:
        ru_notes = ru.get("notes") or []
        notes = []
        for n, note in enumerate(gen.get("notes") or []):
            out = {"fragment": note["fragment"], "line": genius.line_index(note["fragment"], lyr["lines"] if lyr else []),
                   "text": note["text"]}
            if n < len(ru_notes) and ru_notes[n]:
                out["ru"] = ru_notes[n]
            notes.append(out)
        gen["notes"] = notes
        if ru.get("about"):
            gen["about_ru"] = ru["about"]
    return lyr, gen


def fingerprint(texts):
    return hashlib.sha1(json.dumps(texts, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


# ---------------- the cache ----------------

def cache_dir():
    return Path(music.HERE) / "cache" / "track-media"


def cache_path(v):
    return cache_dir() / (hashlib.sha1(v.encode("utf-8")).hexdigest()[:20] + ".json")


def read(v):
    try:
        entry = json.loads(cache_path(v).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return entry if isinstance(entry, dict) and entry.get("v") == v else {}


def write(entry):
    """Save atomically; a new file beyond MAX_FILES drops the oldest ones."""
    path = cache_path(entry["v"])
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    if new:
        prune(keep=path)


def prune(keep=None):
    files = []
    for path in cache_dir().glob("*.json"):
        try:
            files.append((path.stat().st_mtime, path))
        except OSError:
            pass
    files.sort(key=lambda item: item[0])
    extra = len(files) - MAX_FILES
    for _, path in files:
        if extra <= 0:
            break
        if path == keep:
            continue
        try:
            path.unlink()
            extra -= 1
        except OSError:
            pass


# ---------------- the background thread ----------------

def schedule(v, artist, title, duration):
    """Queue the track at the front (once); the oldest requests beyond MAX_QUEUE are dropped."""
    with _cond:
        if v in _running:
            return
        _queue[v] = (artist, title, duration)
        _queue.move_to_end(v, last=False)
        while len(_queue) > MAX_QUEUE:
            _queue.popitem(last=True)
        if BACKGROUND and not (_thread[0] and _thread[0].is_alive()):
            _thread[0] = threading.Thread(target=_loop, daemon=True, name="track-media")
            _thread[0].start()
        _cond.notify()


def run_queued():
    """Do all queued work now, in the calling thread (tests, with BACKGROUND off)."""
    while (item := _take()) is not None:
        _run(*item)


def _take():
    with _cond:
        if not _queue:
            return None
        v, request = _queue.popitem(last=False)
        _running.add(v)
        return v, request


def _loop():
    while True:
        with _cond:
            while not _queue and BACKGROUND:
                _cond.wait()
            if not BACKGROUND:   # switched off (tests): the thread ends
                return
            item = _take()
        _run(*item)


def _run(v, request):
    try:
        work(v, *request)
    except Exception as e:   # one bad track must not stop the thread
        music.log(f"track media: {v} stopped: {type(e).__name__} {str(e)[:160]}")
    finally:
        with _cond:
            _running.discard(v)


class Track:
    """One track's lookup: the YouTube Music song id and its watch playlist, each asked at most once."""

    def __init__(self, v, artist, title, duration):
        self.v, self.artist, self.title, self.duration = v, artist, title, duration
        self._song = self._watch = None

    def song_id(self):
        """The YouTube Music id: v itself when it is one, else the song found for "artist — title". Raises when the
        search could not be done."""
        if self._song is None:
            try:
                if YOUTUBE_ID.fullmatch(self.v):
                    self._song = (self.v, None)
                elif self.artist and self.title:
                    hit = ytsearch.resolve(self.artist, self.title) or {}
                    vid = hit.get("videoId") if isinstance(hit, dict) else None
                    self._song = (vid if YOUTUBE_ID.fullmatch(vid or "") else None, None)
                else:
                    self._song = (None, None)
            except Exception as e:
                self._song = (None, e)
        if self._song[1] is not None:
            raise self._song[1]
        return self._song[0]

    def watch(self):
        if self._watch is None:
            try:
                song_id = self.song_id()
                self._watch = (music.anon().get_watch_playlist(videoId=song_id, limit=1) or {} if song_id else {}, None)
            except Exception as e:
                self._watch = ({}, e)
        if self._watch[1] is not None:
            raise self._watch[1]
        return self._watch[0]


def _find(part, track, parts):
    try:
        song_id = track.song_id()
        song_error = None
    except Exception as e:
        song_id, song_error = None, e
    if part == "lyrics":
        found = lyrics.find(song_id, track.artist, track.title, track.duration, track.watch)
    elif part == "clip":
        found = videos.clip(song_id, track.artist, track.title, track.watch)
    elif part == "live":
        clip = (parts.get("clip") or {}).get("value") or {}
        found = videos.live(song_id, track.artist, track.title, track.duration, {track.v, clip.get("id")})
    else:
        found = genius.find(track.artist, track.title)
    if found is None and song_error is not None and part in ("lyrics", "clip"):
        raise song_error   # the song itself could not be found now: try again later, not "no lyrics"
    return found


def work(v, artist, title, duration):
    """Look up what this track is missing, saving each part as soon as it is done."""
    entry = read(v) or {"v": v}
    entry.update(v=v, artist=artist, title=title, duration=duration)
    parts = entry.setdefault("parts", {})
    track = Track(v, artist, title, duration)
    for part in PARTS[:4]:
        if not status(parts.get(part), time.time())[1]:
            continue
        try:
            parts[part] = {"value": _find(part, track, parts), "found_at": time.time()}
        except Exception as e:
            parts[part] = dict(parts.get(part) or {}, failed_at=time.time())
            music.log(f"track media: {part} for {v} failed: {type(e).__name__} {str(e)[:160]}")
        write(entry)
    texts = translate.texts_of(parts.get("lyrics", {}).get("value"), parts.get("genius", {}).get("value"))
    if not any(texts):
        return
    key = fingerprint(texts)
    record = parts.get("translation") or {}
    if record.get("of") == key and not status(record, time.time())[1]:
        return
    try:
        parts["translation"] = {"value": translate.for_track(*texts), "found_at": time.time(), "of": key}
    except Exception as e:
        parts["translation"] = dict(record if record.get("of") == key else {}, failed_at=time.time(), of=key)
        music.log(f"track media: translation for {v} failed: {type(e).__name__} {str(e)[:160]}")
    write(entry)
