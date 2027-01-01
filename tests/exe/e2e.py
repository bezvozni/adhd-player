"""The harness of the live end-to-end volume test (tests/exe/test_volume_e2e_live.py, tests/exe/README.md, #283).

The volume was fixed several times, and each time its pieces passed their own tests while the whole broke on the
listener's PC. So this harness puts the real pieces together on the Windows runner and reads the result from
outside the player:

- The worker and the keys come from the unpacked exe, started with `ADHDPlayer.exe --no-window` at the listener's
  (ordinary) integrity level (`start_player`). The runner itself is an administrator; the listener's player is not.
- The page is the real player.html from that worker, in a real browser whose sound reaches the runner's virtual
  sound card: the runner's Edge, headed, with a fresh profile for every case, the autoplay policy the exe's own
  window uses, and a DevTools port (`Edge`). Not a headless browser: headless Chromium, and Playwright's launch of
  it, mute the audio, so Windows would see no player sound at all. Not the exe's WebView2 window: everything the
  runner starts is elevated, and an elevated WebView2 ignores the environment flags that would open a DevTools port.
- The test process drives that page over the DevTools protocol itself (`Cdp`, on websocket-client, which
  exe-live.yml installs at the version the exe ships). The session has to stay open for a whole case and answer the
  page's requests while the test presses keys and reads Windows; one process keeps one clock and one traceback, so no
  second process has to be kept in step.
- Page.navigate answers only once the browser has the page's response, so a worker slow to serve the page and a
  browser that holds the navigation look the same there. So the worker serves the page to the test first, and while
  the navigation waits the test asks the worker for the page every second. Each case's "page" note says how long the
  two took and which side held the page. Each of the two may take PAGE_SLOW_S: a worker slower than that to serve the
  test, or one that serves it only after a try that got no page, fails naming the worker, before the browser is
  asked, and a slower navigation fails naming the side that held it. The test waits up to PAGE_LOAD_S for either only
  to learn how long it took (`Page.open`).
- The runner's worker has no tracks, so the harness answers /api/next, /api/track and /api/audio itself (Fetch
  interception) with steady tones, ranges included (`Tracks`). Every other request, /api/event, /api/cmd and the
  volume routes among them, reaches the real worker.
- The readers do not take the player's word where Windows or the browser can tell (`Ear`): the Windows volume comes
  from Windows' own change events (volume_observer.py, `Observer`), the gain from the volume of the audio element
  that plays (found through the page's `Audio` constructor, not through its variables), and what is heard is their
  sum in dB. Only the listener's level exists nowhere else, so it is read from the player: GET /api/volume/state's
  levelDb once the volume owner of #285 answers that route, otherwise the page's own `ceilingDb`.
- A sample can miss a short moment that is too loud: Windows raised before the page lowered its gain. So the page
  also logs every change of every audio element's volume (EAR), and `heard_timeline` merges that log with Windows'
  events into what was heard at every change. Two clocks meet there, and each time says which one it is: the
  observer's lines and the test's own times are `clock()` (volume_observer.py: the system's wall clock, to a
  microsecond); the page's log is its Date.now() (the same wall clock as the browser reads it, in whole
  milliseconds), mapped onto clock() by `ClockLink`, which measures the offset at every read of the page, maps each
  line with the reads just before and after it, and knows how far each may be off. Windows calls the observer a
  moment after each change; the class measures that delay with sets of its own (`callback_delays`,
  `measure_callback`). A stretch shorter than the worst of the two (`Ear.shortest`) is too short to put in order, and
  the checks leave it out; a delay that would leave out more than CALLBACK_MOST_S fails the check instead. The
  timeline is the order of the commands as Windows and the page logged them; the audio path after them adds its own
  delay, which it cannot see.
- The listener's level is read at every read of the page, and the waits of a case read the page every quarter of a
  second (`Ear.wait`), so the level in force at any moment is the last reading before it (`level_in_force`). A short
  timed key press does not read (the cases' `hold`): no level settles inside it, and a slow read would stretch it.

Everything Windows-only is imported or started inside functions: on Linux this module imports, and
tests/exe/test_e2e.py checks the parts that need no Windows.
"""
import base64
import bisect
import collections
import http.client
import itertools
import json
import math
import os
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from tests.exe import live
from tests.exe.volume_observer import clock

HERE = Path(__file__).resolve().parent
OBSERVER_SCRIPT = HERE / "volume_observer.py"
# The workflow copies the player's cache/*.log into the run's artifact and prints the end of each in the job log.
WINDOWS_LOG = live.PLAYER / "cache" / "e2e-windows.log"
SESSIONS_LOG = live.PLAYER / "cache" / "e2e-sessions.log"
CASES_LOG = live.PLAYER / "cache" / "e2e.log"
VOLUME_STORE = "adhd-player.volume-flow"      # where the page keeps its gain and level (player.html, volume flow)
PAGE_FILE = live.PLAYER / "player.html"       # the page the worker serves; a change swaps the page's code in place
SWAP_S = 20                                   # how long the page gets to run a changed player.html (swap_page)

# ---- tones ------------------------------------------------------------------------------------------------------

TONE_RATE, TONE_SECONDS, TONE_LEVEL = 8000, 600, 0.5
CHUNK = 1 << 20          # the most one range answer carries; the browser asks for the rest as it needs it


def tone_wav(hz, seconds=TONE_SECONDS, rate=TONE_RATE):
    """A mono 8-bit WAV of a steady tone, the format tests/visual/support/sound.mjs uses. A whole number of hertz
    repeats every second, so one second is computed and repeated."""
    second = bytes(128 + round(127 * TONE_LEVEL * math.sin(2 * math.pi * hz * i / rate)) for i in range(rate))
    data = second * seconds
    header = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(data), b"WAVE", b"fmt ", 16, 1, 1, rate, rate, 1, 8,
                         b"data", len(data))
    return header + data


def byte_range(header, size):
    """(start, end) of a Range header for a body of `size` bytes, at most CHUNK long; None for no header (the whole
    body); "unsatisfiable" for a range past the end."""
    match = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", header or "")
    if not match or match.groups() == ("", ""):
        return None
    first, last = match.groups()
    if first == "":                                   # bytes=-N: the last N bytes
        start, end = max(0, size - int(last)), size - 1
    else:
        start, end = int(first), min(int(last), size - 1) if last else size - 1
    if start >= size or end < start:
        return "unsatisfiable"
    return start, min(end, start + CHUNK - 1)


class Tracks:
    """What the runner's worker cannot give: tracks. Answers the page's /api/next, /api/track and /api/audio in the
    shapes tests/visual/support/standin.mjs gives them; each track is a ten-minute steady tone of its own pitch, so
    no case runs into a track change."""

    TONES = (("e2e-a", 440), ("e2e-b", 550), ("e2e-c", 660))

    def __init__(self):
        self.list = [{"videoId": video, "queue_id": number, "title": f"Tone {hz} Hz", "artists": "Live test",
                      "platform": "youtube", "duration_s": TONE_SECONDS, "audio_url": "/api/audio?v=" + video,
                      "bet_score": 0.0, "sources": [], "artwork_urls": []}
                     for number, (video, hz) in enumerate(self.TONES, 1)]
        self.hz, self.wavs, self.lock = dict(self.TONES), {}, threading.Lock()

    def wav(self, video):
        with self.lock:
            if video not in self.wavs:
                self.wavs[video] = tone_wav(self.hz[video])
            return self.wavs[video]

    def next_after(self, current):
        ids = [track["videoId"] for track in self.list]
        return self.list[(ids.index(current) + 1) % len(ids) if current in ids else 0]

    @staticmethod
    def json(data, status=200):
        return status, {"Content-Type": "application/json", "Cache-Control": "no-store"}, json.dumps(data).encode()

    def answer(self, path, query, range_header=None):
        """(status, headers, body) for one request of the page."""
        if path == "/api/next":
            track = self.next_after((query.get("v") or [""])[0])
            return self.json({"tracks": [track], "exploration": [], "single_next": True, "skip_burst": 0,
                              "discovery_reserve": 0, "selection_trust": 62, "selection_depth": 1})
        if path == "/api/track":
            return self.json({})
        if path == "/api/audio" and (query.get("v") or [""])[0] in self.hz:
            body = self.wav(query["v"][0])
            head = {"Content-Type": "audio/wav", "Accept-Ranges": "bytes", "Cache-Control": "no-store"}
            wanted = byte_range(range_header, len(body))
            if wanted is None:
                return 200, dict(head, **{"Content-Length": str(len(body))}), body
            if wanted == "unsatisfiable":
                return 416, dict(head, **{"Content-Range": f"bytes */{len(body)}"}), b""
            start, end = wanted
            return 206, dict(head, **{"Content-Range": f"bytes {start}-{end}/{len(body)}",
                                      "Content-Length": str(end - start + 1)}), body[start:end + 1]
        return self.json({"error": "not a track of the live test"}, 404)


