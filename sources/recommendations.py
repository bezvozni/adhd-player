# -*- coding: utf-8 -*-
"""Source: the YouTube Music recommender, exploited on every channel it exposes (The owner 2026-10-24: "систему рекомендаций
самого YouTube Music эксплуатировать на полную со всеми возможными фильтрами"). Kept separate from the people's
choice (sources/user_playlists.py). Every candidate goes through all rules (music.verdict).

Channels, one per step in turn (table rec_state):
  home            — his home page: every shelf (Mixed for you, Supermix, Discover / New Release Mix, albums and
                    playlists for him, artist shelves…); personal RD… mixes are re-read every time, the rest once
  playlist_radio  — YT radio built from a WHOLE playlist: ours (what passed) and his own playlists / Liked Music
  track_radio     — YT radio of tracks he listened through, 👍'd (Alt+C) or liked on YT
  related         — the "Related" tab of those tracks: You might also like (songs), Recommended playlists (their
                    tracks), Similar artists (their releases from 2022 on)
  moods           — YT Music mood & genre sections close to work-with-drive (Energize, Focus, Workout, Gaming,
                    Dance & electronic, Soundtracks)
Seeds already used by a channel are remembered (rec_seen), so each step brings new material.
"""
import music
from .common import to_pool

NAME = "recommendations"
CHANNELS = ["home", "playlist_radio", "track_radio", "related", "moods"]
PER_LIST, LISTS_PER_STEP, SEEDS_PER_STEP = 100, 12, 4
MOODS = ("Energize", "Focus", "Workout", "Gaming", "Dance & electronic", "Soundtracks")


def _state(con):
    with music._lock:
        con.execute("create table if not exists rec_seen(id text primary key, at text)")
        con.execute("create table if not exists rec_state(k text primary key, v integer)")
        con.execute("insert or ignore into rec_state values('turn', 0)")
        n = con.execute("select v from rec_state where k='turn'").fetchone()[0]
        con.execute("update rec_state set v=v+1 where k='turn'")
        con.commit()
    return CHANNELS[n % len(CHANNELS)]


def _seen(con, key):
    with music._lock:
        return con.execute("select 1 from rec_seen where id=?", (key,)).fetchone() is not None


def _mark(con, key):
    with music._lock:
        con.execute("insert or replace into rec_seen values(?, datetime('now'))", (key,))
        con.commit()


def _album_tracks(y, bid):
    a = music.retry(y.get_album, bid)
    yr = int(a["year"]) if str(a.get("year") or "").isdigit() else None
    return [dict(t, album={"id": bid, "name": a.get("title")}, album_year=yr) for t in a.get("tracks") or []]


def _seed_tracks(con, y):
    """Tracks that tell YT what he wants: listened through > 👍 Alt+C > liked on YT (newest first)."""
    with music._lock:
        done = [r[0] for r in con.execute("select videoId from plays where outcome='done' and videoId<>'' "
                                          "order by id desc")] if con.execute(
            "select 1 from sqlite_master where name='plays'").fetchone() else []
        liked = [r[0] for r in con.execute("select videoId from liked order by at desc")]
    yt = []
    try:
        yt = [t["videoId"] for t in (y.get_liked_songs(limit=200).get("tracks") or []) if t.get("videoId")]
    except Exception:
        pass
    out = []
    for v in done + liked + yt:
        if v and v not in out:
            out.append(v)
    return out


def ch_home(con, y):
    home = music.retry(y.get_home, limit=100)
    songs, lists = [], []
    for shelf in home:
        sh = shelf.get("title") or "?"
        for it in shelf.get("contents") or []:
            if not it:
                continue
            if it.get("videoId"):
                songs.append(it)
            elif it.get("playlistId") and it["playlistId"] != music.target():
                lists.append((sh, "pl", it["playlistId"], it.get("title")))
            elif str(it.get("browseId", "")).startswith("MPRE"):
                lists.append((sh, "album", it["browseId"], it.get("title")))
    res = {"home songs": to_pool(con, songs, NAME, "home: songs")}
    fresh = [x for x in lists if x[2].startswith("RD") or not _seen(con, x[2])]
    for sh, kind, lid, title in fresh[:LISTS_PER_STEP]:
        try:
            if kind == "album":
                ts = _album_tracks(y, lid)
            elif lid.startswith("RD"):
                ts = music.retry(y.get_watch_playlist, playlistId=lid, limit=PER_LIST).get("tracks") or []
            else:
                ts = music.retry(y.get_playlist, lid, limit=PER_LIST).get("tracks") or []
        except Exception as e:
            music.log(f"recommendations/home: skip {title}: {str(e)[:60]}")
            continue
        res[f"{sh} / {title}"[:80]] = to_pool(con, ts[:PER_LIST], NAME, f"home: {sh} / {title}")
        _mark(con, lid)
    return res


