"""Track/source provenance; existing liked.videoId remains the like relation.

All transactions and connection locking belong to the caller. No commits,
network requests, or inferred metadata are performed here.
"""
import hashlib
import json
import re

import catalog


def ensure(con):
    con.execute("""create table if not exists sources(
        source_id text primary key, platform text not null, kind text not null,
        key text not null, title text, unique(platform,kind,key))""")
    con.execute("""create table if not exists track_sources(
        videoId text not null references tracks(videoId),
        source_id text not null references sources(source_id),
        primary key(videoId,source_id))""")
    con.execute("create index if not exists track_sources_by_source on track_sources(source_id,videoId)")


def account_evidence(con):
    """Bound preference evidence from imported personal collections, per distinct track."""
    has_legacy = con.execute("select 1 from sqlite_master where type='table' and name='sources'").fetchone()
    rows = catalog.account_evidence(con)
    refreshed = {(platform, kind, identifier) for platform, kind, identifier, *_ in rows}
    evidence = {}
    if has_legacy:
        for platform, kind, key, vid, artists in con.execute("""select s.platform,s.kind,substr(s.key,9),t.videoId,t.artists
            from sources s join track_sources ts using(source_id) join tracks t on t.videoId=ts.videoId
            where s.key glob 'account:*' and s.kind in ('liked','saved','playlist','playlists','history')"""):
            kind = 'playlist' if kind == 'playlists' else kind
            if (platform, kind, key if kind == 'playlist' else 'me') not in refreshed:
                evidence.setdefault(vid, []).append((kind, artists))
    for _, kind, _, vid, artists in rows:
        if vid:
            evidence.setdefault(vid, []).append((kind, artists))
    strength = {'liked': 1., 'saved': .85, 'playlist': .4, 'history': .2}
    return [(vid, next((artists for _, artists in entries if artists), ''), max(strength[kind] for kind, _ in entries))
            for vid, entries in evidence.items()]


def register(con, platform, kind, key, title=None):
    """Register an exact source identity; return its stable SHA256 ID."""
    if not all(isinstance(x, str) and x for x in (platform, kind, key)):
        raise ValueError("platform, kind and key must be nonempty strings")
    ensure(con)
    return _register(con, platform, kind, key, title)


def _register(con, platform, kind, key, title):
    """register() without the checks; a known source with the same title writes nothing."""
    raw = json.dumps([platform, kind, key], ensure_ascii=False, separators=(",", ":"))
    sid = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    con.execute("insert or ignore into sources(source_id,platform,kind,key,title) values(?,?,?,?,?)",
                (sid, platform, kind, key, title))
    if title is not None:
        con.execute("update sources set title=? where source_id=? and title is not ?", (title, sid, title))
    return sid


def link(con, video_id, source_id):
    """Add provenance, preserving all earlier edges. Reject dangling IDs."""
    ensure(con)
    _link(con, video_id, source_id)


def _link(con, video_id, source_id):
    if not con.execute("select 1 from tracks where videoId=?", (video_id,)).fetchone():
        raise ValueError("unknown track")
    if not con.execute("select 1 from sources where source_id=?", (source_id,)).fetchone():
        raise ValueError("unknown source")
    con.execute("insert or ignore into track_sources(videoId,source_id) values(?,?)", (video_id, source_id))


def sources_for(con, video_id):
    """Canonical source identities for one track, without legacy lookups."""
    ensure(con)
    rows = con.execute("""select s.source_id,s.platform,s.kind,s.key,s.title
        from sources s join track_sources ts on ts.source_id=s.source_id
        where ts.videoId=? order by s.platform,s.kind,s.key""", (video_id,)).fetchall()
    return [dict(id=sid, source_id=sid, source=title or key, title=title or key,
                 platform=platform, kind=kind, key=key)
            for sid, platform, kind, key, title in rows]