# ---- the DevTools protocol --------------------------------------------------------------------------------------

def require_websocket():
    try:
        import websocket  # noqa: F401
    except ImportError:
        raise AssertionError("websocket-client is missing: exe-live.yml installs it for the end-to-end volume test")


class Cdp:
    """One DevTools protocol session over a WebSocket. `call` waits for its answer (`start` sends, `finish` waits,
    `arrived` says when the answer came); events go to the handler set with `on`, run on the reader thread.
    `connection`: an open WebSocket to use instead of connecting to `url` (the offline tests)."""

    def __init__(self, url, timeout=10, connection=None):
        if connection is None:
            import websocket
            # suppress_origin: the browser refuses a DevTools connection that sends an Origin it does not allow.
            connection = websocket.create_connection(url, timeout=timeout, suppress_origin=True,
                                                     enable_multithread=True)
            connection.settimeout(None)
        self.ws = connection
        self.ids, self.waiting, self.handlers, self.lock = itertools.count(1), {}, {}, threading.Lock()
        self.errors, self.closed = [], False
        self.thread = threading.Thread(target=self._read, name="cdp", daemon=True)
        self.thread.start()

    def _read(self):
        while True:
            try:
                raw = self.ws.recv()
            except Exception:
                break
            if not raw:
                continue
            message = json.loads(raw)
            if "id" in message:
                with self.lock:
                    slot = self.waiting.pop(message["id"], None)
                if slot:
                    slot[1], slot[2] = message, time.monotonic()
                    slot[0].set()
            elif message.get("method") in self.handlers:
                try:
                    self.handlers[message["method"]](message.get("params") or {})
                except Exception as error:               # one bad request must not end the session
                    self.errors.append(f"{message['method']}: {type(error).__name__}: {error}")
        self.closed = True
        with self.lock:
            for slot in self.waiting.values():
                slot[0].set()

    def on(self, method, handler):
        self.handlers[method] = handler

    def send(self, method, params=None):
        """Send without waiting for the answer."""
        self.ws.send(json.dumps({"id": next(self.ids), "method": method, "params": params or {}}))

    def start(self, method, params=None):
        """Send a call and return it for `finish`, so the caller can do something else while its answer comes."""
        number, slot = next(self.ids), [threading.Event(), None, None]     # done, the answer, when it came
        with self.lock:
            self.waiting[number] = slot
        self.ws.send(json.dumps({"id": number, "method": method, "params": params or {}}))
        return method, slot

    def finish(self, pending, timeout):
        """The answer of a call that `start` sent, within `timeout` s. A TimeoutError leaves the call waiting, so
        `finish` can wait for it again."""
        method, slot = pending
        if not slot[0].wait(timeout):
            raise TimeoutError(f"DevTools {method}: no answer within {timeout} s")
        if slot[1] is None:
            raise ConnectionError(f"DevTools {method}: the connection closed")
        if "error" in slot[1]:
            raise RuntimeError(f"DevTools {method}: {slot[1]['error']}")
        return slot[1].get("result") or {}

    def arrived(self, pending):
        """When the answer of a call that `start` sent came, on time.monotonic(), or None before it came: the reader
        thread notes it, so a caller busy with something else when it came still knows."""
        return pending[1][2]

    def call(self, method, params=None, timeout=10):
        return self.finish(self.start(method, params), timeout)

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


# Runs in the page before any of its scripts. Every `new Audio()` the page makes is remembered, so the test finds the
# element that plays without reading the page's variables. Every change of any audio element's volume, muted state
# or playing state goes into a log, read with state(since): [Date.now(), element number, volume, muted, sounding].
# The volume and muted setters of HTMLMediaElement.prototype are wrapped (each logs after the native setter took the
# value; a value the browser refuses throws and logs nothing), and "playing" starts sounding while "pause", "ended",
# "waiting", "emptied", "abort" and "error" end it. So the harness sees every change of the gain, not a sample of it
# (`heard_timeline`). The times are the page's own clock, Date.now() in whole milliseconds; `ClockLink` maps them onto
# the test's clock. The element itself is untouched, unlike the visual suite's ear (sound.mjs), which routes it
# through Web Audio: here the sound goes to the sound card as in the player.
EAR = r"""
(() => {
  if (window.__e2e) return;
  const Native = window.Audio, made = [], log = [], numbers = new WeakMap(), sounding = new WeakMap();
  const proto = HTMLMediaElement.prototype;
  const volume = Object.getOwnPropertyDescriptor(proto, 'volume');
  const muted = Object.getOwnPropertyDescriptor(proto, 'muted');
  let count = 0;
  const note = (a) => log.push([Date.now(), number(a), volume.get.call(a), muted.get.call(a), sounding.get(a) === true]);
  const number = (a) => {
    if (numbers.has(a)) return numbers.get(a);
    numbers.set(a, ++count);
    a.addEventListener('playing', () => { sounding.set(a, true); note(a); });
    for (const type of ['pause', 'ended', 'waiting', 'emptied', 'abort', 'error'])
      a.addEventListener(type, () => { if (sounding.get(a)) { sounding.set(a, false); note(a); } });
    return count;
  };
  Object.defineProperty(proto, 'volume', { configurable: true, enumerable: volume.enumerable, get: volume.get,
    set(value) { volume.set.call(this, value); note(this); } });
  Object.defineProperty(proto, 'muted', { configurable: true, enumerable: muted.enumerable, get: muted.get,
    set(value) { muted.set.call(this, value); note(this); } });
  window.Audio = function (...args) { const audio = new Native(...args); made.push(audio); note(audio); return audio; };
  window.Audio.prototype = Native.prototype;
  window.__e2e = {
    state(since) {
      const now = Date.now(), on = made.filter((a) => !a.paused && !a.ended && a.readyState >= 2), a = on[0];
      return { now, sounding: on.length, elements: made.length,
               audio: a ? { volume: a.volume, muted: a.muted, position: a.currentTime, src: a.currentSrc } : null,
               log: since === null || since === undefined ? [] : log.slice(since), total: log.length };
    },
    playing() { return this.state(null); },
  };
})();
"""


def seed_script(store):
    """Runs before the page's scripts: the page finds `store` as its stored volume flow, as an earlier run would have
    left it. Once per tab, so a reload of the page does not undo what happened since."""
    return ("(() => { if (location.origin !== %s) return; try { if (!sessionStorage.getItem('e2e-seeded')) {"
            " localStorage.setItem(%s, %s); sessionStorage.setItem('e2e-seeded', '1'); } } catch (e) {} })();"
            % (json.dumps(live.URL), json.dumps(VOLUME_STORE), json.dumps(json.dumps(store))))


def http_json(url, timeout=2):
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout) as response:
            return json.loads(response.read())
    except (OSError, ValueError):
        return None


# How long the page may take to open, and how long the test waits for it. The worker serving the page to the test
# before the navigation, and the navigation itself, may each take PAGE_SLOW_S; slower, the case fails and names the
# side that held the page. Before the navigation the worker must also serve it at the first try. 10 s was the deadline
# of any DevTools call, the navigation's included, until one ran past it on the runner and nothing said whether the
# worker or the browser held it (#283). The test waits up to PAGE_LOAD_S for each, as long as the waits around it (the
# DevTools port, the first sound), only so that the failure can say how long it took and who held it; there it stops
# waiting. A slow page fails as it did before, and its failure now says why.
PAGE_SLOW_S = 10
PAGE_LOAD_S = 30
NAVIGATION_LOOK_S = 1.0     # while a navigation waits, the test asks the worker for the page itself this often
WORKER_LOOK_S = 5.0         # and gives each of those requests this long
# One of those requests that gets the page, but only after more than this, counts against the worker: it serves the
# page, a file read from disk, to the same machine, which takes milliseconds when it is not held.
LOOK_SLOW_S = 1.0

# How one request of the test for the page went (page_served). took: seconds until the page came, or until the
# request gave up; why: None once the page came, else what its last try said; failed: the tries that did not give the
# page; first, first_at: what the first of them said, and how many seconds into the request; wrong: the worker
# answered with something other than the page (a status other than 200, or not HTML).
Served = collections.namedtuple("Served", "took why failed first first_at wrong")


