# -*- coding: utf-8 -*-
"""The owner's SoundCloud account (signed in himself in browser/firefox-profile; cookies read in memory, never printed).

The same web API the soundcloud.com site uses (api-v2), with his session — like ytmusicapi does for YouTube Music.
  search(q)         public tracks
  like(id) / unlike(id), report_play(id)  -> his account (so SoundCloud knows what he listens to)
  py sc.py          who is signed in
"""
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CID_CACHE = os.path.join(HERE, "cache", "sc_client_id.txt")
API = "https://api-v2.soundcloud.com"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0 Safari/537.36"
_lock = threading.Lock()
_st = {"cid": None, "tok": None, "tok_at": 0, "me": None}


class SoundCloudChallenge(RuntimeError):
    """The provider requires browser confirmation; do not retry or expose its URL."""
    code = 403
    requires_browser = True

    def __init__(self):
        super().__init__("SoundCloud: browser confirmation required (HTTP 403)")


def _http(url, method="GET", body=None, auth=True):
    h = {"User-Agent": UA, "Accept": "application/json", "Origin": "https://soundcloud.com",
         "Referer": "https://soundcloud.com/"}
    if auth:
        h["Authorization"] = "OAuth " + token()
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    try:
        raw = urllib.request.urlopen(urllib.request.Request(url, data=data, method=method, headers=h), timeout=20).read()
    except urllib.error.HTTPError as e:
        if e.code == 403 and e.headers is not None and (
                e.headers.get("x-datadome") is not None or e.headers.get("x-datadome-cid") is not None):
            e.close()
            raise SoundCloudChallenge() from None
        raise
    return json.loads(raw) if raw.strip() else {}


def client_id(fresh=False):
    """the public client_id of soundcloud.com's own web app (read from its scripts, cached)"""
    with _lock:
        if _st["cid"] and not fresh:
            return _st["cid"]
        if not fresh and os.path.exists(CID_CACHE):
            _st["cid"] = open(CID_CACHE, encoding="utf-8").read().strip()
            return _st["cid"]
        get = lambda u: urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": UA}), timeout=20).read().decode()
        html = get("https://soundcloud.com/")
        for src in reversed(re.findall(r'<script[^>]+src="(https://a-v2\.sndcdn\.com/assets/[^"]+\.js)"', html)):
            m = re.search(r'client_id\s*:\s*"([0-9a-zA-Z]{32})"', get(src))
            if m:
                _st["cid"] = m.group(1)
                os.makedirs(os.path.dirname(CID_CACHE), exist_ok=True)
                open(CID_CACHE, "w", encoding="utf-8").write(_st["cid"])
                return _st["cid"]
        raise RuntimeError("SoundCloud client_id not found")


def token():
    if _st["tok"] and time.time() - _st["tok_at"] < 600:
        return _st["tok"]
    import accounts
    ck = {c.name: c.value for c in accounts.cookies("soundcloud.com")}
    if not ck.get("oauth_token"):
        raise RuntimeError("SoundCloud: not signed in in the music Firefox")
    _st.update(tok=ck["oauth_token"], tok_at=time.time())
    return _st["tok"]


def call(path, method="GET", body=None, auth=True, **params):
    for attempt in (0, 1):
        q = dict(params, client_id=client_id(fresh=attempt == 1))
        url = API + "/" + path.lstrip("/") + ("&" if "?" in path else "?") + urllib.parse.urlencode(q)
        try:
            return _http(url, method, body, auth)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403) and attempt == 0:
                continue  # client_id rotated: read it again once
            raise


def me():
    if not _st["me"]:
        _st["me"] = call("me")
    return _st["me"]


def search(q, n=50, offset=0):
    return call("search/tracks", q=q, limit=n, offset=offset).get("collection", [])


def related(track_id, n=30):
    return call(f"tracks/{track_id}/related", limit=n).get("collection", [])


def like(track_id):
    call(f"users/{me()['id']}/track_likes/{track_id}", method="PUT")


def unlike(track_id):
    try:
        call(f"users/{me()['id']}/track_likes/{track_id}", method="DELETE")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise


def report_play(track_id):
    """the record soundcloud.com itself sends when a track starts: it goes to his listening history"""
    call("me/play-history", method="POST", body={"track_urn": f"soundcloud:tracks:{track_id}"})


def history(n=10):
    return [x.get("track") or x for x in call("me/play-history/tracks", limit=n).get("collection", [])]


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    m = me()
    print("SoundCloud:", m.get("username"), "| likes:", m.get("likes_count"))
