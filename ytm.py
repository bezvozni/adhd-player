# -*- coding: utf-8 -*-
"""YouTube Music clients: the signed-in one (cookies saved by the app's sign-in window), a logged-out one for
public calls, the playback-history ping, and a small retry helper.

Every module reaches these through `music` (music.api, music.anon, ...), which re-exports them.
"""
import json
import os
import sys
import threading
import time

from ytmusicapi import YTMusic

import desktop
from worklog import log

HERE = os.path.dirname(os.path.abspath(__file__))
PROFILE = os.path.join(HERE, "browser", "firefox-profile")
STATE = os.path.join(HERE, "auth", "state.json")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0"

_local = threading.local()


def account():
    import accounts   # the exe's own sign-in window (state/accounts/cookies.json), else the music Firefox profile
    ck = accounts.jar("youtube.com")
    if not any(c.name == "SAPISID" and c.value for c in ck):
        sys.exit("error: not signed in to YouTube Music — tray menu -> Войти в YouTube Music (or `music.py login`)")
    return YTMusic(auth={"cookie": "; ".join(f"{c.name}={c.value}" for c in ck),
                         "authorization": "SAPISIDHASH -",  # marks browser auth; ytmusicapi computes the hash itself
                         "x-goog-authuser": "0", "origin": "https://music.youtube.com", "user-agent": UA,
                         "accept": "*/*", "content-type": "application/json"}, language="en")


def api():
    """Per-thread logged-in client; made anew after the exe saves a new sign-in."""
    try:
        signed = os.path.getmtime(os.path.join(HERE, "state", "accounts", "cookies.json"))
    except OSError:
        signed = 0.0
    if not hasattr(_local, "y") or getattr(_local, "signed", None) != signed:
        _local.y = account()
        _local.signed = signed
    return _local.y


def report_play(vid):
    """Every platform must know what the listener plays, or its recommendations drift away.
    A track that really started in the own player goes to the YouTube Music history (official playback ping)."""
    try:
        yt = api()
        r = yt.add_history_item(yt.get_song(vid))
        ok = getattr(r, "status_code", 0) in (200, 204)
        log(f"history: YT Music {'ok' if ok else 'status ' + str(getattr(r, 'status_code', '?'))} {vid}")
        return ok
    except Exception as e:
        log(f"history: YT Music failed {vid} {str(e)[:120]}")
        return False


def anon():
    """Logged-out client: some public calls (get_song, related playlists) fail under the browser session."""
    if not hasattr(_local, "anon"):
        _local.anon = YTMusic(language="en")
    return _local.anon


def login():
    os.makedirs(PROFILE, exist_ok=True)
    if not desktop.open_signin("https://music.youtube.com", PROFILE, fallback=False):
        sys.exit("error: Firefox not found")
    print("Firefox opened on music.youtube.com — sign in once, then close it.")


def target():
    """The YT Music playlist was deleted 2026-10-24 (own player instead); kept as '' so sources can skip 'our playlist'."""
    try:
        return json.load(open(STATE, encoding="utf-8")).get("playlist", "")
    except (OSError, ValueError):
        return ""


def retry(fn, *a, tries=3, **kw):
    for i in range(tries):
        try:
            return fn(*a, **kw)
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(4 * (i + 1))


def names(t):
    return ", ".join(a["name"] for a in (t.get("artists") or []) if a.get("name"))
