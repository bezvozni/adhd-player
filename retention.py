# -*- coding: utf-8 -*-
"""Retention game (The owner 25.10): "идёт ожесточённая игра между потребителем и системой: потребитель листает через
Alt+X, а система отчаянно пытается его удержать" + "слушать продолжительность моей задержки на треке".

Score of one move = how long he really stayed on the track (dwell: seconds actually played; a seek forward with the
first Alt+X does not count as listening):
    reward = 2 * min(1, ln(1 + dwell/10) / ln(13)) - 1      0 s -> -1, 5 s -> -0.67, 30 s -> +0.12, 60 s -> +0.57,
                                                            2 min and more -> +1;  heard to the end -> +1;
    the second Alt+X (thrown away on purpose) caps it at -0.6; a first Alt+X (jumped forward) costs 0.2.
    M49 (The owner 2026-12-02): past 30% of the track actually heard, any negative score shrinks steeply
    (x ((1 - heard) / 0.7) ** 3: 50% -> x0.36, 70% -> x0.08); a song heard mostly through is never strongly penalised.
What the system learns from (table arm): every track is a set of "arms" — genre families (diversity.families),
platform, origin (search query / playlist), artist. Each arm keeps n and the sum of rewards of tracks that had it.
Its move (pick): for each ready candidate
    long run   Thompson sample of each arm's mean (prior 0, uncertainty 1/sqrt(n+1)) — unknown arms get tried;
    this game  the last moves of the session pull toward / push away from similar tracks
               (text embedding + families, newest counts most): a 3-second skip pushes hard away from its look-alikes;
    memory     look-alikes of every track he ever held long / dropped fast (k nearest by embedding);
    rank       the quality / taste order of the ready pool (a small tie-breaker).
After fast skips in a row it gets bolder (more exploration); after a long hold it stays close.
Since M69 the live player ranks by source instead: player.selection_mode() is 'source_only' unless
MUSIC_SELECTION_MODE names another mode (e.g. full), and in source_only pick() hands over to pick_by_source().
"""
import json
import math
import random
import threading

import numpy as np

import diversity
import bet_forecast
import intro
import source_graph
import jev_mood
import session_mood

_lock = threading.Lock()


PENALTY_FULL_UNTIL = 0.30  # M49: up to this share heard, a skip or dislike keeps its full negative weight
LATE_DISLIKE_FROM = 0.70   # M49: from this share heard, no dislike is sent to YouTube Music (weight is below 0.08)


def heard_fraction(dwell, dur):
    try:
        dwell, dur = float(dwell or 0), float(dur or 0)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, dwell / dur)) if dur > 0 else 0.0


def penalty_scale(dwell, dur):
    """1 up to 30% heard, then a steep cubic fall to 0 at the end of the track (M49)."""
    frac = heard_fraction(dwell, dur)
    if frac <= PENALTY_FULL_UNTIL:
        return 1.0
    return ((1 - frac) / (1 - PENALTY_FULL_UNTIL)) ** 3


def late_dislike(dwell, dur):
    """True when a dislike comes too late in the track to tell YouTube Music about it (M49)."""
    return heard_fraction(dwell, dur) >= LATE_DISLIKE_FROM


def reward(kind, dwell, dur, halfskip=False):
    if kind in ("end", "like") or (dur and dwell >= 0.8 * dur):
        return 1.0
    r = 2 * min(1.0, math.log(1 + max(dwell, 0) / 10) / math.log(13)) - 1
    if kind == "alt_x":
        r = min(r, -0.6)
    if halfskip:
        r -= 0.2
    if r < 0:
        r *= penalty_scale(dwell, dur)
    return max(-1.0, min(1.0, r))


def table(con):
    con.execute("create table if not exists arm(key text primary key, n integer default 0, sum_r real default 0, "
                "last text)")
    cols = [r[1] for r in con.execute("pragma table_info(plays)")]
    for c, t in (("dwell_s", "real"), ("reward", "real"), ("queue_id", "integer"),
                 ("bet_score", "real"), ("reaction_ms", "integer"), ("misskip", "real"),
                 ("played_json", "text")):
        if c not in cols:
            con.execute(f"alter table plays add column {c} {t}")
    con.execute("create index if not exists plays_queue_id on plays(queue_id)")
    bet_forecast.ensure(con)


