# -*- coding: utf-8 -*-
"""Modernity: how sure we are that a track is a 2022+ ORIGINAL. The owner's rule: any evidence of an earlier release = out.

Hard "older" signals (score 0):
  - the track's own album/single year < 2022
  - the same title by the same artist on any earlier album / compilation (reissue, remaster, "best of")
  - the same title by ANOTHER artist released earlier (a cover / new version of an older song)
  - a year < 2022 in the title; classical repertoire (Op., BWV, K., composer names)
  - reissue words: remaster, anniversary, re-recorded, redux, reissue
Soft signals (weights):
  + album / single year ≥ 2022 (strongest)          + video uploaded ≥ 2022
  + only 2022+ versions found in search             + artist's first release ≥ 2020 (a new artist)
  − rework words: reimagined, remake, rework, "in style of", theme, cover, tribute (derivative of something older)
  − no year evidence at all (unknown ≠ modern)
Pass = score ≥ PASS.
"""
import re

import music
from . import Assessment, clamp, evidence, titles

PASS = 0.5
REISSUE = re.compile(r"\b(remaster\w*|anniversary|re-?recorded|redux|reissue)\b", re.I)
REWORK = re.compile(r"\b(reimagined|remake|rework|in (the )?style of|theme|cover|tribute|rendition|arr\.)\b", re.I)


def _artist_debut(con, artist_id):
    """Earliest release year on the artist page (cached in table artist_debut)."""
    if not artist_id:
        return None
    with music._lock:
        con.execute("create table if not exists artist_debut(artist_id text primary key, year integer)")
        r = con.execute("select year from artist_debut where artist_id=?", (artist_id,)).fetchone()
    if r:
        return r[0]
    y = None
    try:
        a = music.retry(music.anon().get_artist, artist_id)
        yrs = [int(x["year"]) for k in ("albums", "singles") for x in ((a.get(k) or {}).get("results") or [])
               if str(x.get("year") or "").isdigit()]
        y = min(yrs) if yrs else None
    except Exception:
        pass
    with music._lock:
        con.execute("insert or replace into artist_debut values(?,?)", (artist_id, y))
        con.commit()
    return y


def assess(con, t):
    title, arts = t.get("title") or "", music.names(t)
    ev = []
    if titles.CLASSICAL.search(f"{title} {arts}"):
        return Assessment(0.0, ["classical repertoire"], hard=True)
    if REISSUE.search(title):
        return Assessment(0.0, [f"reissue word in title: {REISSUE.search(title).group(0)}"], hard=True)
    # earliest release of this title by this artist (album years, other albums, upload date, title year) — cached
    with music._lock:
        r = con.execute("select earliest, evidence from tracks where videoId=?", (t["videoId"],)).fetchone()
    if r and r[0] is not None:
        year, evid = r
    else:
        year, evid = evidence.earliest(con, t)
        with music._lock:
            con.execute("insert or ignore into tracks(videoId,title,artists) values(?,?,?)", (t["videoId"], title, arts))
            con.execute("update tracks set earliest=?, evidence=? where videoId=?", (year, evid, t["videoId"]))
            con.commit()
    if year is not None and year < music.MODERN_FROM:
        return Assessment(0.0, [f"earlier release {year or 'old'}: {evid}"], hard=True)
    older = evidence.cover_check(con, t["videoId"], title, arts)
    if older:
        return Assessment(0.0, [f"older song with this title: {older}"], hard=True)
    score = 0.0
    if year is None:
        score += 0.2; ev.append("no release year found (−)")
    else:
        if "album" in (evid or "") or t.get("album_year"):
            score += 0.6; ev.append(f"album/single {year} (+0.6)")
        if "uploaded" in (evid or ""):
            score += 0.35; ev.append(f"uploaded {year} (+0.35)")
        if ":" in (evid or ""):
            score += 0.15; ev.append("all versions found are 2022+ (+0.15)")
    aid = next((a.get("id") for a in t.get("artists") or [] if a.get("id")), None)
    debut = _artist_debut(con, aid)
    if debut and debut >= 2020:
        score += 0.15; ev.append(f"new artist, first release {debut} (+0.15)")
    elif debut:
        ev.append(f"artist active since {debut} (neutral)")
    if REWORK.search(title):
        score -= 0.3; ev.append(f"rework word «{REWORK.search(title).group(0)}» (−0.3)")
    return Assessment(clamp(score), ev)


def from_facts(f):
    """Direct release evidence written by Spotify / SoundCloud (platforms/*.facts). Any sure-enough year before
    2022 = out (The owner: any evidence of an earlier release); otherwise the surest 2022+ year sets the confidence."""
    old = [(y, s, w) for y, s, w in f.get("years") or [] if y < 2022 and s >= 0.7]
    if old:
        return Assessment(0.0, [f"{w} (< 2022)" for _, _, w in old], hard=True)
    new = [(y, s, w) for y, s, w in f.get("years") or [] if y >= 2022]
    if not new:
        return Assessment(0.2, ["the platform shows no 2022+ date"])
    s = max(x[1] for x in new)
    return Assessment(clamp(0.3 + 0.6 * s), [w for _, _, w in new])