def ch_playlist_radio(con, y):
    lists = [(music.target(), "our playlist"), ("LM", "his Liked Music")]
    try:
        lists += [(p["playlistId"], p.get("title")) for p in y.get_library_playlists(limit=100)
                  if p.get("playlistId") not in ("LM", music.target()) and p.get("title") not in music.OWN_PLAYLISTS_SKIP]
    except Exception:
        pass
    res = {}
    for pid, title in lists[:6]:
        try:
            ts = music.retry(y.get_watch_playlist, playlistId="RDAMPL" + pid, limit=PER_LIST).get("tracks") or []
        except Exception as e:
            music.log(f"recommendations/playlist_radio: {title}: {str(e)[:60]}")
            continue
        res[f"radio of {title}"[:80]] = to_pool(con, ts, NAME, f"playlist radio: {title}")
    return res


def ch_track_radio(con, y):
    res = {}
    seeds = [v for v in _seed_tracks(con, y) if not _seen(con, "radio:" + v)][:SEEDS_PER_STEP]
    for v in seeds:
        try:
            w = music.retry(y.get_watch_playlist, videoId=v, radio=True, limit=PER_LIST)
            ts = w.get("tracks") or []
        except Exception as e:
            music.log(f"recommendations/track_radio: {v}: {str(e)[:60]}")
            continue
        head = ts[0].get("title") if ts else v
        res[f"radio of {head}"[:80]] = to_pool(con, ts[1:], NAME, f"track radio: {head}")
        _mark(con, "radio:" + v)
    return res


def ch_related(con, y):
    res = {}
    seeds = [v for v in _seed_tracks(con, y) if not _seen(con, "related:" + v)][:SEEDS_PER_STEP]
    for v in seeds:
        try:
            w = music.retry(y.get_watch_playlist, videoId=v, limit=1)
            head = (w.get("tracks") or [{}])[0].get("title", v)
            sections = music.retry(y.get_song_related, w["related"]) if w.get("related") else []
        except Exception as e:
            music.log(f"recommendations/related: {v}: {str(e)[:60]}")
            continue
        for sec in sections:
            st, items = sec.get("title") or "?", sec.get("contents") or []
            tracks = [x for x in items if x.get("videoId")]
            if tracks:
                res[f"{head} / {st}"[:80]] = to_pool(con, tracks, NAME, f"related to {head}: {st}")
            for x in items[:5]:  # recommended playlists and similar artists
                try:
                    if x.get("playlistId") and not _seen(con, x["playlistId"]):
                        ts = music.retry(y.get_playlist, x["playlistId"], limit=PER_LIST).get("tracks") or []
                        res[f"{head} / playlist {x.get('title')}"[:80]] = to_pool(
                            con, ts, NAME, f"related to {head}: playlist {x.get('title')}")
                        _mark(con, x["playlistId"])
                    elif str(x.get("browseId", "")).startswith("UC") and not _seen(con, x["browseId"]):
                        art = music.retry(y.get_artist, x["browseId"])
                        rels = [r for k in ("singles", "albums") for r in ((art.get(k) or {}).get("results") or [])
                                if str(r.get("year") or "").isdigit() and int(r["year"]) >= music.MODERN_FROM][:3]
                        ts = []
                        for r in rels:
                            ts += _album_tracks(y, r["browseId"])
                        res[f"{head} / artist {x.get('title')}"[:80]] = to_pool(
                            con, ts, NAME, f"related to {head}: similar artist {x.get('title')}")
                        _mark(con, x["browseId"])
                except Exception as e:
                    music.log(f"recommendations/related item: {str(e)[:60]}")
        _mark(con, "related:" + v)
    return res


def ch_moods(con, y):
    res = {}
    cats = music.retry(y.get_mood_categories)
    params = [(it["title"], it["params"]) for sec in cats.values() for it in sec if it.get("title") in MOODS]
    for title, prm in params:
        try:
            pls = music.retry(y.get_mood_playlists, prm)
        except Exception:
            continue
        for p in [p for p in pls if not _seen(con, p["playlistId"])][:2]:
            try:
                ts = music.retry(y.get_playlist, p["playlistId"], limit=PER_LIST).get("tracks") or []
            except Exception:
                continue
            res[f"{title} / {p.get('title')}"[:80]] = to_pool(con, ts, NAME, f"moods: {title} / {p.get('title')}")
            _mark(con, p["playlistId"])
    return res


def step(con):
    y = music.api()
    ch = _state(con)
    res = {"home": ch_home, "playlist_radio": ch_playlist_radio, "track_radio": ch_track_radio,
           "related": ch_related, "moods": ch_moods}[ch](con, y)
    return {f"{ch}: {k}"[:90]: v for k, v in res.items()}