def page_served(url, timeout):
    """The worker serving the page at `url` to the test, as the browser asks for it, as a Served. A try that gets no
    answer (the connection refused, reset or closed, or no answer in time) is tried again until the page comes or
    `timeout` s have passed, and it is counted, so a page that comes later does not hide it (Page.open fails on it
    before the navigation and puts it on the worker during one). An answer that is not the page, a status other than
    200 or a type other than HTML, ends the request at once: the worker answered, so it is a fault, not slowness."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    began, failed, first, first_at, why = time.monotonic(), 0, None, None, "nothing asked"

    def into():
        return round(time.monotonic() - began, 3)

    while True:
        left = timeout - (time.monotonic() - began)
        if left <= 0:
            return Served(into(), why, failed, first, first_at, False)
        try:
            with opener.open(url, timeout=left) as response:
                response.read()
                kind, status = response.headers.get_content_type(), response.status
        except urllib.error.HTTPError as error:
            kind, status = None, error.code
            error.close()
        except (OSError, http.client.HTTPException) as error:
            why = f"{type(error).__name__}: {error}"
            failed, first, first_at = failed + 1, first or why, first_at if first else into()
            time.sleep(min(0.25, max(0.0, timeout - (time.monotonic() - began))))
            continue
        if status == 200 and kind == "text/html":
            return Served(into(), None, failed, first, first_at, False)
        why = f"HTTP {status} with {kind}" if status == 200 else f"HTTP {status}"
        return Served(into(), why, failed + 1, first or why, first_at if first else into(), True)


def navigation_verdict(looks):
    """What the test's own requests for the page during a navigation say (`looks`: [(seconds into the wait, Served)]),
    for the case's "page" note and for a failure: how many there were ("looks") and how many never got the page
    ("looks_failed"); how many got it, but only after more than LOOK_SLOW_S ("looks_slow"); how many tries in them did
    not give it ("tries_failed": one refused and then tried again counts too) and the first of those ("first_failure":
    seconds into the wait and what it said); how long the slowest request took ("slowest_look_ms"), and the slowest
    that got the page ("slowest_served_ms"); and which side held the navigation ("held_by"): "worker" when any try
    failed or any request was slow, "browser" when the worker served the page at every try and in time, None when the
    test asked nothing."""
    first = min(((at + look.first_at, look.first) for at, look in looks if look.failed), default=None)
    tries = sum(look.failed for _, look in looks)
    served = [look.took for _, look in looks if look.why is None]
    slow = sum(1 for took in served if took > LOOK_SLOW_S)
    return {"looks": len(looks), "looks_failed": len(looks) - len(served), "looks_slow": slow, "tries_failed": tries,
            "first_failure": None if first is None else {"at": round(first[0], 1), "why": first[1]},
            "slowest_look_ms": round(max(look.took for _, look in looks) * 1000) if looks else None,
            "slowest_served_ms": round(max(served) * 1000) if served else None,
            "held_by": None if not looks else "worker" if tries or slow else "browser"}


def held_by(verdict):
    """A navigation_verdict in words: which side held the navigation, and how the test knows."""
    if verdict["held_by"] == "worker":
        said = []
        if verdict["tries_failed"]:
            first = verdict["first_failure"]
            said.append(f"did not serve the page to the test at {verdict['tries_failed']} of its tries and never "
                        f"served it in {verdict['looks_failed']} of {verdict['looks']} requests, the first failure "
                        f"{first['at']:.1f} s in ({first['why']})")
        if verdict["looks_slow"]:
            said.append(f"served the page to the test only after more than {LOOK_SLOW_S:g} s in "
                        f"{verdict['looks_slow']} of {verdict['looks']} requests (the slowest in "
                        f"{verdict['slowest_served_ms']} ms)")
        return (f"during the wait the worker {', and '.join(said)}: the worker "
                + ("stopped answering" if verdict["tries_failed"] else "was slow to answer"))
    if verdict["held_by"] == "browser":
        return (f"during the wait the worker served it all {verdict['looks']} times, the slowest in "
                f"{verdict['slowest_look_ms']} ms: the worker answered, the browser held the navigation")
    return "the test asked the worker nothing during the wait"


def served_before(served):
    """How the worker served the page to the test before the navigation, for a failure. The browser is asked only
    once the worker served it at the first try and in time (`Page.open`)."""
    return f"the worker had served the page to the test in {served.took * 1000:.0f} ms just before"


def slow_serving(url, served, slow):
    """The failure of the test's own request for the page before the navigation that got it, but only after more than
    the `slow` s a page may take: the worker held it, so the browser is not asked to open it."""
    text = (f"the worker served the page to the test only after {served.took:.1f} s, more than the {slow} s a page "
            "may take: the worker held it")
    if served.failed:
        text += f" ({served.failed} tries got no page, the first {served.first_at:.1f} s in: {served.first})"
    return text + f", so the browser was not asked to open {url}"


def unsteady_serving(url, served):
    """The failure of the test's own request for the page before the navigation that got it in time, but only after
    tries that got no page. The worker had answered /api/ping a moment before (start_player, the cases' setUp), and
    on the same machine a worker that is up serves the page at the first try, so a try that gets no page is a fault
    of the worker, not of the browser. Asking the browser after it would let a short outage of the worker pass."""
    tries = "1 try that" if served.failed == 1 else f"{served.failed} tries that"
    return (f"the worker served the page to the test only after {tries} got no page, the first "
            f"{served.first_at:.1f} s in ({served.first}), {served.took:.1f} s in all: it had answered /api/ping "
            f"before, so a try that gets no page is a fault of the worker, and the browser was not asked to open {url}")


def late_navigation(url, waited, served, verdict, tab):
    """The failure of a navigation that had no answer after `waited` s. `served`: the worker serving the page to the
    test just before (a Served); `verdict`: navigation_verdict of the test's own requests for the page during the
    wait; `tab`: what the browser lists for the tab, or None."""
    shown = f"the tab shows {tab.get('url')!r} titled {tab.get('title')!r}" if tab else "the browser lists no such tab"
    return (f"the browser did not open {url} within {waited:.0f} s (Page.navigate answers once the page's response "
            f"has come); {served_before(served)}; {held_by(verdict)}; {shown}")


def slow_navigation(url, took, slow, served, verdict):
    """The failure of a navigation that answered, but only after `took` s, more than the `slow` s a page may take."""
    return (f"the browser opened {url} only after {took:.1f} s, more than the {slow} s a page may take (Page.navigate "
            f"answers once the page's response has come); {served_before(served)}; {held_by(verdict)}")


class Page:
    """The player page in one browser tab, driven over the DevTools protocol, with its tracks answered by `tracks`.
    `timeline`: where the "page" note of how the page opened goes (`open`)."""

    PATHS = ("/api/next", "/api/track", "/api/audio")

    def __init__(self, port, tracks, store=None, timeout=30, timeline=None):
        self.tracks, self.served, self.cdp, self.timeline = tracks, [], None, timeline
        self.base = base = f"http://127.0.0.1:{port}"
        if not live.wait_until(lambda: http_json(base + "/json/version"), timeout, 0.25):
            raise AssertionError(f"the browser opened no DevTools port {port} within {timeout} s")
        targets = live.wait_until(lambda: [t for t in http_json(base + "/json/list") or []
                                           if t.get("type") == "page" and t.get("webSocketDebuggerUrl")], 10, 0.25)
        if not targets:
            raise AssertionError("the browser has no tab to drive: " + json.dumps(http_json(base + "/json/list")))
        target = next((t for t in targets if t.get("url") == "about:blank"), targets[0])
        self.target = target.get("id")
        self.cdp = Cdp(target["webSocketDebuggerUrl"])
        self.cdp.on("Fetch.requestPaused", self._paused)
        self.cdp.call("Page.enable")
        self.cdp.call("Page.addScriptToEvaluateOnNewDocument", {"source": EAR + (seed_script(store) if store else "")})
        self.cdp.call("Fetch.enable", {"patterns": [{"urlPattern": live.URL + path + "*", "requestStage": "Request"}
                                                    for path in self.PATHS]})
        self.opened = self.open(live.URL + "/")

    def open(self, url, timeout=PAGE_LOAD_S, slow=PAGE_SLOW_S):
        """Navigate the tab to the page at `url`, and return how it went: {"served_ms", "served_tries_failed",
        "served_first_failure"} of the worker serving the page to the test first, "navigated_ms" from the send of
        Page.navigate to its answer (None without one), the navigation_verdict of the test's requests for the page
        during the wait ("held_by" is "worker" too when the worker failed the test before the navigation), and
        "failed" with the failure when it failed. The same goes into the timeline as the "page" note, whether the page
        opened or not, and also when DevTools fails during the navigation.

        Page.navigate answers once the browser has the page's response, so a worker slow to serve the page and a
        browser that holds the navigation look the same there. So the worker serves the page to the test first, and
        the test asks it for the page again every NAVIGATION_LOOK_S while the navigation waits. It fails when the
        worker does not serve the page, answers with something else, serves it to the test only after more than `slow`
        s or only after tries that got no page (then the browser is not asked), when the browser gives up on the page,
        and when the navigation takes longer than `slow` s, naming the side that held it. It waits up to `timeout` s
        for the worker and for the navigation only so that a slow one's failure can say how long it took."""
        served = page_served(url, timeout)
        note = self.opened = {"served_ms": round(served.took * 1000), "served_tries_failed": served.failed,
                              "served_first_failure": served.first}
        looks, pending, began = [], None, None

        def verdict():
            found, arrived = navigation_verdict(looks), self.cdp.arrived(pending)
            note.update(found, navigated_ms=None if arrived is None else round((arrived - began) * 1000))
            return found, arrived

        try:
            if served.wrong or served.why or served.failed or served.took > slow:
                note["held_by"] = "worker"
            if served.wrong:
                raise AssertionError(f"the worker did not serve the page {url} to the test: it answered with "
                                     f"{served.why}, a fault of the worker, not slowness, so the browser was not "
                                     "asked to open it")
            if served.why:
                raise AssertionError(f"the worker did not serve the page {url} to the test within {timeout} s "
                                     f"({served.failed} tries, the last: {served.why}), so the browser could not open "
                                     "it either")
            if served.took > slow:
                raise AssertionError(slow_serving(url, served, slow))
            if served.failed:
                raise AssertionError(unsteady_serving(url, served))
            began = time.monotonic()
            pending = self.cdp.start("Page.navigate", {"url": url})
            while True:
                try:
                    result = self.cdp.finish(pending, NAVIGATION_LOOK_S)
                    break
                except TimeoutError:
                    pass
                into = time.monotonic() - began
                if into >= timeout:
                    raise AssertionError(late_navigation(url, into, served, verdict()[0], self.tab()))
                look = page_served(url, min(WORKER_LOOK_S, max(0.5, timeout - into)))
                looks.append((round(into, 3), look))
                if look.wrong:
                    verdict()
                    raise AssertionError(f"the worker did not serve the page {url} to the test {into:.1f} s into the "
                                         f"browser's navigation to it: it answered with {look.why}, a fault of the "
                                         f"worker, not slowness; {served_before(served)}")
            found, arrived = verdict()
            if result.get("errorText"):
                raise AssertionError(f"the browser could not open {url}: {result['errorText']}; "
                                     f"{served_before(served)}")
            if arrived - began > slow:
                raise AssertionError(slow_navigation(url, arrived - began, slow, served, found))
            return note
        except Exception as failure:
            if pending is not None and "looks" not in note:
                verdict()           # DevTools closed or answered with an error: keep what the worker did meanwhile
            plain = isinstance(failure, AssertionError)
            note["failed"] = str(failure) if plain else f"{type(failure).__name__}: {failure}"
            raise
        finally:
            if self.timeline is not None:
                self.timeline.note("page", **note)

    def tab(self):
        """What the browser lists for this tab now ({"url", "title"}), or None."""
        listed = http_json(self.base + "/json/list") or []
        found = next((t for t in listed if t.get("id") == self.target), None)
        return {"url": found.get("url"), "title": found.get("title")} if found else None

    def _paused(self, params):
        request = params.get("request") or {}
        url = urllib.parse.urlsplit(request.get("url", ""))
        wanted = {k.lower(): v for k, v in (request.get("headers") or {}).items()}.get("range")
        status, head, body = self.tracks.answer(url.path, urllib.parse.parse_qs(url.query), wanted)
        self.served.append([round(clock(), 3), url.path + ("?" + url.query if url.query else ""), wanted, status])
        self.cdp.send("Fetch.fulfillRequest", {
            "requestId": params["requestId"], "responseCode": status,
            "responseHeaders": [{"name": k, "value": v} for k, v in head.items()],
            "body": base64.b64encode(body).decode("ascii")})

    def evaluate(self, expression, timeout=5):
        result = self.cdp.call("Runtime.evaluate", {"expression": expression, "returnByValue": True}, timeout)
        if result.get("exceptionDetails"):
            raise AssertionError("the page threw: " + json.dumps(result["exceptionDetails"])[:600])
        return (result.get("result") or {}).get("value")

    def playing(self):
        """{"sounding": elements that play, "elements": made, "audio": the one that plays, or None, "now": the page's
        Date.now()}."""
        return self.evaluate("window.__e2e ? window.__e2e.playing() : null") or {}

    def state(self, since):
        """playing(), plus "log": the lines of the page's volume log from number `since` on (EAR)."""
        return self.evaluate("window.__e2e ? window.__e2e.state(%d) : null" % since) or {}

    def pid(self):
        return self.evaluate("globalThis.playerLive?.inspect?.()?.PID ?? null")

    def status(self):
        return self.evaluate("document.getElementById('status')?.textContent ?? null")

    def own_volume(self):
        """The page's own volume flow (player.html before #285): its gain, the Windows dB it last saw and the
        listener's level. None on a page that has no such variables, as on the page of #285, where the worker's volume
        owner keeps them (Ear reads the level there). These are the top-level `let` bindings of the page's script,
        read through the global scope. After a live swap of the page's code (LIVE.handover, M58) they would belong to
        the retired generation and go stale; the runner's worker has no update token (updates.py), so it never applies
        a new main, and only swap_page swaps the code, in the one case that does it on purpose."""
        return self.evaluate("typeof ceilingDb === 'undefined' ? null : "
                             "{ceilingDb, gainDb, lastDb, lastLevel: typeof lastLevel === 'undefined' ? null : lastLevel}")

    def wait_sounding(self, timeout=30):
        """Until an audio element of the page plays and its position moves on."""
        def moving():
            first = self.playing().get("audio")
            if not first:
                return None
            time.sleep(0.3)
            second = self.playing().get("audio")
            return second if second and second["position"] > first["position"] + 0.1 else None
        audio = live.wait_until(moving, timeout, 0.2)
        if not audio:
            raise AssertionError(f"the page did not start sounding within {timeout} s. Status: {self.status()!r}; "
                                 f"elements: {self.playing()}; answered: {self.served[-8:]}; "
                                 f"handler errors: {self.cdp.errors[-3:]}")
        return audio

    def close(self):
        if self.cdp and not self.cdp.closed:
            try:
                self.cdp.call("Page.close", timeout=3)     # the page says goodbye to the worker, as on a real close
            except Exception:
                pass
            self.cdp.close()


def swap_text(html, mark):
    """player.html with the comment `// e2e swap <mark>` added at the end of the page's code (the last script), as
    an update from main changes it: the live host runs the new code in place of the old (M58). The host's own script
    (#live-host), which a change would make the page reload, stays exactly as it was."""
    at = html.rfind("</script>")
    if at < 0 or html.rfind("<script", 0, at) < 0:
        raise AssertionError("player.html has no script whose code a swap could change")
    host = re.compile(r'<script id="live-host">.*?</script>', re.S)
    swapped = html[:at] + f"\n// e2e swap {mark}\n" + html[at:]
    old_host, new_host = host.search(html), host.search(swapped)
    if not old_host or not new_host or old_host.group(0) != new_host.group(0) or old_host.end() > at:
        raise AssertionError("the swap would change the live host's own script, and the page would reload")
    return swapped


def swap_page(page, timeline, timeout=SWAP_S):
    """Swap the page's code in place, as an update from main does: PAGE_FILE changes on disk, the worker's
    /api/ui-version with it, and the page's live host hands the old generation's state to a new one running the
    changed code (M58), with no reload, so the music and its elements carry on. Returns the file's bytes from before,
    for the case to put back once its page is closed. Fails, with the file put back, when the page has not run a new
    generation within `timeout` seconds."""
    generations = page.evaluate("globalThis.playerLive?.generations ?? null")
    if not isinstance(generations, int):
        raise AssertionError("the page has no live host whose code a swap could change")
    before = PAGE_FILE.read_bytes()
    PAGE_FILE.write_bytes(swap_text(before.decode("utf-8"), time.monotonic_ns()).encode("utf-8"))
    timeline.note("swap", generations=generations)
    swapped = live.wait_until(lambda: (page.evaluate("globalThis.playerLive?.generations ?? 0") or 0) > generations,
                              timeout, 0.25)
    if not swapped:
        PAGE_FILE.write_bytes(before)
        error = page.evaluate("globalThis.playerLive?.lastError ?? null")
        raise AssertionError(f"the page did not run the changed player.html within {timeout} s (generation "
                             f"{generations}); its live host's last error: {error!r}")
    timeline.note("swapped", generations=page.evaluate("globalThis.playerLive?.generations ?? null"))
    return before


def find_edge():
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base and (Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe").is_file():
            return Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    return None


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# x, y, width and height of the browser window: below the neutral window that front_window.py opens at
# (200, 200, 500, 200), so a mouse wheel over that window never reaches the browser (Ctrl+wheel would zoom it).
EDGE_WINDOW = (0, 440, 640, 320)


def edge_args(edge, profile, port):
    x, y, width, height = EDGE_WINDOW
    return [str(edge), f"--user-data-dir={profile}", f"--remote-debugging-port={port}", "--remote-allow-origins=*",
            # The flag the exe gives its own window (Shell.cs): the music starts without a click.
            "--autoplay-policy=no-user-gesture-required",
            "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--disable-sync",
            "--disable-component-update",
            # The page's timers run at full speed even when another window covers the browser.
            "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
            f"--window-position={x},{y}", f"--window-size={width},{height}", "about:blank"]


class Edge:
    """The runner's Edge, headed and not muted, with a fresh profile, started at the listener's integrity level."""

    def __init__(self):
        path = find_edge()
        if not path:
            raise AssertionError("no msedge.exe on the runner")
        self.profile = Path(tempfile.mkdtemp(prefix="adhd-e2e-edge-"))
        self.port = free_port()
        self.process = live.OrdinaryProcess(edge_args(path, self.profile, self.port), self.profile)
        self.stopped = False

    def stop(self):
        if self.stopped:
            return
        self.stopped = True
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.process.pid)], capture_output=True, timeout=30)
        live.wait_until(lambda: self.process.poll() is not None, 10)
        for _ in range(10):                               # the browser's last files close a moment after it ends
            shutil.rmtree(self.profile, ignore_errors=True)
            if not self.profile.exists():
                break
            time.sleep(0.5)


