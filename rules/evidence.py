# -*- coding: utf-8 -*-
"""Evidence the rules read from YouTube Music and from listening, each cached in cache/music.sqlite.

  album_year(con, album_id)       -> release year of an album (albums table)
  earliest(con, track)            -> (earliest release year anywhere, evidence)   used by rules/modernity.py
  cover_check(con, vid, title, a) -> older original by someone else, or None      used by rules/modernity.py
  lyrics_chars(vid)               -> length of the lyrics YT Music has (0 = none) used by rules/vocal.py
  singer(con, artist)             -> is this artist a singer (lyrics on top songs) used by rules/vocal.py, sources/foreign.py
  full_check / heard              -> the whole-track listen (PANNs, voice_audio)   used by music.verdict when AUDIO is on

The database lock and the YouTube Music clients are reached through `music` at call time, so the tests'
patch.object(music, ...) still applies.
"""
import json
import re

import music
import voice_audio

from . import titles


def album_year(con, aid):
    if not aid:
        return None
    with music._lock:
        r = con.execute("select year from albums where album_id=?", (aid,)).fetchone()
    if r:
        return r[0]
    album = None
    try:
        album = music.retry(music.anon().get_album, aid)
        y = album.get("year")
        y = int(y) if str(y or "").isdigit() else None
    except Exception:
        y = None
    with music._lock:
        import catalog
        catalog.capture_youtube_detail(con, "release", aid, album)
        con.execute("insert or replace into albums values(?,?)", (aid, y)); con.commit()
    return y


# ---------------- 2. year ----------------

def earliest(con, t):
    """Earliest release year anywhere on YT Music + title evidence. (year, evidence)."""
    title, arts = t.get("title") or "", music.names(t)
    aid = (t.get("album") or {}).get("id")
    own = t.get("album_year") or album_year(con, aid)
    years, ev = ([own], [f"album {own}"]) if own else ([], [])
    if titles.CLASSICAL.search(f"{title} {arts}"):
        return 0, "classical repertoire"
    if titles.COVER.search(title):
        return 0, "cover/arrangement of an older song"
    for m in re.findall(r"\b(19[5-9]\d|20[0-2]\d)\b", title):
        years.append(int(m)); ev.append(f"title {m}")
    # tracks from mixes/videos often carry no album: the search below then supplies the year;
    # for album tracks it looks for the same track on older albums / compilations
    if not years or min(years) >= music.MODERN_FROM:
        base, who = titles.VARIANT.sub("", title).strip().lower(), {a.strip().lower() for a in arts.split(",") if a.strip()}
        try:
            import ytsearch
            hits = ytsearch.versions(arts, base, 20)
        except Exception:
            hits = []
        n = 0
        for h in hits:
            hb = titles.VARIANT.sub("", h.get("title") or "").strip().lower()
            if not hb or not (hb == base or (len(hb) >= 4 and hb in base)):  # video titles carry "Artist - " etc.
                continue
            if not who & {a["name"].lower() for a in h.get("artists") or []}:
                continue
            y = album_year(con, (h.get("album") or {}).get("id"))
            if y:
                years.append(y); ev.append(f"{y}: {(h.get('album') or {}).get('name')}")
            n += 1
            if n >= 4:
                break
    if not years and t.get("videoId"):
        # user-uploaded videos have no album: the upload date is the earliest evidence we can get
        # (2026-10-23: 3 642 of 7 379 sampled tracks were dropped only for "no year")
        try:
            mf = (music.retry(music.anon().get_song, t["videoId"]).get("microformat") or {}).get("microformatDataRenderer") or {}
            up = str(mf.get("uploadDate") or mf.get("publishDate") or "")[:4]
            if up.isdigit():
                years.append(int(up)); ev.append(f"uploaded {up}")
        except Exception:
            pass
    if not years:
        return None, "no release year found"
    return min(years), "; ".join(ev)[:300]


# ---------------- 3. vocals ----------------

