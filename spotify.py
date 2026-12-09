# -*- coding: utf-8 -*-
"""The owner's Spotify account (official Web API + Web Playback SDK; he has Premium since 2026-10-25).

  py spotify.py login     one time: opens Spotify's "Allow" page; he clicks Allow; tokens are kept in auth/
  py spotify.py me        who is signed in and the plan (premium / free)

The owner 25.10: "все платформы должны получать информацию что я слушаю" — Spotify counts a play only when Spotify
itself plays it, so the own player becomes a Spotify device (Web Playback SDK) and plays Spotify tracks there.
Authorization: PKCE (no client secret). The Client ID (public, not a secret) is in auth/spotify_client_id.txt,
tokens in auth/spotify_token.json — never printed.
"""
import base64
import hashlib
import json
import os
import secrets
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
AUTH = os.path.join(HERE, "auth")
CID_FILE = os.path.join(AUTH, "spotify_client_id.txt")
TOKEN_FILE = os.path.join(AUTH, "spotify_token.json")
REDIRECT = "http://127.0.0.1:8792/callback"
SCOPES = ("streaming user-read-email user-read-private user-read-playback-state user-modify-playback-state "
          "user-library-read user-library-modify user-top-read user-read-recently-played "
          "playlist-read-private playlist-read-collaborative user-follow-read")
PROFILE = os.path.join(HERE, "browser", "firefox-profile")
_lock = threading.Lock()


def client_id():
    with open(CID_FILE, encoding="utf-8") as f:
        return f.read().strip()


def _post_token(data):
    req = urllib.request.Request("https://accounts.spotify.com/api/token", data=urllib.parse.urlencode(data).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    tok = json.loads(urllib.request.urlopen(req, timeout=20).read())
    tok["expires_at"] = time.time() + int(tok.get("expires_in", 3600)) - 60
    old = {}
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, encoding="utf-8") as f:
            old = json.load(f)
    tok.setdefault("refresh_token", old.get("refresh_token"))
    os.makedirs(AUTH, exist_ok=True)
    with open(TOKEN_FILE, "w", encoding="utf-8") as f:
        json.dump(tok, f)
    return tok


def _open(url):
    """open in the music Firefox profile (he is signed in to Spotify there); fall back to the default browser"""
    import desktop
    desktop.open_signin(url, PROFILE, separate=False)


def login(timeout=600):
    verifier = secrets.token_urlsafe(64)[:100]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(16)
    got = {}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.startswith("/start"):  # short address to type in the already open Firefox
                self.send_response(302)
                self.send_header("Location", url)
                self.end_headers()
                return
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] == state:
                got.update({k: v[0] for k, v in q.items()})
            ok = "code" in got
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(("<h3>Spotify подключён, окно можно закрыть.</h3>" if ok
                              else "<h3>Spotify не подключён: " + got.get("error", "?") + "</h3>").encode())

    srv = HTTPServer(("127.0.0.1", 8792), H)
    srv.timeout = 2
    url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode({
        "client_id": client_id(), "response_type": "code", "redirect_uri": REDIRECT, "scope": SCOPES,
        "state": state, "code_challenge_method": "S256", "code_challenge": challenge})
    if "--open" in sys.argv:
        _open(url)
    print("Spotify: open http://127.0.0.1:8792/start in the music Firefox and click «Allow».", flush=True)
    t0 = time.time()
    while not got and time.time() - t0 < timeout:
        srv.handle_request()
    srv.server_close()
    if "code" not in got:
        sys.exit("Spotify: not connected (" + got.get("error", "no answer") + ")")
    _post_token({"grant_type": "authorization_code", "code": got["code"], "redirect_uri": REDIRECT,
                 "client_id": client_id(), "code_verifier": verifier})
    print("Spotify: connected")


def token():
    """a valid access token (refreshed when needed)"""
    with _lock:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            tok = json.load(f)
        if time.time() > tok.get("expires_at", 0):
            tok = _post_token({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                               "client_id": client_id()})
        return tok["access_token"]


def call(method, path, body=None, params=None):
    url = "https://api.spotify.com/v1/" + path.lstrip("/") + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bearer " + token(), "Content-Type": "application/json"})
    raw = urllib.request.urlopen(req, timeout=20).read()
    return json.loads(raw) if raw else {}


def get(path, **params):
    return call("GET", path, params=params or None)


def connected():
    return os.path.exists(CID_FILE) and os.path.exists(TOKEN_FILE)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    cmd = (sys.argv[1:] or ["me"])[0]
    if cmd == "login":
        login()
    if cmd in ("login", "me"):
        me = get("me")
        print("Spotify:", me.get("display_name"), "| plan:", me.get("product"), "| country:", me.get("country"))