# ---- Windows' own record of its volume ---------------------------------------------------------------------------

class WindowsLog:
    """The lines volume_observer.py writes, read as they come: from where the file ended when this was made."""

    def __init__(self, path):
        self.path = Path(path)
        self.offset = self.path.stat().st_size if self.path.exists() else 0
        self.lines, self._rest = [], b""

    def poll(self):
        """Every line so far (new ones are read from the file)."""
        try:
            with open(self.path, "rb") as f:
                f.seek(self.offset)
                data = f.read()
        except OSError:
            return self.lines
        self.offset += len(data)
        *complete, self._rest = (self._rest + data).split(b"\n")
        for raw in complete:
            try:
                self.lines.append(json.loads(raw))
            except ValueError:
                pass
        return self.lines

    def last(self, kind):
        return next((line for line in reversed(self.poll()) if line.get("kind") == kind), None)

    def readings(self):
        """The lines that say what Windows is at: the start, every event and every re-read."""
        return [line for line in self.poll() if line.get("kind") in ("start", "event", "read")]

    def latest(self):
        """The newest reading that has its dB: {"db", "scalar", "muted", "t", ...}."""
        return next((line for line in reversed(self.readings()) if line.get("db") is not None), None)

    def at(self, moment):
        """The reading in force at `moment` (clock()), or None. A reading whose dB was not caught gives None."""
        found = None
        for line in self.readings():
            if line["t"] <= moment:
                found = line
            else:
                break
        return found

    def events(self, since, until=None):
        return [line for line in self.poll() if line.get("kind") == "event" and line["t"] >= since
                and (until is None or line["t"] <= until)]

    def seen(self, since, last=12):
        """The last `last` events and re-reads from `since` on, in the order written, for a failure message: a
        re-read is a point of Windows' timeline (db_changes) as an event is, and a list of the events alone hid one."""
        return [{key: line[key] for key in ("kind", "t", "scalar", "db", "null_context") if key in line}
                for line in self.poll() if line.get("kind") in ("event", "read") and line["t"] >= since][-last:]

    def wait_scalar(self, scalar, timeout=10):
        """The reading once Windows is at `scalar` (0..1), or None."""
        def there():
            now = self.latest()
            return now if now and abs(now["scalar"] - scalar) < 0.006 else None
        return live.wait_until(there, timeout, 0.1)

    def session(self, process, since):
        """The first "sessions" line written at or after `since` that lists an active audio session of `process`
        (e.g. "msedge.exe") on the observed endpoint, or None."""
        for line in self.poll():
            if line.get("kind") == "sessions" and line["t"] >= since and any(
                    (s.get("process") or "").lower() == process and s.get("active") for s in line.get("sessions") or []):
                return line
        return None

    def db_changes(self):
        """[(t, dB)] for every reading, in time order. A reading whose dB was not caught (Windows had moved on) gets
        the dB this endpoint showed at the same scalar elsewhere in the log, or one interpolated between the two
        nearest scalars within 0.03; otherwise None (not known)."""
        readings = sorted(self.readings(), key=lambda line: line["t"])
        known = sorted({round(line["scalar"], 4): line["db"] for line in readings if line.get("db") is not None}.items())
        changes = []
        for line in readings:
            db = line.get("db")
            if db is None:
                db = db_at_scalar(known, line["scalar"])
            changes.append((line["t"], db))
        return changes