def lyrics_chars(vid):
    w = music.retry(music.anon().get_watch_playlist, videoId=vid, limit=1)
    if not w.get("lyrics"):
        return 0
    try:
        return len((music.retry(music.anon().get_lyrics, w["lyrics"]) or {}).get("lyrics") or "")
    except Exception:
        return 0


# ---------------- singing artist ----------------

ARTIST_TOP = 5   # popular songs of the artist checked for lyrics
# 2026-10-20: best when the artist works without vocals at all -> keep only artists whose popular songs are
# (almost) all lyric-free: 2+ of the top 5 with lyrics = a singing artist, all his tracks out.
# 2026-10-24: raised to 4+ of the top 5 (singer() below).


def artist_id(a):
    aid, name = a.get("id"), a.get("name") or ""
    if not aid and name:  # uploads/videos often carry the artist name only
        try:
            import ytsearch
            aid = ytsearch.artist_id(name)
        except Exception:
            aid = None
    return aid


def mark_singer(con, a, why):
    """Singing heard in a solo track of this artist. Only the SECOND such track marks him a singer (2026-10-24: one
    vocal track used to ban a mostly instrumental artist); his other tracks are then not downloaded again."""
    aid = artist_id(a)
    if aid:
        with music._lock:
            r = con.execute("select coalesce(heard_n,0) from artists where artist_id=?", (aid,)).fetchone()
            n = (r[0] if r else 0) + 1
            con.execute("insert or ignore into artists(artist_id,name,singer,checked_at) values(?,?,0,datetime('now'))",
                        (aid, a.get("name")))
            con.execute("update artists set heard_n=?, singer=case when ?>=2 then 1 else singer end, source=? "
                        "where artist_id=?", (n, n, why, aid))
            con.commit()


def singer(con, a):
    """Is this artist a singer? = 4+ of the top ARTIST_TOP songs on the artist page have lyrics on YT Music, or
    every song when the page lists only one or two. Catches songs whose own lyrics YT lacks (Rammstein, Shortparis,
    KAYA...). Cached per artist."""
    aid, name = artist_id(a), a.get("name") or ""
    if not aid:
        return False
    with music._lock:
        r = con.execute("select singer from artists where artist_id=?", (aid,)).fetchone()
    if r:
        return bool(r[0])
    page = None
    try:
        page = music.retry(music.anon().get_artist, aid)
        songs = ((page.get("songs") or {}).get("results") or [])[:ARTIST_TOP]
    except Exception:
        songs = []
    sung = sum(1 for x in songs if x.get("videoId") and lyrics_chars(x["videoId"]))
    # 2026-10-24: 2+ of 5 banned mostly-instrumental artists (Uppermost) — every track is listened to anyway now
    is_singer = sung >= 4 or (0 < len(songs) <= 2 and sung == len(songs))
    with music._lock:
        import catalog
        catalog.capture_youtube_detail(con, "artist", aid, page)
        con.execute("insert or replace into artists(artist_id,name,top_checked,top_sung,singer,checked_at,source) "
                    "values(?,?,?,?,?,datetime('now'),'lyrics of top songs')", (aid, name, len(songs), sung, int(is_singer)))
        con.commit()
    return is_singer


def heard(con, t):
    """Listening verdict (fast, whole track) -> (verdict, reason). Cached in tracks.full_*."""
    v = full_check(con, t["videoId"], t.get("title") or "", t.get("artists"))
    if v is None:
        return "unknown", "audio not available"
    if v == "calm":
        return "calm", "calm / lofi by sound"
    return ("vocal", "voice heard") if v else ("ok", "no voice in the whole track")


# ---------------- background worker: whole-track check ----------------
# 2026-10-23: download and listen to the whole length, always in the background, since the resources sit idle
# anyway. The worker listens to EVERY track of the playlist and of the prepared next list in full and
# throws out anything with singing; every few hours it takes new tracks from the search source into the pool.
# Whole-track calibration (seconds with vocals-stem/mix > 0.4): Strobe 31, Persona 2, Anyma Syren 17, Bicep Glue 10
# (instrumental / chops) vs Charlotte de Witte Overdrive 66, Kavinsky Nightcall 75, Adele Hello 228 (sung).
FULL_SECONDS, FULL_SHARE = 10 ** 9, voice_audio.FAST_SHARE  # since PANNs: share of voiced 5 s windows only


