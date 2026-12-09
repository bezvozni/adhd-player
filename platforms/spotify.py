# -*- coding: utf-8 -*-
"""Spotify facts. Written directly by Spotify:
  * album.release_date (+ precision) — the release this track is on;
  * album.album_type: "compilation" = a re-release of earlier tracks (out);
  * external_ids.isrc — CC-XXX-YY-NNNNN, YY = year the recording got its code; 00..21 = registered before 2022
    (a 2022+ release of an older recording — out by the owner's rule). Other values ("67" on a 2022 single) are junk
    some distributors write, so they are ignored;
  * no vocal field at all (audio-features is closed to new apps since 2024) — vocal comes from words + YouTube.
"""
from . import INSTR, MAX_TRACK_S, MIN_TRACK_S, MIX, VOCAL


def facts(t):
    a = t.get("album") or {}
    arts = ", ".join(x.get("name", "") for x in t.get("artists") or [])
    title = t.get("name") or ""
    years, vocal, hard = [], [], None
    rd = (a.get("release_date") or "")[:4]
    if rd.isdigit():
        years.append((int(rd), 0.9, f"Spotify: release date {a.get('release_date')} ({a.get('album_type')})"))
    isrc = (t.get("external_ids") or {}).get("isrc") or ""
    if len(isrc) == 12 and isrc[5:7].isdigit() and int(isrc[5:7]) <= 21:
        years.append((2000 + int(isrc[5:7]), 0.8, f"Spotify: ISRC {isrc} registered 20{isrc[5:7]}"))
    if a.get("album_type") == "compilation":
        hard = "Spotify: on a compilation (re-release)"
    dur = (t.get("duration_ms") or 0) / 1000
    if dur > MAX_TRACK_S or MIX.search(title):
        hard = hard or f"Spotify: a mix / set, not a track ({round(dur)} s)"
    elif 0 < dur < MIN_TRACK_S:
        hard = hard or f"Spotify: too short ({round(dur)} s)"
    if INSTR.search(title):
        vocal.append((-0.6, "Spotify: 'instrumental' in the title"))
    if VOCAL.search(title):
        vocal.append((+0.6, f"Spotify: '{VOCAL.search(title).group(0)}' in the title"))
    if len(t.get("artists") or []) >= 3:
        vocal.append((+0.15, "Spotify: 3+ credited artists (often a singer among them)"))
    return {"id": "sp:" + t["id"], "title": title, "artists": arts, "duration_s": dur,
            "url": f"https://open.spotify.com/track/{t['id']}", "years": years, "vocal": vocal, "hard_out": hard,
            "platform": "spotify"}