def arms(t):
    src = t.get("source") or ""
    v = t.get("videoId") or ""
    out = {"fam:" + f for f in diversity.families(diversity._text(t))} or {"fam:?"}
    out.add("pf:" + ("spotify" if v.startswith("sp:") else "soundcloud" if v.startswith("sc:") else "tiktok" if v.startswith("tt:") else "youtube"))
    if src:
        out.add("org:" + diversity._origin(src)[:120])
    a0 = diversity._a0(t)
    if a0:
        out.add("art:" + a0)
    return out


def record(con, lock, t, kind, dwell, dur, halfskip=False, *, commit=True):
    """Return the outcome for calibration. Learn lasting preferences from affirmative listening."""
    r = reward(kind, dwell, dur, halfskip)
    if kind not in ('like', 'end'):
        return r
    with lock:
        table(con)
        con.executemany("insert into arm(key, n, sum_r, last) values(?, 1, ?, datetime('now')) on conflict(key) do "
                        "update set n=n+1, sum_r=sum_r+excluded.sum_r, last=datetime('now')",
                        [(k, r) for k in arms(t)])
        if commit:
            con.commit()
    return r


def _arm_stats(con, keys):
    keys = list(keys)
    out = {}
    for i in range(0, len(keys), 500):
        part = keys[i:i + 500]
        out.update({k: (n, s) for k, n, s in con.execute(
            "select key, n, sum_r from arm where key in (%s)" % ",".join("?" * len(part)), part)})
    return out


def _stored_vectors(con, ids, lock=None):
    """only fingerprints already made (the worker makes them for the pool); never from empty text"""
    out = {}
    with (lock or _lock):
        diversity.table(con)
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            out.update({v: np.frombuffer(b, dtype=np.float16).astype(np.float32) for v, b in con.execute(
                "select videoId, vec from temb where videoId in (%s)" % ",".join("?" * len(part)), part)})
    return out


def backfill(con, lock):
    """plays from before the game (25.10) get a reward from what was stored (heard seconds, outcome), and their
    tracks' arms learn from them once — so the system does not start from zero"""
    with lock:
        table(con)
        rows = con.execute("select p.rowid, p.videoId, coalesce(p.title,t.title), coalesce(p.artists,t.artists), "
                           "p.outcome, p.heard_s, p.length_s, po.source from plays p "
                           "left join tracks t on t.videoId=p.videoId left join pool po on po.videoId=p.videoId "
                           "where p.reward is null and p.outcome in ('alt_x','early','end','done')").fetchall()
    ups, arm_rows = [], []
    for rid, vid, title, arts, outcome, heard, length, src in rows:
        r = reward("end" if outcome == "done" else outcome, heard or 0, length or 0)
        ups.append((r, heard, rid))
        if outcome in ('done', 'end'):
            arm_rows += [(k, r) for k in arms({"videoId": vid, "title": title, "artists": arts, "source": src})]
    with lock:
        con.executemany("update plays set reward=?, dwell_s=? where rowid=?", ups)
        con.executemany("insert into arm(key, n, sum_r, last) values(?, 1, ?, datetime('now')) on conflict(key) do "
                        "update set n=n+1, sum_r=sum_r+excluded.sum_r", arm_rows)
        con.commit()
    return len(ups)


_GENERIC_SOURCES = {"", "youtube_recommendations"}


