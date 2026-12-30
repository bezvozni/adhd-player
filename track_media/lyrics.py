# -*- coding: utf-8 -*-
"""A track's lyrics, timed line by line when a source has the times, with word times estimated inside each line.

Best first:
  1. YouTube Music's timed lyrics (the watch playlist names the lyrics page; get_lyrics(..., timestamps=True));
  2. LRCLIB (https://lrclib.net, free, no key): /api/get for the exact track, else /api/search and the hit
     closest in duration (within DURATION_SLACK_S) that has synced lyrics;
  3. plain text, untimed: YouTube Music's, else LRCLIB's plainLyrics.
An instrumental on LRCLIB has no lyrics. Times are seconds from the start of the recording, 2 decimals.
"""
import re

import music

from . import http, match

LRCLIB = "https://lrclib.net/api"
DURATION_SLACK_S = 3
LAST_LINE_S = 5          # the last timed line lasts this long, capped at the track's end
WORD_S_PER_CHAR = 0.38   # words are spread over at most 0.38 s per character + WORD_S_BASE from the line start,
WORD_S_BASE = 0.4        # so a held last note does not slow the words down
LRC_TAG = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")
ONLY_NOTES = re.compile(r"^[\s♪♫♬♩🎵🎶]*$")
NOT_RUSSIAN = set("іїєґўћђјљњџІЇЄҐЎЋЂЈЉЊЏ")
CYRILLIC = re.compile(r"[\u0400-\u04FF]")


def find(song_id, artist, title, duration, watch):
    """The lyrics block of the contract, or None when no source has lyrics. Raises when nothing was found and a
    source could not be asked (the lookup is tried again later), and http.Partial holding the untimed block when
    only plain text was found while a source that may have had the times could not be asked. watch() gives the
    song's watch playlist."""
    failures, plain = [], None
    if song_id:
        try:
            timed, plain = from_youtube(watch())
        except Exception as e:
            failures.append(e)
            timed = None
        if timed:
            return block(timed, duration)
    if artist and title:
        try:
            synced, lrclib_plain, instrumental = from_lrclib(artist, title, duration)
        except Exception as e:
            failures.append(e)
            synced, lrclib_plain, instrumental = None, None, False
        if synced:
            return block(synced, duration)
        if plain is None and not instrumental:
            plain = lrclib_plain
    found = block(plain, duration) if plain else None
    if found and failures:   # show the plain text now, look for the timed lyrics again later
        raise http.Partial(found, failures[0])
    if found:
        return found
    if failures:
        raise http.Failed(f"lyrics: {failures[0]}")
    return None


# ---------------- sources ----------------

def from_youtube(watch):
    """(timed, plain) from YouTube Music: timed = {"source", "credit", "lines": [(text, start, end)]}, plain = the same
    with untimed lines; either may be None."""
    browse_id = (watch or {}).get("lyrics")
    if not browse_id:
        return None, None
    found = music.anon().get_lyrics(browse_id, timestamps=True)
    if not isinstance(found, dict) or not found.get("lyrics"):
        return None, None
    credit = found.get("source") or "YouTube Music"
    text = found["lyrics"]
    if found.get("hasTimestamps") and isinstance(text, list):
        lines = []
        for line in text:
            raw = _field(line, "text")
            start, end = _ms(_field(line, "start_time")), _ms(_field(line, "end_time"))
            if raw is not None and start is not None:
                lines.append((str(raw), start, end))
        if lines:
            return {"source": "YouTube Music", "credit": credit, "lines": lines}, None
        return None, None
    if isinstance(text, str):
        return None, {"source": "YouTube Music", "credit": credit, "lines": [(t, None, None) for t in text.split("\n")]}
    return None, None


def from_lrclib(artist, title, duration):
    """(synced, plain, instrumental) from LRCLIB; synced and plain as in from_youtube, or None."""
    headers = {"User-Agent": http.APP_UA}
    hit = None
    if duration:
        hit = http.get_json(f"{LRCLIB}/get", {"artist_name": artist, "track_name": title,
                                              "duration": round(duration)}, headers)
        hit = hit if isinstance(hit, dict) else None
        if hit and hit.get("instrumental"):
            return None, None, True
    if not (hit and hit.get("syncedLyrics")):
        found = http.get_json(f"{LRCLIB}/search", {"artist_name": artist, "track_name": title}, headers)
        if found is not None and not isinstance(found, list):
            raise http.Failed("LRCLIB search: unexpected answer")
        best = _closest([h for h in found or [] if isinstance(h, dict) and _same_title(h.get("trackName"), title)],
                        duration)
        if best and best.get("syncedLyrics"):
            hit = best
        elif best and not hit:
            if best.get("instrumental"):
                return None, None, True
            hit = best
    if not hit:
        return None, None, False
    synced = parse_lrc(hit.get("syncedLyrics") or "")
    plain = hit.get("plainLyrics")
    return ({"source": "LRCLIB", "credit": "LRCLIB", "lines": synced} if synced else None,
            {"source": "LRCLIB", "credit": "LRCLIB", "lines": [(t, None, None) for t in plain.split("\n")]}
            if isinstance(plain, str) and plain.strip() else None, False)


