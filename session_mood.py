"""Read the listener's current direction from recent audible choices in this profile."""
import json
import math
from statistics import median

import numpy as np

import diversity
import intro
import jev_mood


def recent(con):
    """Old clients lack a measured reaction. Their explicit likes and completions still count."""
    cols = {r[1] for r in con.execute('pragma table_info(plays)')}
    if not {'at', 'reward', 'dwell_s', 'title', 'artists', 'queue_id'} <= cols:
        return []
    measured = 'reaction_ms' if 'reaction_ms' in cols else 'null'
    rows = con.execute(f"""select id,videoId,title,artists,outcome,ms,queue_id,reward,
        max(0,unixepoch('now')-unixepoch(at)) from (
            select id,videoId,title,artists,outcome,{measured} as ms,queue_id,reward,at from plays
            order by id desc limit 32)
        where at>=datetime('now','-20 minutes') and videoId is not null
        and (outcome in ('done','end','like') or (outcome in ('alt_x','early') and ms >= 120))
        order by id desc limit 8""").fetchall()
    delays, evidence = [], []
    for revision, vid, title, artists, outcome, ms, queue_id, reward, age in reversed(rows):
        if outcome in ('like', 'done', 'end'):
            signal = max(-1., min(1., reward)) if reward is not None else 1.
        else:
            # Compare to the same listener's recent short skips. A tiny timing
            # difference alone cannot turn an ordinary skip into a positive vote.
            signal = -.45
            if ms >= 15000:
                signal = .45
            elif len(delays) >= 2:
                base = median(delays[-4:])
                difference = ms - base
                if abs(difference) >= max(120, base * .2):
                    signal = max(-.8, min(.42, -.32 + .75 * difference / max(350, base)))
            if ms < 15000:
                delays.append(ms)
        track = dict(videoId=vid, title=title or '', artists=artists or '', revision=revision,
                     queue_id=queue_id, reaction_ms=ms)
        evidence.append((track, signal * .5 ** (age / 300.)))
    return evidence


def adjustments(con, tracks, evidence=None):
    """Bounded local read, including on a read-only connection to a guest's database."""
    evidence = recent(con) if evidence is None else evidence
    if not tracks or not evidence:
        return {}
    ids = {t['videoId'] for t in tracks} | {t['videoId'] for t, _ in evidence}
    axes = jev_mood.profiles(con, ids)
    families = {t['videoId']: diversity.families(diversity._text(t)) for t in [*tracks, *(a for a, _ in evidence)]}
    openings, heard = {}, {}
    if con.execute("select 1 from sqlite_master where name='intro_exposure'").fetchone():
        rows = con.execute("""select t.videoId,s.features from intro_track t join intro_signature s using(audio_key)
            where s.version=? and t.videoId in (select value from json_each(?))""", (intro.VERSION, json.dumps(list(ids))))
        openings = {vid: intro._features(blob) for vid, blob in rows}
        jobs = [a['queue_id'] for a, _ in evidence if a['queue_id'] is not None]
        if jobs:
            heard = {qid: ms for qid, ms in con.execute("""select queue_id,heard_ms from intro_exposure
                where queue_id in (select value from json_each(?)) and offset_ms=0""", (json.dumps(jobs),))}
    result = {}
    for t in tracks:
        vid = t['videoId']
        total = 0.
        for age, (anchor, signal) in enumerate(reversed(evidence)):
            other = anchor['videoId']
            cues = []
            if families[vid] and families[other]:
                cues.append(len(families[vid] & families[other]) / len(families[vid] | families[other]))
            for axis, (label, confidence) in axes.get(other, {}).items():
                if actual := axes.get(vid, {}).get(axis):
                    cues.append(min(confidence, actual[1]) if actual[0] == label else 0.)
            if other in openings and vid in openings and anchor['queue_id'] in heard:
                ms = heard[anchor['queue_id']]
                if anchor['reaction_ms'] is not None:
                    ms = min(ms, anchor['reaction_ms'])
                windows = [i for i, seconds in enumerate(intro.PREFIXES) if seconds * 1000 <= ms]
                if windows:
                    i = windows[-1]
                    distance = float(np.abs(openings[vid][i] - openings[other][i]).mean())
                    cues.append(max(0., 1. - distance / .28))
            if not cues:
                a, b = diversity._a0(t), diversity._a0(anchor)
                if a and b:
                    cues.append(float(a == b))
            if cues:
                total += (.48 ** age) * signal * sum(cues) / len(cues)
        result[vid] = {'score': round(.40 * math.tanh(total * 1.6), 6), 'revision': evidence[-1][0]['revision']}
    return result