def _source_history(con):
    """Aggregate play reward history by source_id, (platform, kind), parent shelf, pool.source, and primary artist."""
    source_graph.ensure(con)
    if not con.execute("select 1 from sqlite_master where type='table' and name='plays'").fetchone():
        return 0.0, {}, {}, {}, {}, {}
    cols = {r[1] for r in con.execute("pragma table_info(plays)")}
    outcome_ok = "and coalesce(p.outcome, '') != 'unheard'" if "outcome" in cols else ""
    row = con.execute(f"select count(*), coalesce(sum(p.reward), 0.0) from plays p "
                      f"where p.reward is not null {outcome_ok}").fetchone()
    global_n, global_sum = int(row[0] or 0), float(row[1] or 0.0)
    prior = global_sum / global_n if global_n else 0.0

    by_source = {}
    by_kind = {}
    for sid, platform, kind, title, n, total in con.execute(f"""
        select ts.source_id, coalesce(s.platform, ''), coalesce(s.kind, ''), coalesce(s.title, s.key, ''),
               count(*), sum(p.reward)
        from plays p
        join track_sources ts on ts.videoId = p.videoId
        join sources s on s.source_id = ts.source_id
        where p.reward is not null {outcome_ok} and s.kind != 'historical'
        group by ts.source_id
    """):
        cnt, tot = int(n), float(total)
        by_source[sid] = (cnt, tot, kind, title or sid[:12])
        if kind:
            k = (platform, kind)
            prev = by_kind.get(k)
            by_kind[k] = (prev[0] + cnt, prev[1] + tot) if prev else (cnt, tot)

    by_parent = {}
    if con.execute("select 1 from sqlite_master where type='table' and name='recommendation_source_edges'").fetchone():
        for pid, ptitle, n, total in con.execute(f"""
            select e.parent_id, coalesce(ps.title, ps.key, ''), count(*), sum(p.reward)
            from plays p
            join track_sources ts on ts.videoId = p.videoId
            join recommendation_source_edges e on e.child_id = ts.source_id
            left join sources ps on ps.source_id = e.parent_id
            where p.reward is not null {outcome_ok}
            group by e.parent_id
        """):
            by_parent[pid] = (int(n), float(total), ptitle or pid[:12])

    by_artist = {}
    for artists, n, total in con.execute(f"""
        select p.artists, count(*), sum(p.reward)
        from plays p
        where p.reward is not null {outcome_ok} and p.artists is not null and p.artists != ''
        group by p.artists
    """):
        key = diversity._a0({"artists": artists})
        if not key:
            continue
        prev = by_artist.get(key)
        by_artist[key] = (prev[0] + int(n), prev[1] + float(total)) if prev else (int(n), float(total))

    by_pool = {}
    if con.execute("select 1 from sqlite_master where type='table' and name='pool'").fetchone():
        for src, n, total in con.execute(f"""
            select pl.source, count(*), sum(p.reward)
            from plays p
            join pool pl on pl.videoId = p.videoId
            where p.reward is not null {outcome_ok}
              and pl.source is not null and pl.source not in ('', 'youtube_recommendations')
            group by pl.source
        """):
            by_pool[src] = (int(n), float(total))
    return prior, by_source, by_kind, by_parent, by_artist, by_pool