class Observer(WindowsLog):
    """volume_observer.py running on the exe's Python for as long as this lives: one process for Windows' events
    (this log) and one for the audio sessions (`sessions`, a log of its own), so that listing the sessions never
    delays the events."""

    def __init__(self, path=WINDOWS_LOG, sessions_path=SESSIONS_LOG, timeout=30):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        super().__init__(path)
        self.sessions = WindowsLog(sessions_path)
        self.processes, self._errors = [], []
        self.errors = self._start(self.path, "events")
        self.sessions_errors = self._start(self.sessions.path, "sessions")
        start = live.wait_until(lambda: self.last("start") or self.last("error"), timeout, 0.1)
        if not start or start["kind"] != "start":
            self.stop()
            said = self.errors.read_text(encoding="utf-8", errors="replace")[-2000:] if self.errors.exists() else ""
            raise AssertionError(f"volume_observer.py did not start within {timeout} s: {start}\n{said}")
        self.start = start

    def _start(self, path, mode):
        errors = path.with_name(path.stem + ".err.log")
        handle = open(errors, "ab")
        self._errors.append(handle)
        self.processes.append(subprocess.Popen(
            [str(live.PYTHON), "-X", "utf8", "-B", str(OBSERVER_SCRIPT), str(path), str(os.getpid()), mode],
            cwd=str(live.PLAYER), stdout=subprocess.DEVNULL, stderr=handle))
        return errors

    def session(self, process, since):
        return self.sessions.session(process, since)

    def stop(self):
        for process in self.processes:
            live.stop(process)
        for handle in self._errors:
            handle.close()


def db_at_scalar(known, scalar):
    """The dB of `scalar` on an endpoint from its known [(scalar, dB)] pairs (sorted by scalar): the same scalar, or a
    straight line between the nearest below and above when both are within 0.03; None otherwise."""
    scalar = round(scalar, 4)
    below = [pair for pair in known if pair[0] <= scalar]
    above = [pair for pair in known if pair[0] >= scalar]
    if below and below[-1][0] == scalar:
        return below[-1][1]
    if below and above and scalar - below[-1][0] <= 0.03 + 1e-9 and above[0][0] - scalar <= 0.03 + 1e-9:
        (s0, d0), (s1, d1) = below[-1], above[0]
        return d0 + (d1 - d0) * (scalar - s0) / (s1 - s0)
    return None


# ---- what is heard -----------------------------------------------------------------------------------------------

def heard_db(windows_db, volume):
    """What the listener hears, in dB of the tone at full scale: Windows' dB plus the audio element's gain."""
    return windows_db + 20 * math.log10(volume) if volume > 0 else float("-inf")


def after_tap(heard, level, top=0.0):
    """Where one volume-key tap takes what is heard (R5 of #280; the owner 2026-12-08 and 2026-12-31, #354): a third
    of what is left up to the listener's level, in linear terms, never above it, and all the way when that third is
    under 1 dB (TAP_MIN_DB). At the level (within 1 dB of it, TAP_MIN_DB) the tap raises the level itself the same way
    toward `top`, Windows 100% with the gain at 0 dB; within 0.05 dB of `top` (AT_LEVEL_DB) it raises nothing."""
    if heard >= level - 1.0:
        level = top
        if heard >= top - 0.05:
            return heard
    r = 10 ** ((heard - level) / 20)
    third = min(level, level + 20 * math.log10(r + (1 - r) / 3))
    return level if third - heard < 1.0 else third


class Timeline:
    """What one case saw, in order, for its failure messages and for cache/e2e.log. "t" is seconds since the case
    began on clock()."""

    def __init__(self, name):
        self.name, self.items, self.t0 = name, [], clock()

    def note(self, what, **data):
        self.items.append(dict({"t": round(clock() - self.t0, 3), "what": what}, **data))

    def tail(self, count=30):
        return "\n".join(json.dumps(item, ensure_ascii=False) for item in self.items[-count:])

    def save(self, path=None):
        """Add what the case saw to `path` (cache/e2e.log). The cases save from a cleanup, which runs whether setUp,
        the case or tearDown failed or not."""
        path = path or CASES_LOG
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"case": self.name, "started": round(self.t0, 3)}) + "\n")
                for item in self.items:
                    f.write(json.dumps(item, ensure_ascii=False) + "\n")
        except OSError:
            pass


