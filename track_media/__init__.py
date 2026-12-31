# -*- coding: utf-8 -*-
"""What the player's track block shows about the current track: its music video, a live performance, the lyrics
(timed line by line, word times estimated) with a Russian translation, and Genius notes on the lines.

  lookup(v, artist, title, duration) -> the answer of GET /api/track-media, at once from the cache

What is missing is looked up on ONE background thread, a track at a time, most recent request first, in the order
lyrics, clip, live, genius, translation; each part is saved as soon as it is done, so the page sees progress on its
next poll. The finders live in lyrics.py (YouTube Music, LRCLIB), videos.py (YouTube Music search), genius.py
(genius.com) and translate.py (Google Translate's keyless endpoint); http.py is their one HTTP helper.

Cache: one JSON file per track in cache/track-media/ (sha1 of v), at most MAX_FILES files. A part found is kept
FOUND_S, "not found" MISSING_S; a failed lookup answers null and is tried again after RETRY_S. So is a weaker answer
found while a better source failed (plain lyrics while LRCLIB timed out): it is shown meanwhile. An entry that could
not be saved (a read-only or full disk) is kept in memory, so the page still gets it and it is not looked up again
on every poll.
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

from . import genius, http, lyrics, match, translate, videos

PARTS = ("lyrics", "clip", "live", "genius", "translation")
FOUND_S = 30 * 86400
MISSING_S = 3 * 86400
RETRY_S = 30 * 60
MAX_FILES = 600
MAX_QUEUE = 50
MAX_UNSAVED = 50
REPLACE_TRIES, REPLACE_GAP_S = 5, 0.05   # Windows refuses to replace a file another thread is reading; wait a moment
STALE_TMP_S = 3600
YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")
BACKGROUND = True   # False: nothing starts a thread; run_queued() does the work (tests)

_queue = OrderedDict()   # v -> (artist, title, duration), most recent request first
_unsaved = OrderedDict()   # v -> entry that could not be written, newest last; read() prefers it to the file
_running = set()
_cond = threading.Condition()
_thread = [None]


# ---------------- the answer ----------------

def lookup(v, artist="", title="", duration=None):
    """The contract's answer for this track from the cache; what is missing or due is queued for the background."""
    answer, due = plan(v, known(v, artist, title), time.time())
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
    if record.get("failed_at"):   # the last lookup failed, or kept a fallback while a better source failed
        due = now - record["failed_at"] >= RETRY_S
        return value, due, due and value is None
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
    with _cond:
        unsaved = _unsaved.get(v)
    if unsaved is not None:
        return copy.deepcopy(unsaved)
    try:
        entry = json.loads(cache_path(v).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return entry if isinstance(entry, dict) and entry.get("v") == v else {}


def known(v, artist, title):
    """The cached entry. One looked up without the artist and the title found nothing by name: once they are known, its
    "not found" parts are due again."""
    entry = read(v)
    if artist and title and entry and not (entry.get("artist") and entry.get("title")):
        entry["parts"] = {name: part for name, part in (entry.get("parts") or {}).items() if part.get("value") is not None}
    return entry


def clean(value):
    """The value with half characters (a lone surrogate from a broken emoji) replaced: they cannot be saved or sent."""
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, dict):
        return {key: clean(each) for key, each in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(each) for each in value]
    return value


def save(entry):
    """write() the entry; when it cannot be saved, keep it in memory (read() answers from there) and go on."""
    v = entry["v"]
    try:
        write(entry)
    except (OSError, ValueError) as e:
        with _cond:
            _unsaved[v] = copy.deepcopy(entry)
            _unsaved.move_to_end(v)
            while len(_unsaved) > MAX_UNSAVED:
                _unsaved.popitem(last=False)
        music.log(f"track media: could not save {v}: {type(e).__name__} {str(e)[:160]}")
        return
    with _cond:
        _unsaved.pop(v, None)


def write(entry):
    """Save atomically; a new file beyond MAX_FILES drops the oldest ones. Raises OSError when it could not be saved,
    leaving no tmp file behind."""
    path = cache_path(entry["v"])
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists()
        tmp.write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")
        _replace(tmp, path)
    except (OSError, ValueError):
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    if new:
        prune(keep=path)


def _replace(tmp, path):
    """os.replace, tried again for a moment while the file is open elsewhere (Windows refuses with PermissionError
    while the HTTP handler reads it)."""
    for attempt in range(REPLACE_TRIES):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == REPLACE_TRIES - 1:
                raise
            time.sleep(REPLACE_GAP_S)