def cover_check(con, vid, title, artists):
    """2026-10-23: modern tracks only. A new instrumental/lofi version of an older song by someone else
    (Heat Waves 2020, Ordinary People 2004…) passes the album-year test, so: search the TITLE alone; the same title by
    another artist released before music.MODERN_FROM = an older original -> verdict 'cover'. Cached in tracks.cover_of.
    Strict by design: common titles that an older song already used are dropped too."""
    with music._lock:
        r = con.execute("select cover_of from tracks where videoId=?", (vid,)).fetchone()
    if r and r[0] is not None:
        return r[0] or None
    base = titles.VARIANT.sub("", re.sub(r"\((instrumental|lofi|lo-fi|slowed|sped up|remix)[^)]*\)", "", title or "",
                                  flags=re.I)).strip().lower()
    mine = {a.strip().lower() for a in (artists or "").split(",") if a.strip()}
    found = ""
    if base:
        try:
            import ytsearch
            hits = ytsearch.title_elsewhere(base, 10)
        except Exception:
            hits = []
        for h in hits:
            if titles.VARIANT.sub("", h.get("title") or "").strip().lower() != base:
                continue
            if mine & {a["name"].lower() for a in h.get("artists") or []}:
                continue
            yr = album_year(con, (h.get("album") or {}).get("id"))
            if yr and yr < music.MODERN_FROM:
                found = f"{music.names(h)} — {h.get('title')} ({yr})"
                break
    with music._lock:
        con.execute("update tracks set cover_of=? where videoId=?", (found, vid))
        if found:
            con.execute("update tracks set verdict='cover', reason=? where videoId=?", (f"older song: {found}", vid))
        con.commit()
    return found or None


def full_check(con, vid, title="", artists=None):
    """Whole-track verdict (PANNs) + AudioSet tags, cached. -> True (vocal) / False (clean) / None (no audio)."""
    with music._lock:
        r = con.execute("select full_seconds, full_share, full_method, features from tracks where videoId=?",
                        (vid,)).fetchone()
    with music._lock:
        con.execute("create table if not exists emb(videoId text primary key, vec blob, at text)")
        has_emb = con.execute("select 1 from emb where videoId=?", (vid,)).fetchone() is not None
    if r and r[0] is not None and r[2] == "panns" and '"energy"' in (r[3] or "") and has_emb:
        sec, share = r[0], r[1]
        res = json.loads(r[3])
    else:
        res = voice_audio.voice_fast(vid)
        if res is None:
            return None
        sec, share = res["voice_s"], res["share"]
        emb_b = res.pop("_emb", None)
        with music._lock:
            if emb_b:
                con.execute("create table if not exists emb(videoId text primary key, vec blob, at text)")
                con.execute("insert or replace into emb values(?,?,datetime('now'))", (vid, emb_b))
            con.execute("insert or ignore into tracks(videoId,title) values(?,?)", (vid, title))
            con.execute("update tracks set full_seconds=?, full_share=?, features=?, full_method='panns', "
                        "full_at=datetime('now') where videoId=?", (sec, share, json.dumps(res), vid))
            con.commit()
    vocal = sec >= FULL_SECONDS or share >= FULL_SHARE
    if not vocal and not voice_audio.energetic(res):
        with music._lock:
            con.execute("update tracks set verdict='calm', reason=? where videoId=?",
                        (f"calm: energy {res.get('energy')} vs calm {res.get('calm')}", vid))
            con.commit()
        return "calm"
    if vocal:
        with music._lock:
            con.execute("update tracks set verdict='vocal', reason=? where videoId=?",
                        (f"whole track: voice in {round(share * 100)}% of 5 s windows ({sec} s)", vid))
            con.commit()
        if artists and len(artists) == 1:
            mark_singer(con, artists[0], f"heard in full: {title} ({sec} s)")
    return vocal
