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
# the worker (label(); recently played tracks first, so the penalty learns from the listener's skips). The pick
# itself never goes to the network: it reads what is stored (known()).
PRIOR_GAP = 0.30      # the owner's word (2026-12-31): vocal tracks get skipped. Reward points a sure vocal track loses
PRIOR_PLAYS = 20      # how many labelled plays of each kind it takes before the listener's own record counts as much
MIN_GAP = 0.15        # however the record looks, a sure vocal track always loses at least this much
MAX_GAP = 0.60
VOCAL_FROM = 0.30     # a score at or below this costs nothing; a sure song (0.9) costs the whole gap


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
    """{videoId: score} for the ids whose vocals are known from stored evidence (one keyed read; the caller holds the
    database lock when it needs one)."""
    ids = [v for v in ids if v]
    if not ids or not con.execute("select 1 from sqlite_master where name='tracks'").fetchone():
        return {}
    cols = {r[1] for r in con.execute("pragma table_info(tracks)")}
    want = [c if c in cols else "null" for c in ("title", "lyrics_chars", "verdict", "vocal_score")]
    out = {}
    for vid, *facts in con.execute(f"select videoId, {', '.join(want)} from tracks "
                                   "where videoId in (select value from json_each(?))", (json.dumps(ids),)):
        score = quick_score(*facts)
        if score is not None:
            out[vid] = score
    return out


def penalty(score, gap):
    """Reward points a track with this vocal score loses: 0 up to VOCAL_FROM, the whole gap for a sure song."""
    if score is None:
        return 0.0
    return gap * clamp((score - VOCAL_FROM) / (0.9 - VOCAL_FROM))


def learned_gap(plays):
    """The penalty for a sure vocal track from (reward, vocal score) pairs of the listener's own plays: the mean reward
    of instrumental plays minus that of vocal plays, shrunk toward PRIOR_GAP and kept within MIN_GAP..MAX_GAP.
    Returns (gap, vocal plays, instrumental plays)."""
    vocal = [r for r, s in plays if s is not None and s >= 0.5]
    instr = [r for r, s in plays if s is not None and s <= VOCAL_FROM]
    n = min(len(vocal), len(instr))
    measured = (sum(instr) / len(instr) - sum(vocal) / len(vocal)) if n else 0.0
    gap = (n * measured + PRIOR_PLAYS * PRIOR_GAP) / (n + PRIOR_PLAYS)
    return max(MIN_GAP, min(MAX_GAP, gap)), len(vocal), len(instr)


def played_with_scores(con, limit=2000):
    """(reward, vocal score or None) of the latest rated plays."""
    if not con.execute("select 1 from sqlite_master where name='plays'").fetchone():
        return []
    rows = con.execute("select videoId, reward from plays where reward is not null order by id desc limit ?",
                       (limit,)).fetchall()
    scores = known(con, {vid for vid, _ in rows})
    return [(float(r), scores.get(vid)) for vid, r in rows]


def unlabelled(con, ids):
    """The ids, in the order given, whose lyrics length is not stored yet (YouTube ids only; others have no lyrics
    page there)."""
    ids = [v for v in dict.fromkeys(ids) if isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_-]{11}", v)]
    if not ids:
        return []
    done = {r[0] for r in con.execute("select videoId from tracks where lyrics_chars is not null "
                                      "and videoId in (select value from json_each(?))", (json.dumps(ids),))}
    return [v for v in ids if v not in done]


def label(con, vid, lyrics=None):
    """Ask YouTube Music for this track's lyrics length once and store it; returns the stored length."""
    n = int((lyrics or evidence.lyrics_chars)(vid))
    with music._lock:
        con.execute("insert or ignore into tracks(videoId) values(?)", (vid,))
        con.execute("update tracks set lyrics_chars=? where videoId=?", (n, vid))
        con.commit()
    return n
