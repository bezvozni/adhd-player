"""Build and refresh the music catalog with connected read-only integrations."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from threading import Event
import time
from urllib.parse import parse_qsl, urlsplit

import catalog
import music
import sc
import spotify


class PreparationPaused(Exception):
    """Bulk account pagination yielded to an opened player page."""


def connect():
    con = sqlite3.connect(music.DB, timeout=20)
    con.execute("pragma foreign_keys=on")
    return con


def pages(fetch, endpoint, host, prefix, items="items", more="next", base=None):
    params, seen, result = {"limit": 50, **(base or {})}, set(), []
    while True:
        if not music.preparation_allowed():
            raise PreparationPaused()
        data = fetch(endpoint, **params)
        if isinstance(data, list):
            return result + data
        result.extend(data.get(items) or [])
        link = data.get(more)
        if not link:
            return result
        if link in seen:
            raise ValueError("provider repeated a page")
        url = urlsplit(link)
        if url.scheme != "https" or url.hostname != host or url.path.rstrip("/") != (prefix + endpoint).rstrip("/"):
            raise ValueError("unexpected pagination target")
        seen.add(link)
        cursor = {key: value for key, value in parse_qsl(url.query)
                  if key in ("limit", "offset", "cursor", "before", "after", "linked_partitioning", "page_size")}
        if not cursor:
            raise ValueError("missing provider pagination cursor")
        params = {**(base or {}), **cursor}


def sp_pages(path):
    return pages(spotify.get, path, "api.spotify.com", "/v1/")


def sc_pages(path):
    return pages(sc.call, path, "api-v2.soundcloud.com", "/", "collection", "next_href")


def _receipt(con, platform, resource, status, items=0, retry_at=None):
    con.execute("""insert into catalog_refresh values(?,?,?,?,?,?) on conflict(platform,resource)
                    do update set status=excluded.status,items=excluded.items,checked_at=excluded.checked_at,
                    retry_at=excluded.retry_at""", (platform, resource, status, items, time.time(), retry_at))


def refresh(con, platform, resource, fetch, store):
    if not music.preparation_allowed():
        raise PreparationPaused()
    state = con.execute("select retry_at from catalog_refresh where platform=? and resource=?",
                        (platform, resource)).fetchone()
    if state and state[0] and state[0] > time.time():
        return None
    try:
        data = fetch()
    except PreparationPaused:
        raise
    except (Exception, SystemExit) as error:
        headers = getattr(error, "headers", None) or {}
        retry = headers.get("Retry-After", "")
        code = getattr(error, "code", None)
        status = f"HTTP {code}" if isinstance(code, int) else type(error).__name__
        with con:
            _receipt(con, platform, resource, status, retry_at=time.time() + int(retry) if retry.isdecimal() else None)
        return None
    with con:
        _receipt(con, platform, resource, "ok", store(data))
    return data


def _collection(con, platform, kind, fetch):
    label = {"liked": "Лайки", "saved": "Сохранённые треки", "history": "История"}[kind]
    source = "api:" + kind
    refresh(con, platform, kind, fetch,
            lambda rows: catalog.capture_collection(con, platform, kind, "me", label, source, rows))


def collect_youtube(con):
    platform = "youtube"
    if not music.preparation_allowed():
        raise PreparationPaused()
    y = music.api()
    _collection(con, platform, "liked", lambda: (y.get_liked_songs(limit=None).get("tracks") or []))
    _collection(con, platform, "history", y.get_history)
    _collection(con, platform, "saved", lambda: y.get_library_songs(limit=None))
    lists = refresh(con, platform, "playlists", lambda: y.get_library_playlists(limit=None), len) or []
    for item in lists:
        identifier = item.get("playlistId")
        if not identifier or identifier == "LM":
            continue
        refresh(con, platform, "playlist:" + identifier, lambda: y.get_playlist(identifier, limit=None),
                lambda data: catalog.capture_collection(con, platform, "playlist", identifier,
                    data.get("title") or item.get("title"), "api:playlist", data.get("tracks") or [],
                    {**item, **{key: value for key, value in data.items() if key != "tracks"}}))
    for kind, method in (("release", "get_library_albums"), ("artist", "get_library_artists")):
        refresh(con, platform, kind + "s", lambda: getattr(y, method)(limit=None),
                lambda rows: catalog.capture_library_entities(con, platform, kind, rows, "api:library"))
    refresh(con, platform, "subscriptions", lambda: y.get_library_subscriptions(limit=None),
            lambda rows: catalog.capture_library_entities(con, platform, "artist", rows, "api:subscribed"))


def collect_spotify(con):
    platform = "spotify"
    _collection(con, platform, "saved", lambda: sp_pages("me/tracks"))
    _collection(con, platform, "history", lambda: sp_pages("me/player/recently-played"))
    refresh(con, platform, "top_artists", lambda: sp_pages("me/top/artists"),
            lambda rows: catalog.capture_library_entities(con, platform, "artist", rows, "api:top"))
    refresh(con, platform, "following", lambda: pages(
        lambda path, **params: spotify.get(path, **params)["artists"],
        "me/following", "api.spotify.com", "/v1/", base={"type": "artist"}),
        lambda rows: catalog.capture_library_entities(con, platform, "artist", rows, "api:following"))
    lists = refresh(con, platform, "playlists", lambda: sp_pages("me/playlists"), len) or []
    for item in lists:
        identifier = item.get("id")
        if identifier:
            refresh(con, platform, "playlist:" + identifier, lambda: sp_pages("playlists/" + identifier + "/items"),
                    lambda rows: catalog.capture_collection(con, platform, "playlist", identifier,
                        item.get("name"), "api:playlist", rows, item))


def collect_soundcloud(con):
    platform = "soundcloud"
    if not music.preparation_allowed():
        raise PreparationPaused()
    owner = str(sc.me()["id"])

    def liked():
        try:
            return sc_pages(f"users/{owner}/likes/tracks")
        except Exception as error:
            if getattr(error, "code", None) != 404:
                raise
            return [row for row in sc_pages(f"users/{owner}/likes") if row.get("track")]

    _collection(con, platform, "liked", liked)
    _collection(con, platform, "history", lambda: sc_pages("me/play-history/tracks"))
    lists = refresh(con, platform, "playlists", lambda: sc_pages(f"users/{owner}/playlists"), len) or []
    for item in lists:
        identifier = str(item["id"])
        refresh(con, platform, "playlist:" + identifier, lambda: sc.call("playlists/" + identifier),
                lambda data: catalog.capture_collection(con, platform, "playlist", identifier,
                    data.get("title"), "api:playlist", data.get("tracks") or [],
                    {key: value for key, value in data.items() if key != "tracks"}))


def collect(platform, operation):
    with closing(connect()) as con:
        try:
            if not music.preparation_allowed():
                return
            operation(con)
        except PreparationPaused:
            return
        except (OSError, SystemExit, RuntimeError) as error:
            with con:
                _receipt(con, platform, "account", type(error).__name__, retry_at=time.time() + 3600)
        else:
            if music.preparation_allowed():
                with con:
                    _receipt(con, platform, "account", "ok")


def refresh_accounts(operations):
    with ThreadPoolExecutor(max_workers=3) as workers:
        for _ in workers.map(lambda item: collect(*item), operations):
            pass


ACCOUNTS = (("youtube", collect_youtube), ("spotify", collect_spotify), ("soundcloud", collect_soundcloud))


def active_accounts():
    """Only platforms in scope (platform_scope, M66) are synced; stored metadata of shelved ones stays untouched."""
    import platform_scope
    return tuple((platform, operation) for platform, operation in ACCOUNTS if platform_scope.active(platform))


def maintain():
    """Refresh account metadata independently of player startup and controls."""
    timer = Event()
    while True:
        try:
            with closing(connect()) as con, con:
                catalog.ensure(con)
                now = time.time()
                due = {platform for (platform,) in con.execute("""select distinct platform from catalog_refresh
                    where (resource='account' and coalesce(retry_at,checked_at+?)<=?)
                    or (resource<>'account' and retry_at<=?)""", (6 * 3600, now, now))}
                existing = {platform for (platform,) in con.execute(
                    "select platform from catalog_refresh where resource='account'")}
            refresh_accounts([(platform, operation) for platform, operation in active_accounts()
                              if platform in due or platform not in existing])
        except Exception as error:
            music.log("catalog refresh failed: " + type(error).__name__)
        timer.wait(5 if not music.preparation_allowed() else 1800)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-only", action="store_true", help="Import data already on disk without network")
    args = parser.parse_args()
    snapshot = Path(music.HERE, "cache", "private-taste.json")
    data = json.loads(snapshot.read_text(encoding="utf-8")) if snapshot.is_file() else {}
    with closing(connect()) as con, con:
        catalog.backfill(con, data)
    if not args.local_only:
        refresh_accounts(active_accounts())
    with closing(connect()) as con:
        rows = con.execute("select platform, resource, status, items, retry_at from catalog_refresh order by 1,2")
        print(json.dumps({"catalog": catalog.counts(con), "refresh": rows.fetchall()}, ensure_ascii=False))


if __name__ == "__main__":
    main()
