#!/usr/bin/env python3
"""Export the listening history the bench needs from the player's database (read-only).

Usage (on the listener's PC, from the repository root):
    python3 experiments/2026-12-recommendations/bench/export_dataset.py cache/music.sqlite cache/rec-lab/dataset.json

The output is private listening data: keep it under cache/ (git-ignored), never commit it.
`immutable=1` lets it read the live WAL database without taking locks; if a read hits a page that is
being written ("database disk image is malformed"), run it again.
"""
import json
import sqlite3
import sys


def main(db, out):
    c = sqlite3.connect(f"file:{db}?immutable=1", uri=True)
    c.row_factory = sqlite3.Row
    q = lambda sql, args=(): [dict(r) for r in c.execute(sql, args)]
    plays = q("select * from plays order by id")
    vids = sorted({p["videoId"] for p in plays})

    def per(sql):
        out = {}
        for v in vids:
            r = c.execute(sql, (v,)).fetchone()
            if r:
                out[v] = dict(r)
        return out

    data = dict(
        plays=plays,
        jev=per("select mood,confidence,energy,energy_confidence from jev_mood where videoId=?"),
        pool=per("select source, src_pl from pool where videoId=?"),
        tracks=per("select title,artists,voice_active,verdict from tracks where videoId=?"),
        intro=per("select s.features, s.version from intro_track t join intro_signature s using(audio_key) "
                  "where t.videoId=?"),
        local_audio=per("select path from local_audio where videoId=?"),
        volume=q("select * from volume_changes"),
        bet=q("select * from bet_forecast"),
    )
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, default=str)
    print({k: len(v) for k, v in data.items()})


if __name__ == "__main__":
    main(*sys.argv[1:3])
