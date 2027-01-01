"""Where an update comes from (#330 step 11): GitHub's API for the repository's main branch.

The token is the read-only one the tray's «GitHub (обновления): войти» saves (github-token.txt beside the player's folder, or in
state/); without one the requests go out anonymously, which a public repository answers. `ADHD_UPDATE_API` points the
module at a stand-in server for tests, and only at one on 127.0.0.1, so a changed environment can never send the
player's token or its update elsewhere; a redirect to another host goes without the token. Nothing here writes a file;
stage.py checks and stages what comes from here.
"""

import json
import os
import re
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

API = "https://api.github.com"
REPO = "bezvozni/adhd-player"
BRANCH = "main"
TIMEOUT = 60
SHA = re.compile(r"[0-9a-f]{40}")


def api_base(env=None):
    """GitHub's API, or the stand-in that ADHD_UPDATE_API names when it is plain http on 127.0.0.1."""
    value = (os.environ if env is None else env).get("ADHD_UPDATE_API", "")
    if value:
        url = urlparse(value)
        if url.scheme == "http" and url.hostname == "127.0.0.1" and not url.username and not url.password:
            return value.rstrip("/")
    return API


def token_file(root):
    """The saved read-only token: beside the player's folder first (the exe's folder), then in its state/."""
    for path in (root.parent / "github-token.txt", root / "state" / "github-token.txt"):
        try:
            if path.is_file() and path.read_text(encoding="utf-8-sig").strip():
                return path
        except OSError:
            continue
    return None


def read_token(root):
    path = token_file(root)
    try:
        return path.read_text(encoding="utf-8-sig").strip() if path else ""
    except OSError:
        return ""


class TokenStaysHome(HTTPRedirectHandler):
    """urllib copies every header to a redirect's target, Authorization included: a redirect anywhere but the same
    scheme, host and port goes without it (GitHub's zipball redirects to codeload.github.com, whose address is signed
    and needs no token; an https address sent to http would carry it in clear text)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and _origin(newurl) != _origin(req.full_url):
            new.remove_header("Authorization")
        return new


def _origin(address):
    url = urlparse(address)
    scheme = url.scheme.lower()
    return scheme, url.hostname, url.port or {"http": 80, "https": 443}.get(scheme)


OPENER = build_opener(TokenStaysHome)


def get(path, token="", base=None, raw=False, opener=None, timeout=None):
    """One request to the repository's API path; JSON unless raw. `timeout` in seconds, TIMEOUT unless given."""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "adhd-player-update"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(f"{base or api_base()}/repos/{REPO}/{path}", headers=headers)
    with (opener or OPENER.open)(request, timeout=timeout or TIMEOUT) as response:
        data = response.read()
    return data if raw else json.loads(data)


def latest(token="", base=None, opener=None, timeout=None):
    """The full sha of main's newest commit and its first line."""
    head = get(f"commits/{BRANCH}", token, base, opener=opener, timeout=timeout)
    if not isinstance(head, dict):
        raise ValueError("the answer names no commit")
    sha = str(head.get("sha", ""))
    if not SHA.fullmatch(sha):
        raise ValueError("the answer names no commit")
    message = str((head.get("commit") or {}).get("message") or "")
    return sha, (message.splitlines() or [""])[0]


def zipball(sha, token="", base=None, opener=None, timeout=None):
    """The whole tree of exactly that commit, as GitHub's zip archive (one top folder named after the commit)."""
    if not SHA.fullmatch(sha):
        raise ValueError("a full commit sha is required")
    return get(f"zipball/{sha}", token, base, raw=True, opener=opener, timeout=timeout)
