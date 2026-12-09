"""Music metadata with provider identities and evidence for each relationship."""

import hashlib
import json
import re
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


_SECRET = re.compile(r"authorization|token|cookie|secret|password|signature|cipher|credential|session|headers|tracking|datadome")
_OMIT = {"auth", "email", "phone", "phonenumber", "ipaddress", "clientid", "formats", "streaming", "streamingdata",
         "transcodings", "playurl", "downloadurl", "streamurl", "previewurl", "playableurl"}
_LINK = re.compile(r"""https?://[^\s<>"']+""")


def _public_link(match):
    try:
        url = urlsplit(match.group())
        if not url.hostname:
            return ""
        query = [(k, v) for k, v in parse_qsl(url.query) if k in ("v", "list")] if (
            url.hostname == "youtube.com" or url.hostname.endswith(".youtube.com")) else []
        return urlunsplit((url.scheme, url.hostname, url.path, urlencode(query), ""))
    except ValueError:
        return ""


def public_metadata(value):
    """Keep provider music fields, excluding credentials and ephemeral media URLs."""
    if isinstance(value, dict):
        return {k: public_metadata(v) for k, v in value.items()
                if (key := re.sub(r"[^a-z0-9]", "", k.lower())) not in _OMIT and not _SECRET.search(key)}
    if isinstance(value, list):
        return [public_metadata(item) for item in value]
    if isinstance(value, str):
        return _LINK.sub(_public_link, value)
    return value


def ensure(con):
    statements = (
        """create table if not exists catalog_entity(
            id integer primary key, platform text not null, kind text not null, external_id text not null,
            title text, unique(platform,kind,external_id))""",
        """create table if not exists catalog_observation(
            id integer primary key, entity_id integer not null references catalog_entity(id),
            source text not null, digest text not null, metadata_json text not null check(json_valid(metadata_json)),
            first_seen real not null, last_seen real not null, unique(entity_id,source,digest))""",
        """create table if not exists catalog_relation(
            observation_id integer not null references catalog_observation(id),
            relation text not null, target_id integer not null references catalog_entity(id),
            position integer not null default -1, metadata_json text not null check(json_valid(metadata_json)),
            primary key(observation_id,relation,target_id,position)) without rowid""",
        """create table if not exists catalog_refresh(
            platform text not null, resource text not null, status text not null, items integer not null,
            checked_at real not null, retry_at real, primary key(platform,resource)) without rowid""",
        """create index if not exists catalog_relation_target on catalog_relation(target_id,relation)""",
        """create index if not exists catalog_observation_latest on catalog_observation(entity_id,source,last_seen desc)""",
        """create view if not exists catalog_latest as select o.* from catalog_observation o
            where o.id=(select n.id from catalog_observation n where n.entity_id=o.entity_id and n.source=o.source
                        order by n.last_seen desc,n.id desc limit 1)""",
    )
    for statement in statements:
        con.execute(statement)


