"""Deliver genuine listening signals; keep provider confirmation distinct from learning."""
import json
import re
import threading
from urllib.parse import parse_qs, urlparse

import local_audio
import music
import recording_identity
import platform_scope
import player_paths


def ensure(con):
    con.execute("""create table if not exists platform_feedback(
        event_key text not null, videoId text not null, platform text not null,
        remote_id text not null, status text not null, error text, at text,
        primary key(event_key,platform))""")


def targets(con, vid):
    """Exact known copies of one recording that may receive feedback (M50: shelved platforms never do). A soak copy
    (#617) has none: its plays and ratings come from a robot, and neither the history pings nor the ratings that go
    through here may reach the listener's accounts."""
    if player_paths.SOAK:
        return {}
    return {p: remote for p, remote in _targets(con, vid).items() if platform_scope.active(p)}


def _targets(con, vid):
    out = {}
    if vid.startswith('sp:'):
        out['spotify'] = vid[3:]
    elif vid.startswith('sc:'):
        out['soundcloud'] = vid[3:]
    elif vid.startswith('tt:'):
        out['tiktok'] = vid[3:]
    elif re.fullmatch(r'[A-Za-z0-9_-]{11}', vid):
        out['youtube'] = vid
    cols = {r[1] for r in con.execute('pragma table_info(tracks)')}
    if 'yt_twin' in cols:
        pair = con.execute("""select t.title,t.artists,t.yt_twin,y.title,y.artists,y.vtype
            from tracks t join tracks y on y.videoId=t.yt_twin where t.videoId=?""", (vid,)).fetchone()
        if pair:
            original = recording_identity.enrich(con, dict(videoId=vid, title=pair[0], artists=pair[1]))
            candidate = recording_identity.enrich(con, dict(videoId=pair[2], title=pair[3], videoType=pair[5],
                             artists=[{'name':a.strip()} for a in (pair[4] or '').split(',') if a.strip()]))
            if local_audio._exact_youtube(original, candidate):
                out['youtube'] = pair[2]
    row = con.execute('select source_url,path from local_audio where videoId=?', (vid,)).fetchone()
    if row and row[0]:
        url = urlparse(row[0])
        if url.hostname in ('music.youtube.com', 'www.youtube.com', 'youtube.com'):
            remote = (parse_qs(url.query).get('v') or [''])[0]
            if re.fullmatch(r'[A-Za-z0-9_-]{11}', remote):
                out['youtube'] = remote
        elif url.hostname in ('soundcloud.com', 'www.soundcloud.com') and row[1]:
            try:
                facts = json.loads(local_audio._safe_path(row[1]).with_name('source.json').read_text(encoding='utf-8'))
                remote = str(facts.get('id') or '')
                if remote.isdigit():
                    out['soundcloud'] = remote
            except (OSError, ValueError):
                pass
    if out.get('youtube') and 'yt_twin' in cols:
        yt = con.execute('select title,artists,vtype from tracks where videoId=?', (out['youtube'],)).fetchone()
        if yt:
            candidate = recording_identity.enrich(con, dict(videoId=out['youtube'], title=yt[0], videoType=yt[2],
                             artists=[{'name':a.strip()} for a in (yt[1] or '').split(',') if a.strip()]))
            for other, title, artists in con.execute("""select t.videoId,t.title,t.artists from tracks t
                left join liked l on l.videoId=t.videoId where t.yt_twin=?
                order by (l.videoId is not null) desc,t.videoId""", (out['youtube'],)):
                platform = 'spotify' if other.startswith('sp:') else 'soundcloud' if other.startswith('sc:') else None
                if platform and platform not in out and local_audio._exact_youtube(
                    recording_identity.enrich(con, dict(videoId=other, title=title, artists=artists)), candidate):
                    out[platform] = other[3:]
    return out


def listen(vid, queue_id=None):
    """Called after at least one second actually heard, once per FIFO occurrence."""
    con = music.db()
    try:
        with music._lock:
            ensure(con)
            local_audio.table(con)
            remote_targets = targets(con, vid)
            con.commit()
        key = 'q:' + str(queue_id) if queue_id is not None else 'track:' + vid
        for platform, remote in remote_targets.items():
            with music._lock:
                inserted = con.execute("insert or ignore into platform_feedback values(?,?,?,?,?,null,datetime('now'))",
                                       (key, vid, platform, remote, 'sending')).rowcount
                con.commit()
            if not inserted:
                continue
            status, error = 'unsupported', None
            sent = False
            try:
                if platform == 'youtube':
                    sent = music.report_play(remote)
                    history = music.api().get_history() if sent else []
                    confirmed = any(t.get('videoId') == remote for t in history)
                    status = 'confirmed' if confirmed else 'sent_unconfirmed' if sent else 'failed'
                elif platform == 'soundcloud':
                    import sc
                    sc.report_play(remote)
                    sent = True
                    confirmed = any(str(t.get('id')) == remote for t in sc.history(20))
                    status = 'confirmed' if confirmed else 'sent_unconfirmed'
                # Spotify exposes no writer for local listening history. Explicit
                # likes still use its supported library API in player.on_rate.
            except Exception as ex:
                status = 'sent_unconfirmed' if sent else 'failed'
                error = type(ex).__name__ + (':' + str(ex.code) if getattr(ex, 'code', None) else '')
            with music._lock:
                con.execute("update platform_feedback set status=?,error=?,at=datetime('now') where event_key=? and platform=?",
                            (status, error, key, platform))
                con.commit()
            music.log('feedback:', vid, platform, status, error or '')
    finally:
        con.close()


def submit(vid, queue_id=None):
    threading.Thread(target=listen, args=(vid, queue_id), name='music-feedback', daemon=True).start()


def for_track(con, vid):
    ensure(con)
    rows = con.execute("""select platform,status,error from platform_feedback where rowid in (
        select max(rowid) from platform_feedback where videoId=? group by platform) order by platform""", (vid,))
    return [dict(platform=p, status=s, error=e) for p, s, e in rows]