def prune(keep=None):
    """Drop the oldest files beyond MAX_FILES, and tmp files left by a writer that stopped halfway."""
    for path in cache_dir().glob("*.tmp"):
        try:
            if time.time() - path.stat().st_mtime > STALE_TMP_S:
                path.unlink()
        except OSError:
            pass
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
        self.unnamed = None   # why name() could not read the names

    def song_id(self):
        """The YouTube Music id: v itself when it is one, else the song found for "artist — title" when it is this
        song (None otherwise). Raises when the search could not be done."""
        if self._song is None:
            try:
                if YOUTUBE_ID.fullmatch(self.v):
                    self._song = (self.v, None)
                elif self.artist and self.title:
                    self._song = (same_song(ytsearch.resolve(self.artist, self.title), self.artist, self.title), None)
                else:
                    self._song = (None, None)
            except Exception as e:
                self._song = (None, e)
        if self._song[1] is not None:
            raise self._song[1]
        return self._song[0]

    def name(self):
        """(artist, title), read from YouTube Music when the request did not say them; "" when unknown."""
        if not (self.artist and self.title):
            try:
                first = self.first()
            except Exception as e:
                first, self.unnamed = {}, e
            self.artist, self.title = self.artist or music.names(first), self.title or first.get("title") or ""
        return self.artist, self.title

    def first(self):
        """The song's own entry in its watch playlist, {} when there is none. Raises when it could not be read."""
        tracks = (self.watch() or {}).get("tracks") or []
        return tracks[0] if tracks and isinstance(tracks[0], dict) else {}

    def artist_ids(self):
        """The YouTube channel ids of the song's artists; empty when unknown."""
        try:
            return {a["id"] for a in self.first().get("artists") or [] if isinstance(a, dict) and a.get("id")}
        except Exception:
            return set()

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


def same_song(hit, artist, title):
    """The id of a song search hit when it names the track's title and one of its artists, else None. resolve()
    falls back to its first hit, which may be another song; its lyrics and video must not be taken for this one."""
    if not isinstance(hit, dict):
        return None
    vid = hit.get("videoId")
    if not (isinstance(vid, str) and YOUTUBE_ID.fullmatch(vid)):
        return None
    if match.contains(hit.get("title"), title) and match.any_artist_in(music.names(hit), artist):
        return vid
    return None


def _find(part, track, parts):
    try:
        song_id = track.song_id()
        song_error = None
    except Exception as e:
        song_id, song_error = None, e
    if part in ("live", "genius") and not (track.artist and track.title) and track.unnamed is not None:
        raise track.unnamed   # these are found by name, and the name could not be read now: not "there is none"
    if part == "lyrics":
        found = lyrics.find(song_id, track.artist, track.title, track.duration, track.watch)
    elif part == "clip":
        found = videos.clip(song_id, track.artist, track.title, track.watch, track.duration,
                            track.artist_ids())
    elif part == "live":
        clip = (parts.get("clip") or {}).get("value") or {}
        found = videos.live(song_id, track.artist, track.title, track.duration, {track.v, clip.get("id")},
                            track.artist_ids())
    else:
        found = genius.find(track.artist, track.title)
    if song_error is not None and part in ("lyrics", "clip"):
        # The song itself could not be found now: nothing found is "try again later", not "no lyrics"; untimed
        # lyrics or a searched video are kept meanwhile, as YouTube Music's own may be better.
        if found is None:
            raise song_error
        if part == "clip" or not found.get("timed"):
            raise http.Partial(found, song_error)
    return found


def work(v, artist, title, duration):
    """Look up what this track is missing, saving each part as soon as it is done."""
    entry = known(v, artist, title) or {"v": v}
    track = Track(v, artist, title, duration)
    if not (artist and title):
        artist, title = track.name()
    entry.update(v=v, artist=artist, title=title, duration=duration)
    parts = entry.setdefault("parts", {})
    for part in PARTS[:4]:
        if not status(parts.get(part), time.time())[1]:
            continue
        try:
            parts[part] = {"value": clean(_find(part, track, parts)), "found_at": time.time()}
        except http.Partial as e:   # shown now, looked up again after RETRY_S
            now = time.time()
            parts[part] = {"value": clean(e.value), "found_at": now, "failed_at": now}
            music.log(f"track media: {part} for {v} kept a fallback: {str(e)[:160]}")
        except Exception as e:
            parts[part] = dict(parts.get(part) or {}, failed_at=time.time())
            music.log(f"track media: {part} for {v} failed: {type(e).__name__} {str(e)[:160]}")
        save(entry)
    texts = translate.texts_of(parts.get("lyrics", {}).get("value"), parts.get("genius", {}).get("value"))
    if not any(texts):
        return
    key = fingerprint(texts)
    record = parts.get("translation") or {}
    if record.get("of") == key and not status(record, time.time())[1]:
        return
    try:
        parts["translation"] = {"value": clean(translate.for_track(*texts)), "found_at": time.time(), "of": key}
    except http.Partial as e:
        now = time.time()
        parts["translation"] = {"value": clean(e.value), "found_at": now, "failed_at": now, "of": key}
    except Exception as e:
        parts["translation"] = dict(record if record.get("of") == key else {}, failed_at=time.time(), of=key)
        music.log(f"track media: translation for {v} failed: {type(e).__name__} {str(e)[:160]}")
    save(entry)