def backfill(con):
    """Preserve legacy labels, then extract only explicit platform search queries.

    Original pool rows and likes are never changed. Legacy labels always retain
    their own historical edge, even when a precise query can also be recovered.
    Tracks absent from the catalog get only the recorded title and artists.

    It runs on every worker start, before the server answers (#89), so it walks
    only the pool rows whose current label has no historical edge yet: new rows,
    and rows whose label a migration rewrote. Both edges of a row are written
    together, so a row with its historical edge already has its search edge.
    A pool that is already linked costs a few statements and writes nothing.
    So a change to the query pattern below needs a one-off relink of every
    labelled row: rows linked before it would never get their new search edge.
    """
    ensure(con)
    for table in ("pool", "liked"):
        con.execute(f"""insert or ignore into tracks(videoId,title,artists)
            select videoId,title,artists from {table} where videoId is not null and videoId<>''""")
    # The platform of a historical source follows from its key, so kind and key identify it.
    for vid, label in con.execute("""select p.videoId,p.source from pool p
            where p.videoId is not null and p.videoId<>'' and p.source is not null and p.source<>''
            and not exists (select 1 from track_sources ts join sources s on s.source_id=ts.source_id
                            where ts.videoId=p.videoId and s.kind='historical' and s.key=p.source)""").fetchall():
        match = re.match(r"^(spotify|soundcloud):", label)
        platform = match.group(1) if match else "unknown"
        historical = _register(con, platform, "historical", label, label)
        _link(con, vid, historical)
        # Only quoted query syntax written by platform_search is recoverable.
        query = re.match(r"^(spotify|soundcloud):\s*«([^»]+)»(?:\s*\[[^\]]*\])?\s*$", label)
        if query:
            sid = _register(con, platform, "search", query.group(2), query.group(2))
            _link(con, vid, sid)


def report(con, ready_ids=()):
    """Return real track/source counts; ready_ids must name complete local files.

    found counts linked catalog tracks, not upstream search totals. played and
    skip_events count listening events; liked/skipped count distinct tracks.
    """
    ensure(con)
    ready = set(ready_ids)
    ready_counts = {}
    if ready:
        for vid, sid in con.execute("select videoId,source_id from track_sources"):
            if vid in ready:
                ready_counts[sid] = ready_counts.get(sid, 0) + 1
    rows = con.execute("""
        select s.source_id,s.platform,s.kind,s.key,s.title,
          count(ts.videoId),
          sum(case when p.videoId is not null then 1 else 0 end),
          sum(case when l.videoId is not null then 1 else 0 end),
          sum(case when d.videoId is not null then 1 else 0 end),
          coalesce(sum(h.played),0),coalesce(sum(h.done),0),
          coalesce(sum(h.skip_events),0),coalesce(sum(h.listened),0)
        from sources s left join track_sources ts on ts.source_id=s.source_id
        left join pool p on p.videoId=ts.videoId
        left join liked l on l.videoId=ts.videoId
        left join (select distinct videoId from disliked) d on d.videoId=ts.videoId
        left join (
          select videoId,count(*) played,
            sum(case when outcome='done' then 1 else 0 end) done,
            sum(case when outcome in ('alt_x','early','skip') then 1 else 0 end) skip_events,
            sum(case when length_s>0 and heard_s>0 then min(1.0,1.0*heard_s/length_s) else 0 end) listened
          from plays group by videoId
        ) h on h.videoId=ts.videoId
        group by s.source_id order by s.platform,s.kind,s.key
    """).fetchall()
    out = []
    for sid, platform, kind, key, title, found, pool, liked, skipped, played, done, skips, listened in rows:
        out.append(dict(id=sid, source_id=sid, source=title or key, platform=platform,
                        kind=kind, key=key, found=found, pool=pool, passed=pool,
                        ready=ready_counts.get(sid, 0), liked=liked, skipped=skipped,
                        played=played, done=done, skip_events=skips, listened=listened))
    return out


def kind_totals(con):
    """report()'s liked, skipped, played, done and skip_events summed per (platform, kind), in one query.

    The source choice needs only these totals, so it skips the per-source rows,
    the pool and ready counts and the listened shares. pool is not joined:
    videoId is its primary key, so it never changed these counts.
    """
    ensure(con)
    rows = con.execute("""
        select s.platform,s.kind,
          sum(case when l.videoId is not null then 1 else 0 end),
          sum(case when d.videoId is not null then 1 else 0 end),
          coalesce(sum(h.played),0),coalesce(sum(h.done),0),coalesce(sum(h.skip_events),0)
        from sources s left join track_sources ts on ts.source_id=s.source_id
        left join liked l on l.videoId=ts.videoId
        left join (select distinct videoId from disliked) d on d.videoId=ts.videoId
        left join (
          select videoId,count(*) played,
            sum(case when outcome='done' then 1 else 0 end) done,
            sum(case when outcome in ('alt_x','early','skip') then 1 else 0 end) skip_events
          from plays group by videoId
        ) h on h.videoId=ts.videoId
        group by s.platform,s.kind
    """)
    return {(platform, kind): dict(liked=liked, skipped=skipped, played=played, done=done, skip_events=skips)
            for platform, kind, liked, skipped, played, done, skips in rows}