def pick_by_source(con, cands, n, lock=None, top=400, exploration=1.0, sampling=False, **_):
    """M69 / M70: rank candidates purely by track provenance with hierarchical (platform, kind) and parent-shelf priors.

    Other scoring signals (jev_mood, temb/embeddings, intro, session_mood, bet_forecast) are
    deliberately disabled here so selection reflects where each platform guesses right vs wrong.
    """
    cands = [c for c in cands[:top]]
    if not cands:
        return []
    prior_strength = 3.0
    kind_prior_strength = 5.0
    parent_prior_strength = 4.0
    ids = [c["videoId"] for c in cands if c.get("videoId")]
    with (lock or _lock):
        prior, by_source, by_kind, by_parent, by_artist, by_pool = _source_history(con)
        cand_sources = {}
        parent_by_child = {}
        if ids:
            all_sids = set()
            for vid, sid, platform, kind, title in con.execute("""
                select ts.videoId, s.source_id, coalesce(s.platform, ''), coalesce(s.kind, ''), coalesce(s.title, s.key, '')
                from track_sources ts
                join sources s on s.source_id = ts.source_id
                where ts.videoId in (select value from json_each(?))
                  and s.kind != 'historical'
            """, (json.dumps(ids),)):
                cand_sources.setdefault(vid, []).append((sid, platform, kind, title or sid[:12]))
                all_sids.add(sid)
            if all_sids and by_parent:
                for child_id, parent_id in con.execute("""
                    select child_id, parent_id
                    from recommendation_source_edges
                    where child_id in (select value from json_each(?))
                """, (json.dumps(list(all_sids)),)):
                    if parent_id in by_parent:
                        parent_by_child.setdefault(child_id, []).append(parent_id)

    scored = []
    for rank, c in enumerate(cands):
        vid = c["videoId"]
        weighted, total_w, obs_n = 0.0, 0.0, 0
        best_reason = None
        best_prior_reason = None
        any_label = None
        for sid, platform, kind, title in cand_sources.get(vid, ()):
            any_label = any_label or title
            w = 2.0 if kind in ("playlist", "mix", "radio", "search", "shelf", "home", "recommendations", "top") else 1.2
            kind_entry = by_kind.get((platform, kind))
            if kind_entry:
                kn, kt = kind_entry
                kind_est = (kt + kind_prior_strength * prior) / (kn + kind_prior_strength)
            else:
                kn, kt, kind_est = 0, 0.0, prior

            parent_ids = parent_by_child.get(sid, ())
            if parent_ids:
                pn = sum(by_parent[pid][0] for pid in parent_ids)
                pt = sum(by_parent[pid][1] for pid in parent_ids)
                top_pid = max(parent_ids, key=lambda pid: by_parent[pid][0])
                parent_label = by_parent[top_pid][2]
                local_prior = (pt + parent_prior_strength * kind_est) / (pn + parent_prior_strength)
            else:
                pn, pt, parent_label, local_prior = 0, 0.0, "", kind_est

            entry = by_source.get(sid)
            if entry:
                cnt, total, _, label = entry
                obs_n += cnt
                est = (total + prior_strength * local_prior) / (cnt + prior_strength)
                conf = w * (cnt / (cnt + prior_strength))
                weighted += conf * est
                total_w += conf
                if best_reason is None or conf > best_reason[0]:
                    best_reason = (conf, label, total / cnt, cnt)
            elif pn >= 2 or kn >= 2:
                group_n = pn if pn >= 2 else kn
                group_mean = (pt / pn) if pn >= 2 else (kt / kn)
                group_label = parent_label if pn >= 2 else f"{platform}/{kind}".strip("/")
                conf = w * 0.35 * (group_n / (group_n + kind_prior_strength))
                weighted += conf * local_prior
                total_w += conf
                if best_prior_reason is None or conf > best_prior_reason[0]:
                    best_prior_reason = (conf, title, group_label, group_mean, group_n, local_prior)

        pool_src = (c.get("source") or "").strip()
        if pool_src and pool_src not in _GENERIC_SOURCES:
            any_label = any_label or pool_src
            entry = by_pool.get(pool_src)
            if entry:
                cnt, total = entry
                obs_n += cnt
                est = (total + prior_strength * prior) / (cnt + prior_strength)
                conf = 1.0 * (cnt / (cnt + prior_strength))
                weighted += conf * est
                total_w += conf
                if best_reason is None or conf > best_reason[0]:
                    best_reason = (conf, pool_src, total / cnt, cnt)
        artist = diversity._a0(c)
        if artist:
            any_label = any_label or (c.get("artists") or "").split(",")[0].strip()
            entry = by_artist.get(artist)
            if entry:
                cnt, total = entry
                obs_n += cnt
                est = (total + prior_strength * prior) / (cnt + prior_strength)
                conf = 1.5 * (cnt / (cnt + prior_strength))
                weighted += conf * est
                total_w += conf
                if best_reason is None or conf > best_reason[0]:
                    best_reason = (conf, (c.get("artists") or artist).split(",")[0].strip(), total / cnt, cnt)

        base = (weighted + 0.25 * prior) / (total_w + 0.25) if total_w > 0 else prior
        bonus = 0.0
        if sampling:
            bonus = random.gauss(0.0, 0.25 * exploration / math.sqrt(obs_n + 1))
        elif obs_n == 0:
            bonus = 0.08 * exploration
        score = base + bonus
        scored.append((score, rank, c, base, obs_n, best_reason, best_prior_reason, any_label))

    scored.sort(key=lambda item: (-item[0], item[1]))
    out = []
    for score, _, c, base, obs_n, best_reason, best_prior_reason, any_label in scored[:n]:
        c["bet_score"] = round(score, 6)
        comps = {"source": round(base, 6), "source_n": obs_n}
        if best_prior_reason:
            comps["source_prior"] = round(best_prior_reason[5], 6)
        c["bet_components"] = comps
        c["bet_contributions"] = {"source": round(score, 6)}
        for disabled in ("session_mood", "bet_mood", "bet_intro", "start_moment"):
            c.pop(disabled, None)
        if best_reason:
            _, label, mean, cnt = best_reason
            c["why_pick"] = f"по источникам {score:+.2f}: {label} ({mean:+.2f}, n={cnt})"
        elif best_prior_reason:
            _, title, group_label, group_mean, group_n, _ = best_prior_reason
            c["why_pick"] = f"по источникам {score:+.2f}: новый · {title} (приор {group_label} {group_mean:+.2f}, n={group_n})"
        elif any_label:
            c["why_pick"] = f"по источникам {score:+.2f}: новый источник · {any_label}"
        else:
            c["why_pick"] = f"по источникам {score:+.2f}: новый источник"
        out.append(c)
    return out


