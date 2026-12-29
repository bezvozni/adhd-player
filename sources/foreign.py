# -*- coding: utf-8 -*-
"""Rules for Spotify / SoundCloud candidates (platform facts -> platforms/*.py).

Order, cheapest first, every step can only take a track OUT:
 1. the platform's own hard facts: compilation, DJ mix / set, too short, not playable
 2. title / artist rules shared with YouTube (cover, remaster, feat., calm words, farms) and Alt+X memory
 3. modernity.from_facts: a release date / ISRC / "℗ 2019" before 2022 = out
 4. vocal.from_facts: "instrumental" / "vocal" / "rap" written by the platform or the author
 5. the same song on YouTube Music (title and artist must match): all YouTube rules run on it (album years,
    other versions, lyrics, singer artist). Its verdict counts: old / vocal / cover there = out here too.
    Not found on YouTube: Spotify needs the artist not to be a known singer; SoundCloud needs the author's own
    signs to be clean (no vocal words, not a sung genre).
Good ones go to the pool as "sp:<id>" / "sc:<id>" with a tracks row (scores + evidence) like YouTube tracks.
"""
import json
import re

import music
import ytsearch
import source_graph
import recording_identity
from rules import evidence, modernity, titles, vocal

PLATFORM_VTYPE = {"spotify": "SPOTIFY", "soundcloud": "SOUNDCLOUD"}


def _youtube_twin(f):
    a0 = re.split(r",| & | x | feat", f["artists"], flags=re.I)[0].strip()
    try:
        h = ytsearch.resolve(a0, f["title"])
    except Exception:
        return None
    if not h:
        return None
    if recording_identity.compatible(f, h):
        return h
    return None


def judge(con, f, detail=""):
    """-> (verdict, why, scores) for one platform track facts dict"""
    t = {"videoId": f["id"], "title": f["title"], "artists": [{"name": x.strip()} for x in f["artists"].split(",")]}
    if f.get("hard_out"):
        return "out", f["hard_out"], None
    if music.disliked(con, t):
        return "disliked", "Alt+X", None
    if titles.title_rules_fail(f["title"], f["artists"]) or titles.FARM.search(f["artists"]):
        return "out", "title / artist rules", None
    m = modernity.from_facts(f)
    if m.score < modernity.PASS:
        return "old", m.text(), (m, None)
    v = vocal.from_facts(f)
    if v.score >= vocal.OUT:
        return "vocal", v.text(), (m, v)
    tw = _youtube_twin(f)
    if tw and tw.get("videoType") in titles.OFFICIAL:
        yv, why = music.verdict(con, tw, detail)
        with music._lock:
            r = con.execute("select modern_score, vocal_score from tracks where videoId=?", (tw["videoId"],)).fetchone()
        if yv != "ok":
            return yv, f"YouTube Music twin {tw['videoId']}: {why}", (m, v)
        if r and r[0] is not None:
            m.score, m.evidence = min(m.score, r[0]), m.evidence + [f"YouTube twin modern {r[0]:.2f}"]
        if r and r[1] is not None:
            v.score, v.evidence = max(v.score, r[1]), v.evidence + [f"YouTube twin vocal {r[1]:.2f}"]
        f["yt_twin"] = tw["videoId"]
        return "ok", f"platform + YouTube twin {tw['videoId']}", (m, v)
    # no twin on YouTube: the platform's word and the artist's reputation
    for a in t["artists"][:2]:
        try:
            if evidence.singer(con, a):
                return "vocal", f"{a['name']}: a singer (YouTube artist page)", (m, v)
        except Exception:
            pass
    if f["platform"] == "spotify" and not any(w < 0 for w, _ in f.get("vocal") or []):
        v.score += 0.1
        v.evidence.append("no YouTube twin, nothing says instrumental (+0.10)")
        if v.score >= vocal.OUT:
            return "vocal", v.text(), (m, v)
    return "ok", "platform facts only (no YouTube twin)", (m, v)


def to_pool(con, facts_list, source, detail="", source_id=None):
    """the platform counterpart of sources.common.to_pool"""
    music.pool_table(con)
    with music._lock:
        if "yt_twin" not in [r[1] for r in con.execute("pragma table_info(tracks)")]:
            con.execute("alter table tracks add column yt_twin text")  # the same song on YouTube Music
        if "url" not in [r[1] for r in con.execute("pragma table_info(tracks)")]:
            con.execute("alter table tracks add column url text")  # the track page on its platform
    with music._lock:
        platform = next((f.get('platform') for f in facts_list if f.get('platform')), source)
        sid = source_id or source_graph.register(con, platform, 'search', detail.strip('«»') or source, detail or source)
        for f in facts_list:
            con.execute('insert or ignore into tracks(videoId,title,artists) values(?,?,?)', (f['id'], f['title'], f['artists']))
            source_graph.link(con, f['id'], sid)
        con.commit()
        have = {r[0] for r in con.execute("select videoId from pool where videoId in (select value from json_each(?))",
                                          (json.dumps([f["id"] for f in facts_list]),))}
    seen, cand = set(), []
    for f in facts_list:
        if f["id"] not in have and f["id"] not in seen:
            seen.add(f["id"])
            cand.append(f)
    good, why_out = [], {}
    for f in cand:
        verdict, why, sc = judge(con, f, detail)
        m, v = sc if sc else (None, None)
        with music._lock:
            con.execute("insert or ignore into tracks(videoId,title,artists) values(?,?,?)", (f["id"], f["title"], f["artists"]))
            con.execute("update tracks set verdict=?, reason=?, vtype=?, modern_score=?, modern_evidence=?, "
                        "vocal_score=?, vocal_evidence=?, earliest=?, yt_twin=?, url=? where videoId=?",
                        (verdict, why[:500], PLATFORM_VTYPE[f["platform"]],
                         m.score if m else None, m.text() if m else None, v.score if v else None,
                         v.text() if v else None, min([y for y, _, _ in f["years"]] or [None]) if f["years"] else None,
                         f.get("yt_twin"), f.get("url"), f["id"]))
            con.commit()
        why_out[verdict] = why_out.get(verdict, 0) + 1
        if verdict == "ok":
            good.append(f)
            # A first-play queue must not wait for every remaining candidate's
            # network checks. Only an already-approved track is published here.
            with music._lock:
                con.execute("insert or ignore into pool(videoId,title,artists,added_at,source) values(?,?,?,datetime('now'),?)",
                            (f["id"], f["title"], f["artists"], f"{source}: {detail}"[:200]
                             + (f" [{f['tags']}]"[:80] if f.get("tags") else "")))
                import recommendation_archive
                recommendation_archive.queue_foreign(con, f["id"], priority=1)
                con.commit()
    return {"candidates": len(cand), "passed": len(good), "verdicts": why_out}
