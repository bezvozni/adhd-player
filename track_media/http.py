# -*- coding: utf-8 -*-
"""The one HTTP helper of track_media: GET a URL and read its JSON answer (the tests patch get_json).

A 404 answer is None (the service has nothing for this track); any other trouble (no network, an HTTP error,
an answer that is not JSON or is too large) raises Failed, so the caller can tell "not found" from "try later".
"""
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

APP_UA = "ADHD Player (+https://github.com/bezvozni/adhd-player)"
MAX_BYTES = 4 * 1024 * 1024


class Failed(Exception):
    """The lookup could not be done now (network, HTTP error, bad answer); it is tried again later."""


class Partial(Failed):
    """A weaker answer was found while a better source could not be asked: value is shown now, and the lookup is
    tried again later like a failure."""

    def __init__(self, value, cause):
        super().__init__(f"fallback kept while a better source failed: {cause}")
        self.value = value


def url_with(url, params=None):
    return url + ("?" + urlencode(params) if params else "")


def get_json(url, params=None, headers=None, timeout=10):
    """The parsed JSON answer of GET url?params, None on 404, Failed on anything else that went wrong."""
    request = Request(url_with(url, params), headers={"Accept": "application/json", "User-Agent": APP_UA,
                                                      **(headers or {})})
    try:
        with urlopen(request, timeout=timeout) as answer:
            body = answer.read(MAX_BYTES + 1)
    except HTTPError as e:
        if e.code == 404:
            return None
        raise Failed(f"HTTP {e.code} from {url}") from e
    except (URLError, OSError, ValueError) as e:
        raise Failed(f"{type(e).__name__} from {url}: {str(e)[:120]}") from e
    if len(body) > MAX_BYTES:
        raise Failed(f"answer from {url} is too large")
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise Failed(f"answer from {url} is not JSON") from e
