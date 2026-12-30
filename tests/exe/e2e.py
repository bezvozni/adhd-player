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
- The runner's worker has no tracks, so the harness answers /api/next, /api/track and /api/audio itself (Fetch
  interception) with steady tones, ranges included (`Tracks`). Every other request, /api/event, /api/cmd and the
  volume routes among them, reaches the real worker.
- The readers do not take the player's word where Windows or the browser can tell (`Ear`): the Windows volume comes
  from Windows' own change events (volume_observer.py, `Observer`), the gain from the volume of the audio element
  that plays (found through the page's `Audio` constructor, not through its variables), and what is heard is their
  sum in dB. Only the listener's level exists nowhere else, so it is read from the player: GET /api/volume/state's
  levelDb once the volume owner of #285 answers that route, otherwise the page's own `ceilingDb`.

Everything Windows-only is imported or started inside functions: on Linux this module imports, and
tests/exe/test_e2e.py checks the parts that need no Windows.
"""
import base64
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
import urllib.parse
import urllib.request
from pathlib import Path

from tests.exe import live

HERE = Path(__file__).resolve().parent
OBSERVER_SCRIPT = HERE / "volume_observer.py"
# The workflow copies the player's cache/*.log into the run's artifact and prints the end of each in the job log.
WINDOWS_LOG = live.PLAYER / "cache" / "e2e-windows.log"
CASES_LOG = live.PLAYER / "cache" / "e2e.log"
VOLUME_STORE = "adhd-player.volume-flow"      # where the page keeps its gain and level (player.html, volume flow)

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
    """One DevTools protocol session over a WebSocket. `call` waits for its answer; events go to the handler set with
    `on`, run on the reader thread."""

    def __init__(self, url, timeout=10):
        import websocket
        # suppress_origin: the browser refuses a DevTools connection that sends an Origin it does not allow.
        self.ws = websocket.create_connection(url, timeout=timeout, suppress_origin=True, enable_multithread=True)
        self.ws.settimeout(None)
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
                    slot[1] = message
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

    def call(self, method, params=None, timeout=10):
        number, slot = next(self.ids), [threading.Event(), None]
        with self.lock:
            self.waiting[number] = slot
        self.ws.send(json.dumps({"id": number, "method": method, "params": params or {}}))
        if not slot[0].wait(timeout):
            raise TimeoutError(f"DevTools {method}: no answer within {timeout} s")
        if slot[1] is None:
            raise ConnectionError(f"DevTools {method}: the connection closed")
        if "error" in slot[1]:
            raise RuntimeError(f"DevTools {method}: {slot[1]['error']}")
        return slot[1].get("result") or {}

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


# Runs in the page before any of its scripts: every `new Audio()` the page makes is remembered, so the test finds
# the element that plays without reading the page's variables. The element itself is untouched, unlike the visual
# suite's ear (sound.mjs), which routes it through Web Audio: here the sound goes to the sound card as in the player.
EAR = r"""
(() => {
  if (window.__e2e) return;
  const Native = window.Audio, made = [];
  window.Audio = function (...args) { const audio = new Native(...args); made.push(audio); return audio; };
  window.Audio.prototype = Native.prototype;
  window.__e2e = {
    playing() {
      const on = made.filter((a) => !a.paused && !a.ended && a.readyState >= 2);
      const a = on[0];
      return { sounding: on.length, elements: made.length,
               audio: a ? { volume: a.volume, muted: a.muted, position: a.currentTime, src: a.currentSrc } : null };
    },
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


class Page:
    """The player page in one browser tab, driven over the DevTools protocol, with its tracks answered by `tracks`."""

    PATHS = ("/api/next", "/api/track", "/api/audio")

    def __init__(self, port, tracks, store=None, timeout=30):
        self.tracks, self.served, self.cdp = tracks, [], None
        base = f"http://127.0.0.1:{port}"
        if not live.wait_until(lambda: http_json(base + "/json/version"), timeout, 0.25):
            raise AssertionError(f"the browser opened no DevTools port {port} within {timeout} s")
        targets = live.wait_until(lambda: [t for t in http_json(base + "/json/list") or []
                                           if t.get("type") == "page" and t.get("webSocketDebuggerUrl")], 10, 0.25)
        if not targets:
            raise AssertionError("the browser has no tab to drive: " + json.dumps(http_json(base + "/json/list")))
        target = next((t for t in targets if t.get("url") == "about:blank"), targets[0])
        self.cdp = Cdp(target["webSocketDebuggerUrl"])
        self.cdp.on("Fetch.requestPaused", self._paused)
        self.cdp.call("Page.enable")
        self.cdp.call("Page.addScriptToEvaluateOnNewDocument", {"source": EAR + (seed_script(store) if store else "")})
        self.cdp.call("Fetch.enable", {"patterns": [{"urlPattern": live.URL + path + "*", "requestStage": "Request"}
                                                    for path in self.PATHS]})
        self.cdp.call("Page.navigate", {"url": live.URL + "/"})

    def _paused(self, params):
        request = params.get("request") or {}
        url = urllib.parse.urlsplit(request.get("url", ""))
        wanted = {k.lower(): v for k, v in (request.get("headers") or {}).items()}.get("range")
        status, head, body = self.tracks.answer(url.path, urllib.parse.parse_qs(url.query), wanted)
        self.served.append([round(time.time(), 3), url.path + ("?" + url.query if url.query else ""), wanted, status])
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
        """{"sounding": elements that play, "elements": made, "audio": the one that plays, or None}."""
        return self.evaluate("window.__e2e ? window.__e2e.playing() : null") or {}

    def pid(self):
        return self.evaluate("globalThis.playerLive?.inspect?.()?.PID ?? null")

    def status(self):
        return self.evaluate("document.getElementById('status')?.textContent ?? null")

    def own_volume(self):
        """The page's own volume flow (player.html before #285): its gain, the Windows dB it last saw and the
        listener's level. None on a page that has no such variables."""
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
        """The reading in force at `moment` (time.time()), or None. A reading whose dB was not caught gives None."""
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

    def wait_scalar(self, scalar, timeout=10):
        """The reading once Windows is at `scalar` (0..1), or None."""
        def there():
            now = self.latest()
            return now if now and abs(now["scalar"] - scalar) < 0.006 else None
        return live.wait_until(there, timeout, 0.1)


class Observer(WindowsLog):
    """volume_observer.py running on the exe's Python for as long as this lives."""

    def __init__(self, path=WINDOWS_LOG, timeout=30):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        super().__init__(path)
        self.errors = self.path.with_name(self.path.stem + ".err.log")
        self._errors = open(self.errors, "ab")
        self.process = subprocess.Popen([str(live.PYTHON), "-X", "utf8", "-B", str(OBSERVER_SCRIPT), str(self.path),
                                         str(os.getpid())], cwd=str(live.PLAYER), stdout=subprocess.DEVNULL,
                                        stderr=self._errors)
        start = live.wait_until(lambda: self.last("start") or self.last("error"), timeout, 0.1)
        if not start or start["kind"] != "start":
            self.stop()
            said = self.errors.read_text(encoding="utf-8", errors="replace")[-2000:] if self.errors.exists() else ""
            raise AssertionError(f"volume_observer.py did not start within {timeout} s: {start}\n{said}")
        self.start = start

    def stop(self):
        live.stop(self.process)
        self._errors.close()


# ---- what is heard -----------------------------------------------------------------------------------------------

def heard_db(windows_db, volume):
    """What the listener hears, in dB of the tone at full scale: Windows' dB plus the audio element's gain."""
    return windows_db + 20 * math.log10(volume) if volume > 0 else float("-inf")


def after_tap(heard, level):
    """Where one volume-key tap takes what is heard (the Alt+C rule, the owner 2026-12-08; R5 of #280): a third of
    what is left up to the listener's level, in linear terms, and never above it."""
    r = 10 ** ((heard - level) / 20)
    return min(level, level + 20 * math.log10(r + (1 - r) / 3))


class Timeline:
    """What one case saw, in order, for its failure messages and for cache/e2e.log."""

    def __init__(self, name):
        self.name, self.items, self.t0 = name, [], time.time()

    def note(self, what, **data):
        self.items.append(dict({"t": round(time.time() - self.t0, 3), "what": what}, **data))

    def tail(self, count=30):
        return "\n".join(json.dumps(item, ensure_ascii=False) for item in self.items[-count:])

    def save(self, path=CASES_LOG):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"case": self.name, "started": round(self.t0, 3)}) + "\n")
                for item in self.items:
                    f.write(json.dumps(item, ensure_ascii=False) + "\n")
        except OSError:
            pass


class Ear:
    """What the listener hears and the level they set, read by the harness (see the module's docstring)."""

    GAP_S = 0.1          # how long Windows' events get to reach the observer's file before a reading is trusted

    def __init__(self, observer, page, timeline, level_from=None):
        self.observer, self.page, self.timeline = observer, page, timeline
        if level_from is None:
            level_from = "owner" if live.api("/api/volume/state?token=", timeout=3)[0] == 200 else "page"
        self.level_from = level_from

    def windows(self):
        return self.observer.latest()

    def heard(self, tries=8):
        """Windows' dB at the moment the playing element's volume was read, plus that volume in dB; None while
        nothing plays. A reading during which Windows changed is dropped and taken again."""
        for _ in range(tries):
            before = time.time()
            audio = self.page.playing().get("audio")
            after = time.time()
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

    def level(self):
        """The listener's level in dB as the player keeps it, or None while it has none."""
        if self.level_from == "owner":
            status, body = live.api("/api/volume/state?token=", timeout=3)
            body = body if isinstance(body, dict) else {}
            value = body.get("levelDb", (body.get("state") or {}).get("levelDb"))
        else:
            value = (self.page.own_volume() or {}).get("ceilingDb")
        self.timeline.note("level", source=self.level_from, level=value)
        return value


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


def hand_ramp(start, end, steps=10, seconds=1.0):
    """Another program moves the Windows volume as a hand on the slider would: `steps` sets from `start` to `end`
    percent over `seconds`, with no event context (GUID_NULL). Returns the times of the first and the last set."""
    return live.bundled(
        "import time\n"
        "from pycaw.pycaw import AudioUtilities\n"
        "endpoint = AudioUtilities.GetSpeakers().EndpointVolume\n"
        "times = []\n"
        "for k in range(1, %d + 1):\n"
        "    endpoint.SetMasterVolumeLevelScalar((%r + (%r - %r) * k / %d) / 100.0, None)\n"
        "    times.append(time.time())\n"
        "    time.sleep(%r)\n"
        "print(json.dumps([times[0], times[-1]]))" % (steps, start, end, start, steps, seconds / steps))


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
    os.environ["MUSIC_NO_INSTALL"] = "1"     # the worker must not start an installation on the runner
    before = len(live.keys_log_lines())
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