def pick(con, cands, n, lock=None, top=400, extra=None, exploration=1.0, sampling=True, trust=1.0, probe_moments=False, mode=None):
    """cands: ranked ready tracks (best first, with source). Returns the n moves most likely to hold him.
    extra = (track, reward): a move that has not happened yet — bets prepared in advance for "if he skips" /
    "if he stays", so Alt+X is answered at once from a ready bet (The owner 25.10: "не хотят ждать")."""
    if mode == "source_only":
        return pick_by_source(con, cands, n, lock=lock, top=top, exploration=exploration, sampling=sampling)
    cands = [c for c in cands[:top]]
    if not cands:
        return []
    with (lock or _lock):
        sess = session_mood.recent(con)
    mood_session = list(sess)
    if extra:
        sess.append(extra)
    # boldness: fast skips in a row -> explore more; a long hold -> stay close
    streak = 0
    for _, r in reversed(sess):
        if r < -0.3:
            streak += 1
        else:
            break
    explore = (0.35 + 0.25 * min(streak, 4)) * exploration
    for t in cands:
        t["_arms"] = arms(t)
    with (lock or _lock):
        table(con)
        keys = set().union(*(t["_arms"] for t in cands))
        st = _arm_stats(con, keys)
        corrections = bet_forecast.corrections(con, keys)
        hist = con.execute("select p.videoId, p.reward from plays p where p.reward is not null and p.outcome in ('like','done','end') "
                           "order by p.rowid desc limit 300").fetchall()
        account = source_graph.account_evidence(con)
        ids = [t['videoId'] for t in cands]
        intros = intro.scores(con, ids, probe=probe_moments)
        short_term = session_mood.adjustments(con, cands, mood_session)
        moods = jev_mood.score_adjustments(con, ids, mood_session)
    account_tracks = {vid: strength for vid, _, strength in account}
    account_artists = {}
    for _, artists, strength in account:
        artist = diversity._a0({'artists': artists})
        if artist:
            account_artists[artist] = max(account_artists.get(artist, 0), strength)
    sess_tr = [t for t, _ in sess]
    # Interactive source/queue choices read existing fingerprints; only the main
    # worker creates them. A control request must never load/encode a model.
    vec = diversity.vectors(con, cands + sess_tr, lock, create=False)
    hv = _stored_vectors(con, [v for v, _ in hist if v], lock)
    H = [(hv[v], r) for v, r in hist if v in hv]
    HM = np.stack([h for h, _ in H]) if H else None
    HR = np.array([r for _, r in H]) if H else None
    for t in sess_tr:
        t["_fam"] = diversity.families(diversity._text(t))
    scored = []
    for rank, c in enumerate(cands):
        # long run: Thompson sample over the arms this track has
        samples = []
        for k in c["_arms"]:
            n_, s_ = st.get(k, (0, 0.0))
            mean = s_ / (n_ + 2)
            samples.append(random.gauss(mean, explore / math.sqrt(n_ + 1)) if sampling else mean)
        longrun = sum(samples) / len(samples)
        # this game: similarity to the last moves, newest weighs most
        c["_fam"] = diversity.families(diversity._text(c))
        game, wsum = 0.0, 0.0
        for i, (t, r) in enumerate(reversed(sess)):
            w = 0.6 ** i
            sim = 1 - diversity._dist(c, t, vec.get(c["videoId"]), vec.get(t["videoId"]))
            game += w * r * sim
            wsum += w
        game = game / wsum if wsum else 0.0
        # memory: k nearest earlier plays by embedding
        mem = 0.0
        cv = vec.get(c["videoId"])
        if HM is not None and cv is not None:
            sims = HM @ cv
            idx = np.argsort(-sims)[:15]
            ws = np.clip(sims[idx], 0, None) ** 3
            if ws.sum() > 0:
                mem = float((ws * HR[idx]).sum() / ws.sum())
        prior = c.get("bet_prior", rank / len(cands))
        c["bet_prior"] = prior
        library = max(account_tracks.get(c['videoId'], 0),
                      .5 * account_artists.get(diversity._a0(c), 0))
        novelty = 0.0
        if trust < 1:
            style_arms = ["fam:" + family for family in c["_fam"]]
            if style_arms:
                novelty = sum(1 / math.sqrt(st.get(k, (0, 0))[0] + 1) for k in style_arms) / len(style_arms)
        contributions = {
            "experience": (0.25 + 0.15 * trust) * longrun,
            "game": (0.50 - 0.10 * trust) * game,
            "similarity": 0.15 * mem,
            "novelty": 0.05 * (1 - trust) * novelty,
            "prior": -0.10 * prior,
            "account": .08 * library,
        }
        if acoustic := intros.get(c["videoId"]):
            contributions["intro"] = acoustic[0]
        c.pop("session_mood", None)
        if state := short_term.get(c["videoId"]):
            c["session_mood"] = state
            contributions["session_mood"] = state["score"]
        c.pop("bet_mood", None)
        if (mood := moods.get(c["videoId"])):
            contributions["jev"] = mood[0]
            c["bet_mood"] = mood[1]
        correction = sum(corrections.get(key, 0.) for key in c["_arms"]) / len(c["_arms"])
        if correction:
            contributions["calibration"] = correction
        score = sum(contributions.values())
        scored.append((score, c, longrun, game, mem, library, contributions))
    scored.sort(key=lambda x: -x[0])
    out = []
    for score, c, lr, g, m, library, contributions in scored[:n]:
        c["bet_score"] = round(score, 6)
        c["bet_components"] = {"experience": round(lr, 6), "game": round(g, 6), "similarity": round(m, 6)}
        c["bet_contributions"] = {name: round(value, 6) for name, value in contributions.items()}
        _, c["bet_intro"], c["start_moment"] = intros.get(c["videoId"], (0, None, None))
        if library:
            c["bet_components"]["account"] = round(2 * library - 1, 6)
        top_arms = sorted(c["_arms"] & set(st), key=lambda k: -(st[k][1] / (st[k][0] + 2)))[:2]
        c["why_pick"] = (f"ставка на удержание {score:+.2f}: опыт {lr:+.2f}, эта игра {g:+.2f}, похожие {m:+.2f}"
                         + (f" · сильные стороны: {', '.join(a.split(':', 1)[1] for a in top_arms)}" if top_arms else "")
                         + (f" · рискую (пропусков подряд: {streak})" if sampling and streak >= 2 else ""))
        out.append(c)
    for c in cands:
        c.pop("_arms", None); c.pop("_fam", None)
    for t in sess_tr:
        t.pop("_fam", None)
    return out