def _same_title(found, title):
    return match.contains(found, title) or match.contains(title, found)


def _closest(hits, duration):
    """The hit with synced lyrics closest to the duration (within the slack), else the closest one without."""
    def gap(h):
        d = h.get("duration")
        return abs(d - duration) if isinstance(d, (int, float)) and duration else 0.0
    usable = [h for h in hits if not duration or gap(h) <= DURATION_SLACK_S]
    synced = [h for h in usable if h.get("syncedLyrics")]
    pool = synced or [h for h in usable if h.get("plainLyrics") or h.get("instrumental")]
    return min(pool, key=gap) if pool else None


def parse_lrc(text):
    """LRC text -> [(line, start, None)] sorted by time. A line may carry several time tags; an empty line marks a gap."""
    lines = []
    for raw in str(text or "").splitlines():
        tags = LRC_TAG.findall(raw)
        if not tags:
            continue
        words = LRC_TAG.sub("", raw).strip()
        for minutes, seconds in tags:
            lines.append((words, int(minutes) * 60 + float(seconds.replace(":", ".")), None))
    return sorted(lines, key=lambda line: line[1])


# ---------------- the block ----------------

def block(found, duration):
    """The contract's lyrics block from (text, start, end) lines; None when no line has words."""
    timed = found["lines"][0][1] is not None
    lines = timed_lines(found["lines"], duration) if timed else [
        {"text": t.strip(), "start": None, "end": None} for t, _, _ in found["lines"] if not ONLY_NOTES.match(t)]
    if not lines:
        return None
    return {"source": found["source"], "credit": found["credit"], "timed": timed,
            "language": language(line["text"] for line in lines), "words_estimated": True, "lines": lines}


def timed_lines(raw, duration):
    """Each line ends at its own end time when the source gives one, else at the next line's start (an empty or
    ♪-only line only ends the line before it); the last one LAST_LINE_S later, capped at the track's end."""
    lines = []
    for i, (text, start, end) in enumerate(raw):
        if ONLY_NOTES.match(text):
            continue
        if end is None or end <= start:
            nxt = next((s for _, s, _ in raw[i + 1:] if s > start), None)
            end = nxt if nxt is not None else start + LAST_LINE_S
            if nxt is None and duration and start < duration < end:
                end = duration
        text = text.strip()
        lines.append({"text": text, "start": _s(start), "end": _s(end), "words": words(text, start, end)})
    return lines


def words(text, start, end):
    """Estimated word times: each word's share is proportional to its letters + 1, spread over at most
    WORD_S_PER_CHAR × characters + WORD_S_BASE seconds from the line start."""
    parts = text.split()
    if not parts:
        return []
    weights = [sum(ch.isalpha() for ch in w) + 1 for w in parts]
    span = min(end - start, WORD_S_PER_CHAR * len(text) + WORD_S_BASE)
    total, done, out = sum(weights), 0, []
    for word, weight in zip(parts, weights):
        w_start = start + span * done / total
        done += weight
        out.append({"text": word, "start": _s(w_start), "end": _s(start + span * done / total)})
    return out


def language(texts):
    """"ru" when most letters are Cyrillic and none is a letter that Russian lacks (Ukrainian, Belarusian, Serbian...),
    else "other"."""
    letters = cyrillic = 0
    for text in texts:
        for ch in text:
            if ch in NOT_RUSSIAN:
                return "other"
            if ch.isalpha():
                letters += 1
                cyrillic += bool(CYRILLIC.match(ch))
    return "ru" if letters and cyrillic * 2 > letters else "other"


def _s(seconds):
    return round(float(seconds), 2)


def _field(line, name):
    return line.get(name) if isinstance(line, dict) else getattr(line, name, None)


def _ms(value):
    return value / 1000 if isinstance(value, (int, float)) and not isinstance(value, bool) else None
