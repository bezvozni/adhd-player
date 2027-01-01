# -*- coding: utf-8 -*-
"""Vocal distraction: how strongly singing / speech in a track pulls attention (0 = none, 1 = a song).
Not just "is there a voice": a sung song or rap distracts, a short chopped vocal sample barely does.

Signals (weights on a 0.2 baseline = "unknown"):
  + lyrics on YT Music: ≥ 300 chars +0.7 (a song), 60–300 +0.3 (a hook / chops), 1–60 +0.15
  + featured singer / "vocal" in the title +0.6
  + the artist sings: share of his top songs with lyrics × 0.4; a singer remembered by ear +0.4
  + song-ish words in the source playlist title (songs, hits, rap, pop, karaoke…) +0.15
  + audio (PANNs, only when listened — Alt+C or AUDIO on): voice in ≥ 4 % of 5 s windows +0.6, none −0.3
  − "(Instrumental)", "no vocals", "без слов" in the title −0.5
  − source playlist promises instrumental / no vocals −0.15
  − no lyrics on YT Music −0.1
  − instrumental-genre words in the title (techno, dnb, phonk, synthwave, OST, beat…) −0.05
Distracting = score ≥ OUT.
"""
import json
import re
import sqlite3

import music
import voice_audio
from . import Assessment, clamp, evidence, titles

OUT = 0.5
INSTR_TITLE = re.compile(r"instrumental|no vocals?|without vocals|without words|без слов|без слів|beat\b|beats\b", re.I)
GENRE_INSTR = re.compile(r"\b(techno|dnb|drum ?(and|&|n) ?bass|phonk|synthwave|darksynth|ost|soundtrack|score|"
                         r"trance|house|dubstep|edm|breakbeat|idm|ambient)\b", re.I)
SONGISH = re.compile(r"\b(songs?|hits|rap|hip ?hop|pop|karaoke|lyrics|песни|пісні|хиты)\b", re.I)


def assess(con, t, source_title=""):
    title, arts = t.get("title") or "", music.names(t)
    score, ev = 0.2, ["baseline 0.2 (unknown)"]
    if titles.FEAT.search(title):
        score += 0.6; ev.append("featured singer / vocal in title (+0.6)")
    if INSTR_TITLE.search(title):
        score -= 0.5; ev.append(f"«{INSTR_TITLE.search(title).group(0)}» in title (−0.5)")
    if GENRE_INSTR.search(title):
        score -= 0.05; ev.append("instrumental genre word in title (−0.05)")
    # lyrics (cached in tracks.lyrics_chars)
    with music._lock:
        r = con.execute("select lyrics_chars from tracks where videoId=?", (t["videoId"],)).fetchone()
    n = r[0] if r and r[0] is not None else None
    if n is None:
        n = evidence.lyrics_chars(t["videoId"])
        with music._lock:
            con.execute("insert or ignore into tracks(videoId,title,artists) values(?,?,?)", (t["videoId"], title, arts))
            con.execute("update tracks set lyrics_chars=? where videoId=?", (n, t["videoId"]))
            con.commit()
    if n >= 300:
        score += 0.7; ev.append(f"lyrics {n} chars — a song (+0.7)")
    elif n >= 60:
        score += 0.3; ev.append(f"lyrics {n} chars — hook / chops (+0.3)")
    elif n > 0:
        score += 0.15; ev.append(f"lyrics {n} chars (+0.15)")
    else:
        score -= 0.1; ev.append("no lyrics on YT Music (−0.1)")
    # the artist
    for a in (t.get("artists") or [])[:2]:
        if not a.get("name"):
            continue
        evidence.singer(con, a)  # fills the artists table if needed
        with music._lock:
            row = con.execute("select top_checked, top_sung, coalesce(heard_n,0), singer from artists where name=?",
                              (a["name"],)).fetchone()
        if row:
            checked, sung, heard, is_singer = row
            if checked:
                share = (sung or 0) / checked
                if share:
                    score += 0.4 * share; ev.append(f"{a['name']}: {sung}/{checked} top songs have lyrics (+{0.4 * share:.2f})")
            if heard >= 2 or (is_singer and not checked):
                score += 0.4; ev.append(f"{a['name']}: singing heard before (+0.4)")
    # where it was found
    if source_title:
        if titles.NO_VOCALS_TITLE.search(source_title):
            score -= 0.15; ev.append("source playlist promises no vocals (−0.15)")
        elif SONGISH.search(source_title):
            score += 0.15; ev.append("source playlist is song-ish (+0.15)")
    # audio, only if this track was already listened to (cached)
    with music._lock:
        r = con.execute("select full_share, full_method from tracks where videoId=?", (t["videoId"],)).fetchone()
    if r and r[1] == "panns" and r[0] is not None:
        if r[0] >= voice_audio.FAST_SHARE:
            score += 0.6; ev.append(f"voice heard in {round(r[0] * 100)}% of the audio (+0.6)")
        else:
            score -= 0.3; ev.append("no voice in the audio (−0.3)")
    return Assessment(clamp(score), ev)