class ClockLink:
    """How the page's clock maps onto the test's clock (`clock()`, which the observer's lines use too).

    The page logs its changes with Date.now(): the same system wall clock, but read by the browser and cut to whole
    milliseconds. Every read of the page (`Ear.look`) gives a bound: the page read its clock at some moment between
    `before` and `after` on clock(), and its true time lay in [now, now + 1 ms), so clock() minus the page's clock lies
    in (before - now - 1 ms, after - now]. The bounds of consecutive reads are intersected into a part. If they ever
    disagree (a clock was set, or the two drift), a new part starts from that read and counts a restart.

    Each read also says how many lines the page's log had then (`total`), so every line is known to lie between two
    reads. `place` maps a line with the part of those reads: the offset of its own time, not the newest one. A line
    between two reads of different parts, where the page's clock stepped at some moment nobody saw, is mapped half
    way between the two parts' offsets, and its slack grows by half the jump."""

    def __init__(self):
        self.parts = []        # [low, high] of clock() minus the page's clock, one per stretch between restarts
        self.totals = []       # the page's log length at each read that gave one
        self.read_parts = []   # and the part of that read
        self.restarts = 0

    def add(self, before, page_ms, after, total=None):
        page = page_ms / 1000
        low, high = before - page - 0.001, after - page
        part = self.parts[-1] if self.parts else None
        if part is None or max(low, part[0]) > min(high, part[1]):
            self.restarts += part is not None
            self.parts.append([low, high])
        else:
            part[0], part[1] = max(low, part[0]), min(high, part[1])
        if total is not None:
            self.totals.append(total)
            self.read_parts.append(len(self.parts) - 1)

    def known(self):
        return bool(self.parts)

    @staticmethod
    def _offset(part):
        return (part[0] + part[1]) / 2

    @staticmethod
    def _slack(part):
        """Half the width of the bounds, plus half the millisecond that Date.now() drops."""
        return (part[1] - part[0]) / 2 + 0.0005

    def offset(self):
        return self._offset(self.parts[-1])

    def slack(self):
        """How far a page time mapped with the newest part may be off."""
        return self._slack(self.parts[-1])

    def _around(self, index):
        """The parts of the reads just before and just after line `index` of the page's log was written."""
        if index is None or not self.totals:
            return len(self.parts) - 1, len(self.parts) - 1
        k = bisect.bisect_right(self.totals, index)       # the first read that already had this line
        if k == len(self.totals):
            return self.read_parts[-1], len(self.parts) - 1
        return self.read_parts[k - 1] if k else self.read_parts[k], self.read_parts[k]

    def _pair_slack(self, first, last):
        slack = max(self._slack(self.parts[first]), self._slack(self.parts[last]))
        if first != last:
            slack += abs(self._offset(self.parts[first]) - self._offset(self.parts[last])) / 2
        return slack

    def place(self, page_ms, index=None):
        """(clock() of a page time, how far it may be off). `index`: the line's number in the page's log."""
        first, last = self._around(index)
        offset = (self._offset(self.parts[first]) + self._offset(self.parts[last])) / 2
        return page_ms / 1000 + 0.0005 + offset, self._pair_slack(first, last)

    def to_clock(self, page_ms, index=None):
        return self.place(page_ms, index)[0]

    def worst_slack(self, count):
        """The most that any of the first `count` lines of the page's log may be off once mapped."""
        if not self.parts:
            return 0.0
        pairs = {self._around(index) for index in range(count)} or {self._around(None)}
        return max(self._pair_slack(first, last) for first, last in pairs)

    def jumps(self):
        """How far the offset moved at each restart, in seconds."""
        return [abs(self._offset(b) - self._offset(a)) for a, b in zip(self.parts, self.parts[1:])]

    def describe(self):
        if not self.known():
            return "the page's clock is not linked yet"
        jumps = self.jumps()
        return (f"page clock + {self.offset():.4f} s = test clock, within {self.slack() * 1000:.1f} ms "
                f"({self.restarts} restarts" + (f", the largest moved it {max(jumps) * 1000:.1f} ms" if jumps else "")
                + ")")


def heard_timeline(windows, page_log, link, since, until):
    """What the listener heard from `since` to `until` (both clock()), at every change: [(start, end, heard)] with
    one entry for each stretch in which neither Windows nor any audio element changed, in order and without gaps.

    `windows` is WindowsLog.db_changes(); `page_log` the page's volume log (EAR), mapped onto clock() by `link`. An
    element counts while it sounds and is not muted; heard is Windows' dB plus the loudest such element's gain. heard
    is None while nothing sounds, and NaN while something sounds but Windows' dB is not known. Before its first log
    line an element is silent at volume 1, as the browser makes it."""
    db, elements, changes = None, {}, []
    for t, value in windows:
        if t <= since:
            db = value
        elif t < until:
            changes.append((t, 0, value))
    for index, line in enumerate(page_log):
        t = link.to_clock(line[0], index)
        state = (line[2], line[3], line[4])
        if t <= since:
            elements[line[1]] = state
        elif t < until:
            changes.append((t, 1, (line[1], state)))
    changes.sort(key=lambda change: change[0])

    def now():
        playing = [volume for volume, muted, sounding in elements.values() if sounding and not muted]
        if not playing:
            return None
        if db is None:
            return float("nan")
        return heard_db(db, max(playing))

    segments, start = [], since
    for t, kind, value in changes:
        if t > start:
            segments.append((start, t, now()))
            start = t
        if kind == 0:
            db = value
        else:
            elements[value[0]] = value[1]
    segments.append((start, until, now()))
    return segments


def split(segments, times):
    """The same segments, cut at each of `times` that falls inside one."""
    cuts, out = sorted(times), []
    for start, end, heard in segments:
        for t in cuts:
            if start < t < end:
                out.append((start, t, heard))
                start = t
        out.append((start, end, heard))
    return out


def runs(segments, excess, shortest=0.0):
    """The stretches of consecutive segments in which `excess(start, end, heard)` is above 0: [(start, end, most)],
    only those that last `shortest` seconds or more. Silence (None) and unknown (NaN) end a stretch."""
    found, current = [], None
    for start, end, heard in segments:
        over = None if heard is None or math.isnan(heard) else excess(start, end, heard)
        if over is not None and over > 0:
            if current and abs(current[1] - start) < 1e-9:
                current = [current[0], end, max(current[2], over)]
            else:
                if current:
                    found.append(tuple(current))
                current = [start, end, over]
        elif current:
            found.append(tuple(current))
            current = None
    if current:
        found.append(tuple(current))
    return [run for run in found if run[1] - run[0] >= shortest]


DRAIN_STEP_DB = -20 * math.log10(0.995)     # 0.0435 dB: one drain step (R2 of #280)


def drain_every_s(heard, top=None):
    """R2 (#583): the shortest time between two drain steps while what is heard is at most `heard` dB, as the flow
    itself works it out (louder drains more often). `top` is Windows' 100% in dB, the top of the endpoint's range
    (the observer's "range"); the lower of it and the flow's default TOP_DB is taken, because an endpoint whose range
    ends higher drains less often, which only makes a check built on this more lenient."""
    from volume import flow
    top = flow.TOP_DB if top is None else min(flow.TOP_DB, top)
    return flow.drain_every_ms(top - heard) / 1000
DIP_DB = 0.55                               # a dip deeper than this is a problem even when it is short
DIP_S = 1.0                                 # how long a shallower dip may last before it counts as quieter for good
PERIOD_S = 2.0                              # the stretch of sound before a check that says where it starts from
LEVEL_GAP_S = 0.5                           # two reads of the level this close: it may have changed at any moment
                                            # between them (twice Ear.READ_EVERY_S, for a slow read)


def is_known(heard):
    return heard is not None and not math.isnan(heard)


def known_share(segments, silences=()):
    """The share of the time the segments cover, outside `silences` (spans [(start, end)] in which nothing was meant
    to sound), in which what was heard is known: a number, not silence (None) or an unknown Windows dB (NaN). A check
    of a timeline in which nothing is known would pass without having checked anything."""
    total = known = 0.0
    for start, end, heard in split(segments, [t for span in silences for t in span]):
        if any(a <= start and end <= b for a, b in silences):
            continue
        total += end - start
        known += end - start if is_known(heard) else 0.0
    return known / total if total > 0 else 0.0


def steady_before(segments, since, period=PERIOD_S):
    """What was heard before `since`, where the steady check starts from: the highest level that what was heard
    reached or passed for at least half of the known time in the `period` s before `since`. A short dip (a few
    hundred ms) cannot lower it, as one sample taken inside the dip would; and a louder moment of a wrong order (tens
    of ms) cannot raise it and so hide the same fault later. A drain step in the period makes it
    at most DRAIN_STEP_DB higher, which only makes the check more lenient. None when what was heard is known for less
    than half of the period."""
    spans = [(max(start, since - period), min(end, since), heard) for start, end, heard in segments
             if is_known(heard) and min(end, since) > max(start, since - period)]
    known = sum(end - start for start, end, _ in spans)
    if known < period / 2:
        return None
    held = 0.0
    for start, end, heard in sorted(spans, key=lambda span: -span[2]):
        held += end - start
        if held >= known / 2:
            return heard


