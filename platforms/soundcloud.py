# -*- coding: utf-8 -*-
"""SoundCloud facts. Written by the uploader himself:
  * release_date (when he set it) and created_at (upload) — an upload is never before the release, so an upload
    ≥ 2022 alone is weaker evidence (old songs get re-uploaded);
  * genre and tag_list — authors often write "instrumental" / "vocal" / "rap" there directly;
  * description — "℗ 2019", "a classic from 1998", "originally released", "remaster" show older material
    (a bare "classic" does not: "neoclassical", "an instant classic");
  * duration — SoundCloud is full of hour-long DJ sets (out).
"""
import re

from . import INSTR, MAX_TRACK_S, MIN_TRACK_S, MIX, VOCAL

OLD_NOTE = re.compile(r"(?:(?:℗|\(p\)|©)\s*|\bclassic\s+(?:from\s+)?)(19\d\d|20[01]\d|202[01])|"
                      r"originally released|remaster|re-?upload", re.I)


def facts(t):
    title = t.get("title") or ""
    user = (t.get("user") or {}).get("username") or ""
    pub = t.get("publisher_metadata") or {}
    arts = pub.get("artist") or user
    tags = " ".join(filter(None, [t.get("genre"), t.get("tag_list")]))
    desc = t.get("description") or ""
    years, vocal, hard = [], [], None
    rd = (t.get("release_date") or "")[:4]
    if rd.isdigit():
        years.append((int(rd), 0.8, f"SoundCloud: release date {t.get('release_date')[:10]}"))
    up = (t.get("created_at") or "")[:4]
    if up.isdigit():
        years.append((int(up), 0.45, f"SoundCloud: uploaded {t.get('created_at')[:10]}"))
    m = OLD_NOTE.search(desc)
    if m:
        years.append((int(m.group(1)) if m.group(1) else 2000, 0.8, f"SoundCloud description: '{m.group(0)}'"))
    dur = (t.get("full_duration") or t.get("duration") or 0) / 1000
    if dur > MAX_TRACK_S or MIX.search(title):
        hard = f"SoundCloud: a mix / set, not a track ({round(dur)} s)"
    elif 0 < dur < MIN_TRACK_S:
        hard = f"SoundCloud: too short ({round(dur)} s)"
    if (t.get("policy") or "") == "BLOCK" or t.get("streamable") is False:
        hard = hard or "SoundCloud: not playable here"
    if INSTR.search(f"{title} {tags}"):
        vocal.append((-0.6, "SoundCloud: 'instrumental' in title / tags"))
    v = VOCAL.search(f"{title} {tags}")
    if v:
        vocal.append((+0.6, f"SoundCloud: '{v.group(0)}' in title / tags"))
    if re.search(r"hip.?hop|rap|r&b|pop|singer|soul|country|indie|folk|rock", t.get("genre") or "", re.I):
        vocal.append((+0.35, f"SoundCloud genre '{t.get('genre')}' is usually sung"))
    return {"id": f"sc:{t['id']}", "title": title, "artists": arts, "duration_s": dur,
            "url": t.get("permalink_url") or "", "years": years, "vocal": vocal, "hard_out": hard,
            "platform": "soundcloud", "tags": tags[:200]}
