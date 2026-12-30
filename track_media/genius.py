# -*- coding: utf-8 -*-
"""Genius notes for a track: the song's short description and the annotations that explain its lines.

Genius's own web API, the one genius.com's pages call, without a token:
  /api/search/song?q=...           -> the hit whose title and primary artist match the track (else no notes)
  /api/songs/<id>?text_format=plain -> description.plain and the song page url
  /api/referents?song_id=<id>&text_format=plain -> fragment + annotations[0].body.plain for each annotated line
The parsing is tolerant: a missing key or an answer of another shape is "not found" or a failed lookup, never an
exception for the caller of track_media.lookup.
"""
import ytm

from . import http, match

API = "https://genius.com/api"
MAX_NOTES = 40
NOTE_CHARS = 1200
ABOUT_CHARS = 2400


def find(artist, title):
    """{"url", "about", "notes": [{"fragment", "text"}]} or None when Genius has no such song. Raises when an answer
    could not be had or read."""
    if not (artist and title):
        return None
    headers = {"User-Agent": ytm.UA, "Accept": "application/json"}
    found = http.get_json(f"{API}/search/song", {"q": f"{artist} {title}", "per_page": 5}, headers)
    if found is None:
        return None
    sections = _get(found, "response", "sections")
    if not isinstance(sections, list):
        raise http.Failed("genius search: unexpected answer")
    hits = (_get(sections[0], "hits") or []) if sections else []
    song = next((h["result"] for h in hits if isinstance(h, dict) and matches(h.get("result"), artist, title)), None)
    if song is None:
        return None
    song_id = song.get("id")
    if not isinstance(song_id, int) or isinstance(song_id, bool):
        raise http.Failed("genius search: no song id")
    detail = _get(http.get_json(f"{API}/songs/{song_id}", {"text_format": "plain"}, headers), "response", "song")
    detail = detail if isinstance(detail, dict) else {}
    about = _get(detail, "description", "plain")
    about = about.strip() if isinstance(about, str) and about.strip() not in ("", "?") else ""
    url = detail.get("url") or song.get("url")
    refs = http.get_json(f"{API}/referents", {"song_id": song_id, "text_format": "plain", "per_page": 50}, headers)
    referents = _get(refs, "response", "referents") if refs is not None else []
    if not isinstance(referents, list):
        raise http.Failed("genius referents: unexpected answer")
    notes = []
    for ref in referents:
        fragment = _get(ref, "fragment")
        annotations = _get(ref, "annotations")
        body = _get(annotations[0], "body", "plain") if isinstance(annotations, list) and annotations else None
        if isinstance(fragment, str) and fragment.strip() and isinstance(body, str) and body.strip():
            notes.append({"fragment": fragment.strip(), "text": cap(body.strip(), NOTE_CHARS)})
            if len(notes) >= MAX_NOTES:
                break
    return {"url": url if isinstance(url, str) and url.startswith("https://genius.com/") else None,
            "about": cap(about, ABOUT_CHARS), "notes": notes}


def matches(result, artist, title):
    """Same song: the normalised titles are equal (a Genius title may add a transliteration in brackets) and the
    primary artist is one of the track's artists."""
    if not isinstance(result, dict):
        return False
    found, want = str(result.get("title") or ""), match.normalise(title)
    bare = found.rsplit("(", 1)[0] if found.rstrip().endswith(")") else found
    if want not in (match.normalise(found), match.normalise(bare)):
        return False
    primary = _get(result, "primary_artist", "name")
    if not isinstance(primary, str) or not match.normalise(primary):
        return False
    return match.any_artist_in(primary, artist) or any(
        match.contains(name, primary) for name in [artist, *match.artist_names(artist)])


def line_index(fragment, lines):
    """Index of the lyric line the fragment starts in, or None: the first line equal to it, else the first that
    contains it, else the longest line that begins it (Genius breaks lines differently; a short "Oh" must not win)."""
    first = next((part for part in str(fragment or "").split("\n") if match.loose(part)), "")
    frag = match.loose(first)
    if not frag:
        return None
    texts = [match.loose(line.get("text")) for line in lines or []]
    for fits in (lambda t: t == frag, lambda t: f" {frag} " in f" {t} "):
        for i, text in enumerate(texts):
            if text and fits(text):
                return i
    starts = [i for i, text in enumerate(texts) if text and frag.startswith(text + " ")]
    return max(starts, key=lambda i: len(texts[i])) if starts else None   # max keeps the first of equals


def cap(text, limit):
    """Text cut at a space before limit characters, with "…"."""
    if len(text) <= limit:
        return text
    cut = text[:limit - 1]
    return (cut.rsplit(" ", 1)[0] if " " in cut else cut).rstrip() + "…"


def _get(value, *keys):
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value