def steady_problems(segments, first, since, shortest, top=None):
    """What is wrong with what was heard while nobody touched anything, from `since`, when what was heard was
    `first` dB: only the drain may be heard (R2 of #280), and the player never moves Windows by itself (R4, #442). A
    list of sentences, empty when it kept steady:
    - louder: it rose above `first` + 0.05 dB for `shortest` s or more;
    - a deep dip: it fell more than DIP_DB below `first` minus the drain so far minus 0.1 dB;
    - quieter for good: it stayed below `first` minus the drain so far minus 0.1 dB for DIP_S or more. A dip of a
      wrong order (Windows read before the gain the page plays, or the other way round) is allowed while it is short.
    The drain so far is DRAIN_STEP_DB for every drain_every_s(first, top) begun, at the end of the stretch (the drain may
    take a step at any moment, the first one at once; what is heard only falls, so its interval only grows)."""
    every = drain_every_s(first, top)

    def floor(t):
        return first - DRAIN_STEP_DB * ((t - since) // every + 1) - 0.1

    problems = []
    for start, end, most in runs(segments, lambda a, b, heard: heard - first - 0.05, shortest):
        problems.append(f"louder: {most + 0.05:+.2f} dB above where it started for {(end - start) * 1000:.0f} ms, "
                        f"{start - since:.3f} s in")
    for start, end, most in runs(segments, lambda a, b, heard: floor(b) - DIP_DB - heard, shortest):
        problems.append(f"a deep dip: {most + DIP_DB:.2f} dB below where it should be for "
                        f"{(end - start) * 1000:.0f} ms, {start - since:.3f} s in")
    for start, end, most in runs(segments, lambda a, b, heard: floor(b) - heard, DIP_S):
        problems.append(f"quieter for good: {most:.2f} dB below where it should be for {end - start:.2f} s, "
                        f"{start - since:.3f} s in")
    return problems


def level_in_force(levels, start, end, gap=LEVEL_GAP_S):
    """The listener's level for the stretch from `start` to `end`, which holds no reading (`above_the_level` cuts the
    timeline at every reading), from the player's readings [(t, dB)]: the last reading at or before `start`. The
    level may have changed at any moment between two reads, so when the first reading at or after `end` came within
    `gap` s of that one (or of `start`, before the first reading), the higher of the two counts. None when there is
    no reading to go by."""
    readings = [(t, v) for t, v in levels if v is not None]
    before = [(t, v) for t, v in readings if t <= start][-1:]
    after = [(t, v) for t, v in readings if t >= end][:1]
    values = [v for _, v in before]
    if after and after[0][0] - (before[0][0] if before else start) <= gap:
        values.append(after[0][1])
    return max(values) if values else None


def above_the_level(segments, levels, gestures, shortest, tolerance=0.05):
    """The stretches in which what was heard rose above the listener's level in force (`level_in_force`, at every
    reading of it) by more than `tolerance` dB for `shortest` s or more, outside `gestures`, the spans [(start, end)]
    in which the listener's own hand made it louder and the level had not settled yet: [(start, end, most)]."""
    edges = [t for span in gestures for t in span] + [t for t, v in levels if v is not None]

    def excess(start, end, heard):
        if any(a <= start and end <= b for a, b in gestures):
            return 0
        level = level_in_force(levels, start, end)
        return 0 if level is None else heard - level - tolerance

    return runs(split(segments, edges), excess, shortest)


CALLBACK_MOST_S = 0.025     # the most the timeline allows for Windows calling the observer late (`Ear.callback_s`)


def too_late(delays):
    """The measured delays whose allowance (twice the delay) would pass CALLBACK_MOST_S."""
    return [delay for delay in delays if 2 * delay > CALLBACK_MOST_S]


def late_error(late, count):
    """The error for delays that `too_late` found among `count` measured ones."""
    return (f"Windows called the observer up to {max(late) * 1000:.1f} ms after {len(late)} of {count} of the harness's "
            f"own sets: the timeline would have to leave out stretches up to twice that, more than the "
            f"{CALLBACK_MOST_S * 1000:.0f} ms it allows, and a louder moment that short would pass unseen")


def callback_delays(sets, events):
    """How long after each of the harness's own sets of the Windows volume Windows called the observer: for each
    [percent, before, after] of `hand_steps` (clock() just before and just after SetMasterVolumeLevelScalar), the
    first of the observer's `events` at that scalar from `before` on and before the next set began, as its "t"
    minus `before`. That is the most the event's "t" can be late, the time the set itself took included. A set that
    left the volume where it was makes no event and gives no delay."""
    delays = []
    for k, (percent, before, _after) in enumerate(sets):
        until = sets[k + 1][1] if k + 1 < len(sets) else before + 1.0
        match = next((e for e in events if before <= e["t"] < until and abs(e["scalar"] - percent / 100) < 0.006),
                     None)
        if match:
            delays.append(match["t"] - before)
    return delays


def owner_leads(body, pid):
    """Whether an answer of GET /api/volume/state says that the volume owner (#285) leads the page `pid` and hears it:
    lead true, leadPid that page, audible true. Its levelDb alone may be the one it kept while it followed, after the
    last case's page closed, so a case that starts on it may tap before the owner leads its own page."""
    if not isinstance(body, dict):
        return False
    state = body.get("state") if isinstance(body.get("state"), dict) else body
    return state.get("lead") is True and state.get("leadPid") == pid and state.get("audible") is True


class Ear:
    """What the listener hears and the level they set, read by the harness (see the module's docstring)."""

    GAP_S = 0.1          # how long Windows' events get to reach the observer's file before a reading is trusted
    CALLBACK_S = 0.005   # the least the timeline allows for Windows calling the observer late (its "t" is late)
    READ_EVERY_S = 0.25  # how often `wait` reads the page and the level

    def __init__(self, observer, page, timeline, level_from=None, delays=()):
        self.observer, self.page, self.timeline = observer, page, timeline
        self.link, self.page_log, self.levels = ClockLink(), [], []
        self.delays = list(delays)       # how late Windows called the observer after the harness's own sets
        if level_from is None:
            # The volume owner of #285 answers this route; today's worker answers 404. #285's contract: an empty
            # or missing token answers at once (level() relies on that); the longer wait here only keeps a slow
            # first answer from passing for "no owner".
            status = live.api("/api/volume/state?token=", timeout=12)[0]
            level_from = "owner" if status is not None and status != 404 else "page"
        self.level_from = level_from

    def windows(self):
        return self.observer.latest()

    def look(self):
        """One read of the page: what plays, and the new lines of its volume log. Links the page's clock, and reads
        the listener's level too, so that readings of it are as dense as the reads of the page."""
        before = clock()
        state = self.page.state(len(self.page_log)) or {}
        after = clock()
        if state.get("total", len(self.page_log)) < len(self.page_log):
            raise AssertionError(f"the page reloaded during the case: its volume log has {state['total']} lines, "
                                 f"{len(self.page_log)} were read before")
        if state.get("now") is not None:
            self.link.add(before, state["now"], after, state.get("total"))
        self.page_log.extend(state.get("log") or [])
        self.levels.append((clock(), self._level()))
        return state, before, after

    def wait(self, seconds):
        """Wait `seconds`, reading the page and the level every READ_EVERY_S on the way."""
        end = clock() + max(0.0, seconds)
        while True:
            left = end - clock()
            if left <= 0:
                return
            if left > 0.05:
                self.look()
            time.sleep(max(0.0, min(self.READ_EVERY_S, end - clock())))

    def heard(self, tries=8):
        """Windows' dB at the moment the playing element's volume was read, plus that volume in dB; None while
        nothing plays. A reading during which Windows changed is dropped and taken again."""
        for _ in range(tries):
            state, before, after = self.look()
            audio = state.get("audio")
            if not audio:
                self.timeline.note("heard", playing=False)
                return None
            time.sleep(self.GAP_S)
            first, last = self.observer.at(before - 0.03), self.observer.at(after + 0.03)
            if first is not None and first is last and first.get("db") is not None and not audio["muted"]:
                value = heard_db(first["db"], audio["volume"])
                self.timeline.note("heard", windows=first["db"], scalar=first["scalar"], volume=round(audio["volume"], 6),
                                   heard=round(value, 3))
                return value
        self.timeline.note("heard", unsteady=True)
        return None

    def _level(self):
        if self.level_from == "owner":
            status, body = live.api("/api/volume/state?token=", timeout=3)
            if status is None:
                raise AssertionError("GET /api/volume/state?token= did not answer within 3 s: the volume owner (#285) "
                                     "must answer an empty token at once")
            body = body if isinstance(body, dict) else {}
            return body.get("levelDb", (body.get("state") or {}).get("levelDb"))
        return (self.page.own_volume() or {}).get("ceilingDb")

    def leads(self, pid):
        """Whether the player's volume flow leads the page `pid` audibly: the volume owner says so (`owner_leads`);
        the page's own flow (before #285) always leads its page. Notes the owner's answer in the timeline."""
        if self.level_from != "owner":
            return True
        body = live.api("/api/volume/state?token=", timeout=3)[1]
        state = body.get("state", body) if isinstance(body, dict) else {}
        state = state if isinstance(state, dict) else {}
        leads = owner_leads(body, pid)
        self.timeline.note("lead", pid=pid, lead=state.get("lead"), leadPid=state.get("leadPid"),
                           audible=state.get("audible"), leads=leads)
        return leads

    def level(self):
        """The listener's level in dB as the player keeps it, or None while it has none."""
        value = self._level()
        self.levels.append((clock(), value))
        self.timeline.note("level", source=self.level_from, level=value)
        return value

    def callback_s(self):
        """How late the timeline allows Windows to call the observer: CALLBACK_S, or twice the worst delay measured
        after the harness's own sets if that is more, but never more than CALLBACK_MOST_S. `shortest` refuses to
        check with a delay that would need more."""
        return min(CALLBACK_MOST_S, max([self.CALLBACK_S] + [2 * delay for delay in self.delays]))

    def shortest(self):
        """The shortest stretch the timeline can tell from a wrong order of the two clocks: the most any line of the
        page's log may be off once mapped, plus how late Windows may call the observer. Fails when one measured
        delay needs more than CALLBACK_MOST_S: one late call (the hand's process held up between its clock and its
        set, say) would otherwise widen what the whole case leaves out."""
        late = too_late(self.delays)
        if late:
            raise AssertionError(late_error(late, len(self.delays)))
        return self._shortest()

    def _shortest(self):
        return self.link.worst_slack(len(self.page_log)) + self.callback_s()

    def describe_clocks(self):
        """The clocks line of a failure message and of cache/e2e.log. Never fails: it is part of other failures."""
        measured = (f"Windows called the observer at most {max(self.delays) * 1000:.2f} ms after the harness's own "
                    f"sets ({len(self.delays)} measured)" if self.delays else
                    "Windows' delay in calling the observer was not measured")
        late = too_late(self.delays)
        if late:
            measured += f", {len(late)} of them too late for the timeline"
        return (f"{self.link.describe()}; {measured}; stretches shorter than {self._shortest() * 1000:.1f} ms are "
                "left out")

    def segments(self, since, until=None):
        """heard_timeline from `since` to `until` (clock(); by default now), with the page's newest lines and
        Windows' lines up to now."""
        until = clock() if until is None else until
        self.look()
        time.sleep(self.GAP_S)
        return heard_timeline(self.observer.db_changes(), self.page_log, self.link, since, until)


# ---- keys, mouse and hand -----------------------------------------------------------------------------------------

class Mouse:
    """The mouse, moved and turned with SetCursorPos and SendInput as a real one would, so Raw Input sees it."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        class UNION(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", UNION)]

        self._ctypes, self._wintypes, self._INPUT, self._UNION, self._MOUSEINPUT = ctypes, wintypes, INPUT, UNION, MOUSEINPUT
        user32 = self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        user32.FindWindowW.restype = user32.WindowFromPoint.restype = user32.GetAncestor.restype = wintypes.HWND
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.WindowFromPoint.argtypes = (wintypes.POINT,)
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))

    def over(self, title):
        """Put the pointer at the middle of the window with this title; returns (x, y)."""
        window = self._user32.FindWindowW(None, title)
        if not window:
            raise AssertionError(f"no window {title!r}")
        rect = self._wintypes.RECT()
        self._user32.GetWindowRect(window, self._ctypes.byref(rect))
        x, y = (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
        self._user32.SetCursorPos(x, y)
        return x, y

    def owner_at(self, x, y):
        """The process id of the top-level window under (x, y)."""
        window = self._user32.GetAncestor(self._user32.WindowFromPoint(self._wintypes.POINT(x, y)), 2)   # GA_ROOT
        pid = self._wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(window, self._ctypes.byref(pid))
        return pid.value

    def wheel(self, clicks):
        """Turn the wheel by `clicks` notches (negative: towards the user)."""
        event = self._INPUT(type=0, u=self._UNION(mi=self._MOUSEINPUT(mouseData=(clicks * 120) & 0xFFFFFFFF,
                                                                     dwFlags=0x0800)))       # MOUSEEVENTF_WHEEL
        if self._user32.SendInput(1, self._ctypes.byref(event), self._ctypes.sizeof(self._INPUT)) != 1:
            raise OSError(f"SendInput refused the wheel (error {self._ctypes.get_last_error()})")


def hand_steps(points):
    """Another program moves the Windows volume as a hand on the slider would: for each (percent, seconds) of
    `points`, set that percent, then wait that long. With no event context (GUID_NULL), in one process of the exe's
    Python, so the waits are what they say. Returns [percent, before, after] for every set: clock() just before and
    just after it, for `callback_delays`."""
    return live.bundled(
        "import time\n"
        "sys.path.append(%r)\n"
        "from volume_observer import clock\n"
        "from pycaw.pycaw import AudioUtilities\n"
        "endpoint = AudioUtilities.GetSpeakers().EndpointVolume\n"
        "sets = []\n"
        "for percent, wait in %r:\n"
        "    before = clock()\n"
        "    endpoint.SetMasterVolumeLevelScalar(percent / 100.0, None)\n"
        "    sets.append([percent, before, clock()])\n"
        "    time.sleep(wait)\n"
        "print(json.dumps(sets))" % (str(HERE), [(float(percent), float(wait)) for percent, wait in points]))


def measure_callback(observer, rounds=5, share=0.8):
    """Windows' delay in calling the observer, measured with sets of the harness's own: 52% and back to 50%, `rounds`
    times, before the player starts. Returns the delays in seconds (`callback_delays`). Fails when Windows reported
    fewer than `share` of the sets (then the hand and the observer may not watch one endpoint, and every case would
    run on the default allowance), or when one came later than the timeline allows (CALLBACK_MOST_S)."""
    sets = hand_steps([(52, 0.15), (50, 0.15)] * rounds)
    time.sleep(0.3)                                 # Windows' last events reach the observer's file
    events = observer.events(sets[0][1] - 0.01)
    delays = callback_delays(sets, events)
    if len(delays) < share * len(sets):
        raise AssertionError(f"Windows reported {len(delays)} of the {len(sets)} sets the class made to measure how "
                             f"late it calls the observer, fewer than {share:.0%}: do the hand and the observer watch "
                             f"the same endpoint? Its events then: {events[-12:]}")
    late = too_late(delays)
    if late:
        raise AssertionError(late_error(late, len(delays)))
    return delays


def ramp(start, end, steps=10, seconds=1.0):
    """The points of hand_steps for a hand that moves the Windows volume from `start` to `end` percent in `steps`
    sets over `seconds`."""
    return [(start + (end - start) * k / steps, seconds / steps) for k in range(1, steps + 1)]


# ---- the player ----------------------------------------------------------------------------------------------------

def player_processes(fragment):
    """Process ids of the unpacked player's programs whose command line contains `fragment`."""
    script = ("Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and "
              "$_.ExecutablePath.ToLower().StartsWith('%s') -and $_.CommandLine -like '*%s*' } | "
              "ForEach-Object { $_.ProcessId }" % (str(live.EXE_DIR).lower().replace("'", "''"), fragment))
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                         timeout=60).stdout
    return [int(word) for word in out.split() if word.isdigit()]


