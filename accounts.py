# -*- coding: utf-8 -*-
"""Which of the owner's accounts are signed in inside the music Firefox profile (browser/firefox-profile).

  py accounts.py        -> yes/no per service (cookie NAMES only; values are never printed or saved)

He signs in himself in that Firefox (YouTube Music, Spotify, SoundCloud); code reads the cookies in memory,
like music.account() does for YouTube Music.

The exe can also sign in inside its own window, with no Firefox on the PC (tray -> "Войти в YouTube Music"): it saves
that site's cookies to state/accounts/cookies.json, and those win over Firefox's for the same site.
"""
import json
import os
import sys
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
PROFILE = os.path.join(HERE, "browser", "firefox-profile")
SAVED = os.path.join(HERE, "state", "accounts", "cookies.json")   # written by the exe's own sign-in window
# service -> (cookie domain suffix, cookie that exists only when signed in)
SIGNED_IN = {
    "youtube_music": ("youtube.com", "SAPISID"),
    "spotify": ("spotify.com", "sp_dc"),
    "soundcloud": ("soundcloud.com", "oauth_token"),
    "tiktok": ("tiktok.com", "sessionid"),
}


def saved():
    """Cookies the exe saved from its sign-in window: [{domain, name, value}, ...]."""
    try:
        with open(SAVED, encoding="utf-8-sig") as f:
            rows = json.load(f)
    except (OSError, ValueError):
        return []
    return [SimpleNamespace(domain=str(r["domain"]), name=str(r["name"]), value=str(r["value"]))
            for r in rows if isinstance(r, dict) and r.get("name") and "value" in r and r.get("domain")]


def firefox():
    if not os.path.isdir(PROFILE):
        return []
    from yt_dlp.cookies import extract_cookies_from_browser
    return list(extract_cookies_from_browser("firefox", PROFILE))


def jar(domain, _firefox=None):
    """This site's cookies: the exe's saved sign-in when it has any for the site, else the music Firefox profile."""
    own = [c for c in saved() if c.domain.lstrip(".").endswith(domain)]
    if own:
        return own
    return [c for c in (firefox() if _firefox is None else _firefox) if c.domain.lstrip(".").endswith(domain)]


def cookies(domain):
    return jar(domain)


def status():
    fx = firefox()
    return {svc: any(c.name == name and c.value for c in jar(dom, fx)) for svc, (dom, name) in SIGNED_IN.items()}


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    for k, v in status().items():
        print(f"{k:14} {'вход выполнен' if v else 'нет входа'}")