def _json(value):
    return json.dumps(public_metadata(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def entity(con, platform, kind, external_id, title=None):
    if not external_id or not platform or not kind:
        raise ValueError("a provider identity is required")
    external_id = str(external_id)
    con.execute("""insert into catalog_entity(platform,kind,external_id,title) values(?,?,?,?)
        on conflict(platform,kind,external_id) do update set
        title=coalesce(nullif(catalog_entity.title,''),excluded.title)""", (platform, kind, external_id, title))
    return con.execute("select id from catalog_entity where platform=? and kind=? and external_id=?",
                       (platform, kind, external_id)).fetchone()[0]


def observe(con, subject, source, metadata, now=None):
    now = time.time() if now is None else now
    payload = _json(metadata)
    digest = hashlib.sha256(payload.encode()).hexdigest()
    con.execute("""insert into catalog_observation(entity_id,source,digest,metadata_json,first_seen,last_seen)
        values(?,?,?,?,?,?) on conflict(entity_id,source,digest) do update set
        first_seen=min(first_seen,excluded.first_seen),last_seen=max(last_seen,excluded.last_seen)""",
                (subject, source, digest, payload, now, now))
    return con.execute("select id from catalog_observation where entity_id=? and source=? and digest=?",
                       (subject, source, digest)).fetchone()[0]


def relate(con, observation, relation, target, position=-1, metadata=None):
    con.execute("""insert or ignore into catalog_relation(observation_id,relation,target_id,position,metadata_json)
                   values(?,?,?,?,?)""", (observation, relation, target, position, _json(metadata or {})))


def player_identity(value):
    prefixes = {"sp": "spotify", "sc": "soundcloud", "tt": "tiktok"}
    head, separator, tail = str(value or "").partition(":")
    return (prefixes.get(head, "local"), tail) if separator else ("youtube", head)


def recording_metadata(con, vid):
    """Read coherent provider credits; never promote an uploader to an artist.

    Missing facts stay unknown. Release years come from release metadata, not
    upload timestamps. This is provider evidence, not independent verification.
    """
    if not con.execute("select 1 from sqlite_master where name='catalog_observation'").fetchone():
        return None
    platform, identifier = player_identity(vid)
    row = con.execute('''select o.id,o.source,o.metadata_json,e.title from catalog_entity e
        join catalog_observation o on o.entity_id=e.id
        where e.platform=? and e.kind='track' and e.external_id=? and exists(
            select 1 from catalog_relation r where r.observation_id=o.id and r.relation='credited_artist')
        order by o.last_seen desc,o.id desc limit 1''', (platform, identifier)).fetchone()
    if not row:
        return None
    observation, source, payload, fallback = row
    data = json.loads(payload)
    artists = [name for (name,) in con.execute('''select e.title from catalog_relation r
        join catalog_entity e on e.id=r.target_id where r.observation_id=? and r.relation='credited_artist'
        order by r.position,e.id''', (observation,)) if name]
    title = data.get('name') or data.get('title') or fallback
    if not title or not artists:
        return None
    release = con.execute('''select e.id,e.title from catalog_relation r join catalog_entity e on e.id=r.target_id
        where r.observation_id=? and r.relation='released_on' order by r.position,e.id limit 1''',
                          (observation,)).fetchone()
    year = None
    release_observation = None
    if release:
        # A later minimal album stub must not erase a year from a full release page.
        for observation_id, payload in con.execute('select id,metadata_json from catalog_observation where entity_id=? '
                                                   'order by last_seen desc,id desc', (release[0],)):
            metadata = json.loads(payload)
            value = str(metadata.get('release_date') or metadata.get('year') or '')
            match = re.fullmatch(r'((?:19|20)\d{2})(?:-\d{2}(?:-\d{2})?)?', value)
            if match:
                year = int(match[1])
                release_observation = observation_id
                break
    return dict(title=title, artists=artists, album=release[1] if release else None,
                release_year=year, platform=platform, source=source, observation_id=observation,
                release_observation_id=release_observation,
                status='provider_credited')


def account_evidence(con):
    """Return successful current collection versions, including verified empty collections."""
    if not con.execute("select 1 from sqlite_master where type='table' and name='catalog_observation'").fetchone():
        return []
    rows = con.execute("""select collection.platform,collection.kind,collection.external_id,
        track.external_id,(select artist.title from catalog_observation o
            join catalog_relation credit on credit.observation_id=o.id
            join catalog_entity artist on artist.id=credit.target_id
            where o.entity_id=track.id and credit.relation='credited_artist' and artist.title <> ''
            order by o.last_seen desc,credit.position limit 1)
        from catalog_entity collection join catalog_observation latest on latest.id=(
            select o.id from catalog_observation o where o.entity_id=collection.id
            and o.source='api:' || collection.kind order by o.last_seen desc,o.id desc limit 1)
        left join catalog_relation member on member.observation_id=latest.id and member.relation in ('contains','played')
        left join catalog_entity track on track.id=member.target_id and track.kind='track'
        where collection.kind in ('liked','saved','playlist','history')""")
    prefixes = {'spotify': 'sp:', 'soundcloud': 'sc:', 'tiktok': 'tt:'}
    return [(platform, kind, collection, (prefixes.get(platform, '') + track) if track else None, artists)
            for platform, kind, collection, track, artists in rows]


_ARTWORK_HOSTS = {
    "youtube": {"i.ytimg.com", "yt3.googleusercontent.com", "lh3.googleusercontent.com", "yt3.ggpht.com"},
    "spotify": {"i.scdn.co"},
    "soundcloud": {"i1.sndcdn.com"},
}


def _artwork_observations(con, subject):
    rows = con.execute("""select metadata_json from catalog_observation where entity_id=? and
        (json_type(metadata_json,'$.album.images')='array' or json_type(metadata_json,'$.images')='array'
         or json_type(metadata_json,'$.thumbnails')='array' or json_type(metadata_json,'$.artwork_url')='text'
         or json_type(metadata_json,'$.user.avatar_url')='text' or json_type(metadata_json,'$.avatar_url')='text')
        order by last_seen desc, id desc""", (subject,))
    return (json.loads(payload) for (payload,) in rows)


def _best_artwork(images, fallback, hosts):
    images = [item for item in images if isinstance(item, dict)] if isinstance(images, list) else []
    images.sort(key=lambda item: item["width"] if isinstance(item.get("width"), (int, float)) else 0, reverse=True)
    for value in [item.get("url") for item in images] + [fallback]:
        if not isinstance(value, str):
            continue
        try:
            url = urlsplit(value)
            if url.scheme == "https" and url.netloc in hosts and url.path.startswith("/") and not url.query and not url.fragment:
                return value
        except ValueError:
            continue
    return None


def _artwork_key(value):
    url = urlsplit(value)
    if url.hostname == "i.ytimg.com":
        return url.netloc, "/".join(url.path.split("/")[:3])
    if url.hostname.endswith("googleusercontent.com"):
        return url.netloc, url.path.partition("=")[0]
    return url.netloc, url.path


def artwork_urls(con, video_ids):
    """Select distinct artwork and credited artist images from stored observations."""
    if not con.execute("select 1 from sqlite_master where name='catalog_observation'").fetchone():
        return {}
    found = {}
    for video_id in dict.fromkeys(video_ids):
        platform, identity = player_identity(video_id)
        hosts = _ARTWORK_HOSTS.get(platform)
        if not hosts:
            continue
        row = con.execute("select id from catalog_entity where platform=? and kind='track' and external_id=?",
                          (platform, identity)).fetchone()
        if not row:
            continue
        subject = row[0]
        cover = thumbnail = uploader = None
        for data in _artwork_observations(con, subject):
            album = data.get("album")
            user = data.get("user")
            cover = cover or _best_artwork(album.get("images") if isinstance(album, dict) else None,
                                           data.get("artwork_url"), hosts)
            thumbnail = thumbnail or _best_artwork(data.get("thumbnails"), None, hosts)
            uploader = uploader or _best_artwork(None, user.get("avatar_url") if isinstance(user, dict) else None, hosts)
            if cover and thumbnail and uploader:
                break
        selected = {}
        for value in (cover, thumbnail, uploader):
            if value:
                selected.setdefault(_artwork_key(value), value)
        if len(selected) < 3:
            related = con.execute("""select distinct r.target_id from catalog_relation r
                join catalog_observation o on o.id=r.observation_id where o.entity_id=?
                and r.relation in ('released_on','credited_artist','uploaded_by')
                order by case r.relation when 'released_on' then 0 else 1 end, r.target_id limit 6""", (subject,))
            for (target,) in related:
                for data in _artwork_observations(con, target):
                    image = _best_artwork(data.get("images") or data.get("thumbnails"), data.get("avatar_url"), hosts)
                    if image:
                        selected.setdefault(_artwork_key(image), image)
                        break
                if len(selected) == 3:
                    break
        if selected:
            found[video_id] = list(selected.values())
    return found


def _provider_id(platform, kind, row):
    if platform == "youtube":
        keys = {"track": ("videoId", "id"), "artist": ("id", "channelId", "browseId"),
                "release": ("id", "browseId"), "playlist": ("playlistId", "id")}
        return next((row.get(key) for key in keys[kind] if row.get(key)), None)
    return row.get("id") or (row.get("music_id") if platform == "tiktok" else None)


def capture_track(con, platform, row, source):
    """Capture one provider track and its credited artists, release and exact provider links."""
    if not isinstance(row, dict) or row.get("is_local") or (platform == "spotify" and row.get("type") not in (None, "track")):
        return None
    external_id = _provider_id(platform, "track", row)
    if not external_id:
        return None
    external_id = str(external_id)
    if external_id.partition(":")[0] in ("sp", "sc", "tt"):
        _, external_id = player_identity(external_id)
    subject = entity(con, platform, "track", external_id, row.get("title") or row.get("name"))
    observation = observe(con, subject, source, row)
    for codes in (row.get("external_ids"), row.get("publisher_metadata"), row):
        if isinstance(codes, dict) and isinstance(codes.get("isrc"), str):
            code = codes["isrc"].replace("-", "").strip().upper()
            if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}\d{7}", code):
                relate(con, observation, "has_isrc", entity(con, "isrc", "recording", code))
    credits = row.get("artists")
    if isinstance(credits, list):
        for position, credit in enumerate(credits):
            if isinstance(credit, dict) and (artist_id := _provider_id(platform, "artist", credit)):
                artist = entity(con, platform, "artist", artist_id, credit.get("name"))
                observe(con, artist, source + ":credit", credit)
                relate(con, observation, "credited_artist", artist, position)
    album = row.get("album")
    if isinstance(album, dict) and (album_id := _provider_id(platform, "release", album)):
        release = entity(con, platform, "release", album_id, album.get("name") or album.get("title"))
        release_obs = observe(con, release, source + ":release", album)
        relate(con, observation, "released_on", release)
        for pos, credit in enumerate(album.get("artists") or []):
            if isinstance(credit, dict) and (artist_id := _provider_id(platform, "artist", credit)):
                artist = entity(con, platform, "artist", artist_id, credit.get("name"))
                observe(con, artist, source + ":release-credit", credit)
                relate(con, release_obs, "credited_artist", artist, pos)
    uploader = row.get("user")
    if platform == "soundcloud" and isinstance(uploader, dict) and uploader.get("id"):
        artist = entity(con, platform, "account", uploader["id"], uploader.get("username"))
        observe(con, artist, source + ":uploader", uploader)
        relate(con, observation, "uploaded_by", artist)
    original = row.get("linked_from")
    if platform == "spotify" and isinstance(original, dict) and original.get("id"):
        other = entity(con, platform, "track", original["id"])
        observe(con, other, source + ":relink", original)
        relate(con, observation, "provider_relink", other)
    if platform == "tiktok":
        video_id = row.get("source_video_id") or (row.get("source_video_url") or "").rsplit("/", 1)[-1]
        if re.fullmatch(r"\d+", video_id):
            target = entity(con, platform, "video", video_id)
            relate(con, observation, "found_in_video", target)
    return subject


def capture_youtube_detail(con, kind, external_id, data):
    """Keep release and artist pages already fetched by the player."""
    if not data:
        return
    ensure(con)
    source = "player:youtube-" + kind
    subject = entity(con, "youtube", kind, external_id, data.get("title") or data.get("name"))
    evidence = observe(con, subject, source, data)
    songs = data.get("tracks") if kind == "release" else (data.get("songs") or {}).get("results")
    for pos, song in enumerate(songs or []):
        track = capture_track(con, "youtube", song, source + ":track")
        if track:
            relate(con, evidence, "contains" if kind == "release" else "lists_song", track, pos)
    if kind == "artist":
        for section in ("albums", "singles"):
            for pos, row in enumerate((data.get(section) or {}).get("results") or []):
                if identifier := _provider_id("youtube", "release", row):
                    release = entity(con, "youtube", "release", identifier, row.get("title"))
                    observe(con, release, source + ":" + section, row)
                    relate(con, evidence, "lists_" + section, release, pos)


def capture_collection(con, platform, kind, external_id, title, source, rows, metadata=None):
    """Preserve item order, repeated plays and the time labels returned by the provider."""
    collection = entity(con, platform, kind, external_id, title)
    owner_id = None
    if isinstance((metadata or {}).get("owner"), dict):
        owner = metadata["owner"]
        if owner.get("id"):
            owner_id = entity(con, platform, "account", owner["id"], owner.get("display_name"))
            observe(con, owner_id, source + ":owner", owner)
    entries = []
    for position, wrapper in enumerate(rows):
        if not isinstance(wrapper, dict) or wrapper.get("is_local"):
            continue
        row = wrapper.get("track") or wrapper.get("item") or wrapper
        target = capture_track(con, platform, row, source + ":track")
        if target is None:
            continue
        context = {k: v for k, v in wrapper.items() if k not in ("track", "item")} if row is not wrapper else {
            k: row[k] for k in ("played_at", "last_played_at", "played", "added_at", "time") if k in row}
        entries.append((position, target, context))
    # Hash member identities and order. A changed playlist has a new observation.
    data = dict(metadata or {})
    data["catalog_members"] = entries
    observation = observe(con, collection, source, data)
    if owner_id is not None:
        relate(con, observation, "owned_by", owner_id)
    for position, target, context in entries:
        relate(con, observation, "played" if kind == "history" else "contains", target, position, context)
    return len(entries)


def capture_page(con, platform, tracks, source_id):
    if not tracks:
        return
    ensure(con)
    kind, key, title = con.execute("select kind,key,title from sources where source_id=?", (source_id,)).fetchone()
    source = entity(con, platform, "source", source_id, title)
    members = [target for track in tracks if (target := capture_track(con, platform, track, "discovery:" + kind))]
    evidence = observe(con, source, "discovery:page", {"kind": kind, "key": key, "members": members})
    for position, target in enumerate(members):
        relate(con, evidence, "offered", target, position)


def capture_library_entities(con, platform, kind, rows, source):
    count = 0
    for row in rows:
        if isinstance(row, dict) and (identifier := _provider_id(platform, kind, row)):
            subject = entity(con, platform, kind, identifier, row.get("title") or row.get("name") or row.get("artist"))
            observe(con, subject, source, row)
            count += 1
    return count


def backfill(con, private=None, now=None):
    """Project existing metadata into the catalog without writing the player tables."""
    now = time.time() if now is None else now
    ensure(con)
    known = {}
    cursor = con.execute("select * from tracks")
    columns = [col[0] for col in cursor.description]
    for row in cursor.fetchall():
        track = {key: value for key, value in zip(columns, row) if value is not None}
        vid = track["videoId"]
        platform, external_id = player_identity(vid)
        subject = entity(con, platform, "track", external_id, track.get("title"))
        known[vid] = subject
        observation = observe(con, subject, "player:tracks", track, now)
        if track.get("yt_twin") and track["yt_twin"] != vid:
            other = entity(con, "youtube", "track", track["yt_twin"])
            relate(con, observation, "youtube_reference", other)
        if track.get("album_id") and platform == "youtube":
            relate(con, observation, "released_on", entity(con, platform, "release", track["album_id"]))
        if track.get("artist_id") and platform == "youtube":
            relate(con, observation, "credited_artist", entity(con, platform, "artist", track["artist_id"]))
    for table, kind, id_column in (("albums", "release", "album_id"), ("artists", "artist", "artist_id"),
                                   ("tiktok_audio", "track", "music_id")):
        if not con.execute("select 1 from sqlite_master where type='table' and name=?", (table,)).fetchone():
            continue
        cursor = con.execute(f"select * from {table}")
        columns = [col[0] for col in cursor.description]
        for row in cursor.fetchall():
            data = {key: value for key, value in zip(columns, row) if value is not None}
            if not data.get(id_column):
                continue
            if table == "tiktok_audio":
                capture_track(con, "tiktok", data, "player:tiktok_audio")
            else:
                subject = entity(con, "youtube", kind, data[id_column], data.get("name"))
                observe(con, subject, "player:" + table, data, now)
    for sid, platform, kind, key, title in con.execute("select source_id,platform,kind,key,title from sources"):
        source_entity = entity(con, platform, "source", sid, title)
        rows = [vid for (vid,) in con.execute("select videoId from track_sources where source_id=? order by videoId", (sid,)) if vid in known]
        observation = observe(con, source_entity, "player:sources", {"kind": kind, "key": key, "track_ids": rows}, now)
        for vid in rows:
            relate(con, observation, "contains", known[vid])
    for kind, table in (("recorded_play", "plays"), ("rated_like", "liked"), ("rated_dislike", "disliked")):
        cursor = con.execute(f"select rowid as event_id,* from {table}")
        columns = [col[0] for col in cursor.description]
        for row in cursor.fetchall():
            event = dict(zip(columns, row))
            vid = event.get("videoId")
            if not vid:
                continue
            platform, external_id = player_identity(vid)
            track = entity(con, platform, "track", external_id, event.get("title"))
            ev = entity(con, "local", kind, event["event_id"])
            observation = observe(con, ev, "player:" + table, event, now)
            relate(con, observation, "track", track)
    for platform, sections in (private or {}).items():
        for kind, section in sections.items():
            if section["status"] not in ("ok", "cached_after_429"):
                continue
            rows = section["items"]
            if kind == "playlists":
                for item in rows:
                    if item["status"] == "ok":
                        capture_collection(con, platform, "playlist", item["id"], item["title"],
                                           "account:snapshot", item["items"])
            else:
                capture_collection(con, platform, kind, "me", kind, "account:snapshot", rows)


def counts(con):
    return {name: con.execute(f"select count(*) from catalog_{name}").fetchone()[0]
            for name in ("entity", "observation", "relation")}