def start_player(wait=150):
    """Start the exe's worker the way the CI smoke test does (`--no-window --wait`), but at the listener's integrity
    level, and wait until it answers and its keys listen. Returns /api/ping's answer (with the worker's pid)."""
    before = len(live.keys_log_lines())
    # The worker must not start an installation on the runner. The exe takes the environment of this process when
    # it starts (OrdinaryProcess passes none of its own), so the variable is set only around the start.
    with live.no_install():
        exe = live.OrdinaryProcess([str(live.EXE), "--no-window", "--wait", str(wait)], live.EXE_DIR)
    ping = live.wait_until(lambda: live.api("/api/ping", timeout=2)[1], wait + 15, 0.5)
    if not ping:
        live.stop(exe)
        shell = live.PLAYER / "shell.log"
        tail = shell.read_text(encoding="utf-8", errors="replace").splitlines()[-20:] if shell.exists() else []
        raise AssertionError("the exe's worker did not answer within %d s. shell.log ends:\n%s" % (wait, "\n".join(tail)))
    try:
        exe.wait(30)                              # --no-window ends once the worker answers
    except subprocess.TimeoutExpired:
        pass
    if not live.wait_until(lambda: any("keys started" in line for line in live.keys_log_lines()[before:]), 30):
        raise AssertionError("the worker did not start the keys:\n" + "\n".join(live.keys_log_lines()[-20:]))
    return ping