def from_facts(f):
    """Vocal signs written by Spotify / SoundCloud themselves (title, genre, author's tags) — platforms/*.facts."""
    score, ev = 0.3, ["baseline 0.3 (platform)"]
    for w, why in f.get("vocal") or []:
        score += w
        ev.append(f"{why} ({w:+.2f})")
    return Assessment(clamp(score), ev)


# ---------------- vocals in the live picks (issue #447) ----------------
# The live selection (retention.pick_by_source) ranks the Drive archive, which assess() above rarely reaches (it
# runs while no page is open and only after the modernity rule passes). These parts work from cheap evidence alone:
# the title and the length of the lyrics YouTube Music has (tracks.lyrics_chars), filled slowly in the background by
# the worker (label(); recently played tracks first, then the recordings held locally). The pick itself never goes to
# the network: it reads what is stored (known()).
KEEP_ARTIST_MEAN = 0.5   # an artist the listener held this well (mean reward of their plays) keeps their vocal tracks


def quick_score(title, lyrics_chars, verdict=None, vocal_score=None):
    """0..1 like assess(), from stored evidence only; None when nothing is known yet. A stored assess() score already
    weighs the title; otherwise the lyrics length and the title signs below are weighed as assess() weighs them."""
    title = title or ""
    feat, instrumental = bool(titles.FEAT.search(title)), bool(INSTR_TITLE.search(title))
    if vocal_score is not None:
        score = float(vocal_score)
    elif lyrics_chars is not None or feat or instrumental or verdict == "vocal":
        n = None if lyrics_chars is None else int(lyrics_chars)
        score = 0.2 if n is None else 0.9 if n >= 300 else 0.5 if n >= 60 else 0.35 if n > 0 else 0.1
        score += (0.6 if feat else 0.0) - (0.5 if instrumental else 0.0)
    else:
        return None
    if verdict == "vocal":   # heard in the audio, or tagged by the listener
        score = max(score, 0.8)
    return clamp(score)


def known(con, ids):
    """{videoId: score} for the ids whose vocals are known from stored evidence. One keyed statement answered as one
    row: Python's sqlite3 gives up the GIL for every row it fetches, so a row per track held music._lock long (#292)."""
    ids = [v for v in dict.fromkeys(ids) if v]
    if not ids:
        return {}
    found = con.execute("select json_group_array(json_array(videoId, title, lyrics_chars, verdict, vocal_score)) "
                        "from tracks where videoId in (select value from json_each(?))", (json.dumps(ids),)).fetchone()[0]
    out = {}
    for vid, *facts in json.loads(found or "[]"):
        score = quick_score(*facts)
        if score is not None:
            out[vid] = score
    return out


def sung(score):
    """Distracting vocals by the module's long-standing threshold."""
    return score is not None and score >= OUT


def unlabelled(con, ids, limit=None):
    """The ids, in the order given, whose lyrics length is not stored yet (YouTube ids only; others have no lyrics
    page there). One statement answered as one row."""
    ids = [v for v in dict.fromkeys(ids) if isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_-]{11}", v)]
    if not ids:
        return []
    done = set(json.loads(con.execute(
        "select json_group_array(videoId) from tracks where lyrics_chars is not null "
        "and videoId in (select value from json_each(?))", (json.dumps(ids),)).fetchone()[0] or "[]"))
    todo = [v for v in ids if v not in done]
    return todo if limit is None else todo[:limit]


def label(con, vid, lyrics=None):
    """Ask YouTube Music for this track's lyrics length once and store it; returns the stored length. A track the
    database has no row for gets one with the title and artists the player knows, so later writers keep them."""
    n = int((lyrics or evidence.lyrics_chars)(vid))
    with music._lock:
        if not con.execute("update tracks set lyrics_chars=? where videoId=?", (n, vid)).rowcount:
            row = None
            for table in ("local_audio", "plays"):
                try:
                    row = row or con.execute(f"select title, artists from {table} where videoId=? limit 1",
                                             (vid,)).fetchone()
                except sqlite3.OperationalError:   # a database without that table yet
                    pass
            con.execute("insert or ignore into tracks(videoId,title,artists,lyrics_chars) values(?,?,?,?)",
                        (vid, *(row or (None, None)), n))
        con.commit()
    return n