HEALTH_N = 15          # moves compared: the last 15 against the 15 before
_alerted = [0.0]


def health(con, lock):
    """The owner 25.10: "если пропуски перестают улучшать выдачу — сигнализировать, что надо дорабатывать систему".
    Struggling = the last HEALTH_N moves hold him no better than the HEALTH_N before AND most of them are fast skips.
    Then a line goes to dev/INBOX.md (Claude reads it at the start of a music session), at most once per 2 hours."""
    with lock:
        table(con)
        rs = [r for (r,) in con.execute("select reward from plays where reward is not null order by rowid desc limit ?",
                                        (2 * HEALTH_N,))]
    if len(rs) < 2 * HEALTH_N:
        return {"state": "learning", "moves": len(rs)}
    last, prev = rs[:HEALTH_N], rs[HEALTH_N:]
    m1, m0 = sum(last) / HEALTH_N, sum(prev) / HEALTH_N
    fast = sum(1 for r in last if r <= -0.6) / HEALTH_N
    st = {"state": "ok", "recent": round(m1, 2), "before": round(m0, 2), "fast_skips": round(fast, 2)}
    if m1 <= m0 + 0.05 and fast >= 0.6:
        st["state"] = "struggling"
        import time, os
        if time.time() - _alerted[0] > 7200:
            _alerted[0] = time.time()
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dev", "INBOX.md")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"\n- {time.strftime('%Y-%m-%d %H:%M')} · **система (авто)**: пропуски перестали улучшать выдачу — "
                        f"последние {HEALTH_N} ходов в среднем {m1:+.2f} против {m0:+.2f} раньше, быстрых пропусков "
                        f"{round(fast * 100)}%. Надо дорабатывать подбор / источники.\n")
    return st
