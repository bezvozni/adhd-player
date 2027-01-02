# -*- coding: utf-8 -*-
"""The player's local HTTP server: http://127.0.0.1:8791, the page plus a JSON API.

It runs as a thread of the worker (music.py worker), so it is always up. Each endpoint is one small function in the
route tables below; the work itself is done by the module named in it (player: the queue and what happened,
page_bus: commands to the page, volume_events: Windows volume, updates, accounts, drive_audio, ...).
Only the player's own page and programs on this machine get an answer; another web page gets 403 (Handler._from_player).

  GET  /                  the page (uncached, so an edit shows at once)
  GET  /video             YouTube's player for the track card, framed from localhost (app/video.html)
  GET  /api/next          committed queue plus reserve; view=1 adds trust, v identifies the current track,
                          recent=<id,...> the tracks the page played last (left out, #392), held=<id,...> the
                          spares it holds beyond its options (left out, #478)
  POST /api/event         {queue_id, videoId, kind: start|end|early|alt_x|unplayable:*|unheard|stalled, pos, dur, ...}
  POST /api/rate          {videoId, rating: LIKE|DISLIKE[, dwell|pos, dur]}
  GET  /api/cmd           the page's long-poll for key commands (25 s); POST sends one to the active page
  GET  /api/audio         the audio bytes, with Range
  GET  /api/volume/state  the volume owner's state for the page: answers at once for an empty or old token, else
                          holds the request until the state changes (10 s); 404 when no owner runs
  POST /api/volume/page   the page's volume report {pid, gen, protocol, sounding, appliedGainDb, moment, store}
  GET  /api/track-media   v, artist, title, duration: the track's video, live video, lyrics and Genius notes
                          (track_media; what is missing is looked up in the background, listed in "pending")
  ... and the rest in GET_ROUTES / POST_ROUTES. The Windows volume belongs to the worker's volume owner
  (volume/owner.py, ADR-0009): the volume routes ask it and never touch Windows on a request thread.
"""
import json
import math
import mimetypes
import re
import sqlite3
import subprocess
import threading
import time
import webbrowser
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import player_paths
import codex_planner
import desktop
import drive_audio
import ffmpeg_tool
import guest_catalog
import jev_mood
import local_audio
import music
import page_bus
import player
import recommendation_archive
import resource_usage
import start_timing
import track_media
import updates
import volume_events
from volume import owner as volume_owner

PORT = player_paths.PORT
WORKER_STARTED = time.monotonic()   # worker.run() sets it to the process start before the server opens (#89)
PLAYER_ORIGINS = (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}")
LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")
LOOPBACK_HOST = re.compile(r"(127\.0\.0\.1|localhost|\[::1\])(:\d+)?", re.IGNORECASE)

PAGE_FILE = Path(music.HERE, "player.html")
# 04.12: installable app window (PWA). No service worker and no-store everywhere: the window always shows the
# current player.html, so a change is visible after a reload.
APP_DIR = Path(music.HERE, "app")
APP_FILES = {"manifest.webmanifest": "application/manifest+json", "icon.svg": "image/svg+xml",
             "icon-192.png": "image/png", "icon-512.png": "image/png"}
VIDEO_PAGE = APP_DIR / "video.html"   # GET /video: YouTube's player for the track card (#266), framed from localhost


def ui_version():
    """Changes whenever player.html changes on disk (an edit, or an update pulled from main), except while a worker
    update holds the page: then the version of the page the old worker keeps serving (updates.page_snapshot, #455)."""
    held = updates.page_snapshot()
    return held["page"][0] if held else updates.file_version(PAGE_FILE)


# UI blocks: parts of the page kept in their own files (ui/<name>.js). The page loads each one and loads it again
# when its version here changes, so one block is replaced without re-running the rest of the page code.
UI_DIR = Path(music.HERE, "ui")
UI_BLOCK = re.compile(r"^/ui/([a-z0-9-]+)\.js$")


def ui_blocks():
    """Name -> version of every block file; a version changes when the file does, except while a worker update holds
    the page (then the blocks the old worker keeps serving)."""
    held = updates.page_snapshot()
    if held:
        return {name: version for name, (version, _data) in held["blocks"].items()}
    found = {}
    for path in sorted(Path(UI_DIR).glob("*.js")):
        version = updates.file_version(path)
        if version:
            found[path.stem] = version
    return found


def app_file(name):
    """The bytes of app/<name> the page gets: while a worker update holds the page, the old ones (#455)."""
    held = updates.page_snapshot()
    if held:
        return held["app"].get(name)
    try:
        return (APP_DIR / name).read_bytes()
    except OSError:
        return None


def ui_block(name):
    """The bytes of ui/<name>.js the page gets, or None: while a worker update holds the page, the old ones."""
    held = updates.page_snapshot()
    if held:
        return (held["blocks"].get(name) or (None, None))[1]
    path = Path(UI_DIR) / (name + ".js")
    try:
        return path.read_bytes() if path.is_file() else None
    except OSError:
        return None


def _local_origin(origin):
    """Requests from the player page, the exe's title bar (no Origin) or a local script; never another web page.
    A sandboxed frame or a data: page sends Origin "null", so "null" is another web page too."""
    return origin in (None, "") + PLAYER_ORIGINS


def _read_only_db():
    """A read-only connection to the music database, so a busy writer never delays the page."""
    uri = Path(music.DB).resolve().as_uri() + "?mode=ro"
    return closing(sqlite3.connect(uri, uri=True, timeout=1))


# ---------------- sign-ins for the exe's tray menu ----------------

_accounts_cache = {"at": 0.0, "youtube": None}


def account_states(qs=None):
    """Sign-ins the tray menu shows: Google Drive (the saved login), YouTube Music (music Firefox profile cookies).
    qs: the poll's query; the exe names itself in it (exe: its pid, webview: the folder of its WebView2 profiles), so
    the load below counts the exe and its window too (#253). An older exe sends no query."""
    if qs and qs.get("exe"):
        resource_usage.exe_reported(qs["exe"][0], (qs.get("webview") or [""])[0])
    if drive_audio.AUTH.get("reconnecting"):
        drive = "reconnecting"
    elif drive_audio.AUTH.get("client_required"):
        drive = "needs-client"   # the last sign-in found no OAuth client to sign in with (dev/drive-connection.md)
    elif not drive_audio.CONFIG.exists():
        drive = "none"
    else:
        drive = drive_audio.auth_state()
    import accounts
    now = time.time()
    try:
        saved_at = Path(accounts.SAVED).stat().st_mtime
    except OSError:
        saved_at = 0.0
    # Reading Firefox's cookie store is not free: once a minute is enough, or at once after the exe saved a sign-in.
    if now - _accounts_cache["at"] > 60 or saved_at != _accounts_cache.get("saved_at"):
        _accounts_cache["saved_at"] = saved_at
        try:
            _accounts_cache["youtube"] = bool(accounts.status().get("youtube_music"))
        except Exception:
            _accounts_cache["youtube"] = None
        _accounts_cache["at"] = now
    # 2026-12-08: the tray tooltip also shows what the player costs the computer.
    load = resource_usage.snapshot() or {}

    def whole(value):
        return round(value) if isinstance(value, (int, float)) else None
    tool = ffmpeg_tool.status()
    return {"drive": drive, "youtube": _accounts_cache["youtube"], "firefox": bool(desktop.firefox_path()),
            "ffmpeg": tool["state"], "ffmpeg_version": tool.get("version") or "", "ffmpeg_source": tool.get("source") or "",
            "cpu": whole(load.get("cpu_percent")), "cpu_peak": whole(load.get("cpu_peak")),
            "ram_mib": whole(load.get("ram_mib"))}


def drive_login():
    """Renew the Drive login, or make the first one when this folder has no login yet."""
    if drive_audio.CONFIG.exists():
        return drive_audio.reconnect()
    try:
        drive_audio.STATUS.unlink()   # a consent URL left by an earlier attempt must not be opened
    except OSError:
        pass
    threading.Thread(target=drive_audio.connect, daemon=True).start()
    for _ in range(60):   # the sign-in writes Google's consent URL to its status file; open it in the browser
        time.sleep(0.5)
        try:
            state = json.loads(drive_audio.STATUS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if state.get("url"):
            webbrowser.open(state["url"])
            return True
        if state.get("state") in ("authorization_failed", "configured", "client_required"):
            break
    return False


# ---------------- audio ----------------

def serve_local_file(h, path):
    """Send a local audio file, honouring a byte Range (seeking asks for the rest of the file)."""
    size = path.stat().st_size
    try:
        start, end, partial = local_audio.byte_range(h.headers.get('Range'), size)
    except ValueError:
        h.send_response(416)
        h.send_header('Content-Range', f'bytes */{size}')
        h.end_headers()
        return
    h.send_response(206 if partial else 200)
    h.send_header('Content-Type', mimetypes.guess_type(path.name)[0] or 'application/octet-stream')
    h.send_header('Content-Length', str(end - start + 1))
    h.send_header('Accept-Ranges', 'bytes')
    if partial:
        h.send_header('Content-Range', f'bytes {start}-{end}/{size}')
    h.end_headers()
    try:
        with path.open('rb') as audio:
            audio.seek(start)
            remaining = end - start + 1
            while remaining:
                block = audio.read(min(65536, remaining))
                if not block:
                    break
                h.wfile.write(block)
                remaining -= len(block)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        pass  # seeking/next cancels the preceding Range request


def _cloud_source(cloud):
    """Where a Drive recording's bytes will come from: RAM, the disk cache, or a download inside this request."""
    try:
        return "ram" if drive_audio.RAM.contains(cloud) else "disk" if drive_audio.on_disk(cloud) else "drive"
    except (KeyError, TypeError):
        return "drive"


def get_audio(h, qs):
    """The track's audio: from the Drive archive through RAM, or from a local file while Drive is not primary.
    The start record joins how long the bytes took to be ready, and where they came from (issue #287)."""
    vid = (qs.get('v') or [''])[0]
    note = start_timing.begin("audio", vid)
    try:
        with _read_only_db() as con:
            cloud = drive_audio.lookup(con, vid)
            path = None if cloud or drive_audio.primary(con) else local_audio.audio_path(con, vid)
    except sqlite3.Error:
        start_timing.end(note, "index-failed")
        return h._send(503, '{"error":"audio index unavailable"}')
    if cloud:
        source = _cloud_source(cloud)
        try:
            data = drive_audio.RAM.get(cloud['name'], cloud['file_id'], cloud['size'], cloud['sha256'])
        except (OSError, ValueError, subprocess.TimeoutExpired):
            start_timing.end(note, source + "-failed")
            return h._send(503, '{"error":"Drive audio unavailable"}')
        start_timing.end(note, source)
        return drive_audio.serve(h, data, cloud['name'], local_audio.byte_range)
    start_timing.end(note, "local" if path else "missing")
    if not path:
        return h._send(404, '{"error":"audio not ready"}')
    return serve_local_file(h, path)


# ---------------- GET ----------------

def get_page(h, qs):
    held = updates.page_snapshot()   # while a worker update holds the page, the page the old worker fits (#455)
    if held and held["page"][1] is not None:
        return h._send(200, held["page"][1], "text/html")
    return h._send(200, PAGE_FILE.read_text(encoding="utf-8"), "text/html")


def get_ping(h, qs):
    """Root and pid: the exe tells its own worker from one started elsewhere. loaded_sha: the commit this worker
    started with, for the restart helper's health check (#330 step 14)."""
    return h._json({"ok": True, "root": music.HERE, "pid": music.os.getpid(), "loaded_sha": updates.loaded()})


def get_next(h, qs):
    try:
        n = int(qs['n'][0]) if 'n' in qs else None
    except ValueError:
        return h._send(400, '{"error":"n must be a whole number"}')
    note = start_timing.begin("next")   # the start record joins the worker's own time for it (issue #287)
    try:
        recent = [v for v in qs.get('recent', [''])[0].split(',') if v and len(v) <= 128][:player.RECENT_MAX]
        held = [v for v in qs.get('held', [''])[0].split(',') if v and len(v) <= 128][:player.HELD_MAX]
        tracks = player.next_tracks(n, current=qs.get('v', [''])[0], view='view' in qs, explore='explore' in qs,
                                    settled=qs.get('settled') == ['1'], recent=recent, held=held)
    finally:
        start_timing.end(note)
        player.first_pick_answered()   # answered, or failed: from now on /api/stats may collect its numbers
    return h._json(tracks)


def _archive_stall(con):
    """drive_archive.stalled (issue #430); an alarm that cannot be read never costs the rest of the usage answer."""
    try:
        return recommendation_archive.stall(con)
    except Exception:
        return None


def get_jev_usage(h, qs):
    try:
        with _read_only_db() as con:
            usage = jev_mood.usage(con)
            usage['codex'] = codex_planner.usage(con)
            drive = drive_audio.archive_rate(con)
            usage['drive_tracks'] = drive['tracks']
            usage['drive_archive'] = dict(drive, auth=drive_audio.auth_state(),
                                          reconnecting=bool(drive_audio.AUTH.get('reconnecting')),
                                          needs_client=bool(drive_audio.AUTH.get('client_required')),
                                          stalled=_archive_stall(con))
            usage['ffmpeg'] = ffmpeg_tool.status()
    except sqlite3.Error:
        return h._send(503, '{"error":"usage unavailable"}')
    return h._json(usage)


def _seen_db(qs):
    seen = volume_events.number((qs.get("db") or [""])[0])
    return seen if seen is not None and math.isfinite(seen) else None


def get_volume(h, qs):
    """An older page's look at the Windows volume: read on the owner's thread (or here, while no owner runs)."""
    owner = volume_owner.running()
    return h._json(owner.fresh_read() if owner else volume_events.current())


TRACK_KEY = re.compile(r"[A-Za-z0-9:_-]{1,64}")   # a YouTube id or another platform's (sp:..., tt:...)
TRACK_TEXT_MAX = 300


def get_track_media(h, qs):
    """What the track block shows about the current track (track_media.lookup): answered from the cache at once."""
    v, artist, title, duration = (
        (qs.get(key) or [""])[0] for key in ("v", "artist", "title", "duration"))
    if not TRACK_KEY.fullmatch(v):
        return h._send(400, '{"error":"v must be a track id"}')
    if len(artist) > TRACK_TEXT_MAX or len(title) > TRACK_TEXT_MAX:
        return h._send(400, '{"error":"artist and title must be at most 300 characters"}')
    try:
        seconds = float(duration) if duration else 0.0
    except ValueError:
        seconds = math.nan
    if not (math.isfinite(seconds) and seconds >= 0):
        return h._send(400, '{"error":"duration must be a number of seconds"}')
    return h._json(track_media.lookup(v, artist, title, seconds or None))


def get_cmd(h, qs):
    """The page's long poll for key commands. `playing=1`: its music sounds now, so an update the listener asked for
    that restarts the worker waits for the end of the track (page_bus.sounding, updates.apply, issue #108), and the
    page takes the keys from a page that holds them only by polling (#521). `skim=shown` or `skim=hidden`: the page
    can skim through tracks, and its window shows or not (#545, page_bus.send_held). `caps`, `paused`, `ahead_s`,
    `left_s`, `pos_s`: the page's report (#596, page_bus.report); the answer's `start_paused` tells a page that starts
    after an update the module made in the listener's pause to start paused (U19, updates.start_paused). `start=1`:
    a page that was left in the listener's pause asks that as it starts, and is answered at once (#599)."""
    pid = (qs.get("pid") or ["?"])[0]
    _take_report(pid, qs)
    sounds = (qs.get("playing") or [""])[0] == "1"
    if sounds:
        page_bus.sounding(pid)
    skim = (qs.get("skim") or [""])[0]
    # The page can skim, and whether its window shows (#544, #545); a poll without it withdraws the claim.
    page_bus.skim_view(pid, skim == "shown" if skim in ("shown", "hidden") else None)
    asks_start = (qs.get("start") or [""])[0] == "1"
    command = (page_bus.poll_command(pid, timeout=0, sounds=sounds) if asks_start
               else page_bus.poll_command(pid, sounds=sounds))
    stamps = command if isinstance(command, dict) else {"cmd": command}   # a key's press and receipt times (#445)
    return h._json({"cmd": stamps.get("cmd"), "at": stamps.get("at"), "got": stamps.get("got"),
                    "start_paused": updates.start_paused()})


def get_volume_wait(h, qs):
    """An older page keeps this open; it returns as soon as the Windows volume differs from what the page last saw.
    Only a page from before the owner asks it, so the owner hears of that page first (a swap in place to older code)."""
    owner = volume_owner.running()
    if owner:
        owner.older_page('wait')
        return h._json(owner.wait_windows(_seen_db(qs), 10.0))
    return h._json(volume_events.wait_volume_change(_seen_db(qs)))


def get_volume_state(h, qs):
    """The page's long poll for the volume owner's state (gain, level, Windows, lead). 404 tells a page that no owner
    runs (an older worker), so it plays its stored gain on its own."""
    owner = volume_owner.running()
    if owner is None:
        return h._send(404, '{"error":"no volume owner"}')
    return h._json(owner.wait_state((qs.get("token") or [""])[0][:80]))


GET_ROUTES = {
    "/": get_page,
    "/api/ping": get_ping,
    "/api/update": lambda h, qs: h._json(updates.status()),
    "/api/accounts": lambda h, qs: h._json(account_states(qs)),
    "/api/ffmpeg": lambda h, qs: h._json(ffmpeg_tool.status()),
    "/api/ui-version": lambda h, qs: h._json({"v": ui_version()}),
    "/api/ui-blocks": lambda h, qs: h._json(ui_blocks()),
    "/api/guest": lambda h, qs: h._json({'tracks': guest_catalog.tracks()}),
    "/api/audio": get_audio,
    "/api/next": get_next,
    "/api/track": lambda h, qs: h._json(player.track_info((qs.get("v") or [""])[0])),
    "/api/track-media": get_track_media,
    "/api/stats": lambda h, qs: h._json(player.stats(fresh=(qs.get("fresh") or [""])[0] == "1")),
    "/api/jev-usage": get_jev_usage,
    "/api/downloads": lambda h, qs: h._json(local_audio.download_progress()),
    "/api/resources": lambda h, qs: h._json(resource_usage.snapshot()),
    "/api/volume": get_volume,
    "/api/volume-wait": get_volume_wait,
    "/api/volume/state": get_volume_state,
    "/api/cmd": get_cmd,
    "/api/alive": lambda h, qs: h._json(page_bus.alive()),
}


# ---------------- POST ----------------
# A handler returns what _send returned when it answered itself; None means a plain {"ok": true}.

def post_guest_active(h, body):
    if h.headers.get('Origin') not in PLAYER_ORIGINS:
        return h._send(403, '{"error":"player origin required"}')
    pid = body.get('pid') if isinstance(body, dict) else None
    if not isinstance(pid, str) or not music.re.fullmatch(r'[A-Za-z0-9_-]{1,80}', pid):
        return h._send(400, '{"error":"invalid player id"}')
    page_bus.set_active(pid)


def post_update(h, body):
    if not _local_origin(h.headers.get("Origin")):
        return h._send(403, '{"error":"player origin required"}')
    if isinstance(body, dict) and isinstance(body.get("settings"), dict):
        updates.save_settings(body["settings"])
        updates.auto()
    action = body.get("action") if isinstance(body, dict) else None
    result = updates.check() if action == "check" else updates.apply() if action == "apply" else updates.status()
    return h._json(result)


def post_drive_login(h, body):
    """"Drive: login expired" in the page: renew it in the browser."""
    if not _local_origin(h.headers.get("Origin")):
        return h._send(403, '{"error":"player origin required"}')
    threading.Thread(target=drive_login, daemon=True).start()


def post_ffmpeg(h, body):
    """The listener's answer about ffmpeg (the page's status row, the tray menu): update the system one, put a
    separate copy into the player's folder, or keep what is there. The work runs in the background."""
    if not _local_origin(h.headers.get("Origin")):
        return h._send(403, '{"error":"player origin required"}')
    action = body.get("action") if isinstance(body, dict) else None
    if action not in ffmpeg_tool.ACTIONS:
        return h._send(400, '{"error":"unknown action"}')
    threading.Thread(target=ffmpeg_tool.choose, args=(action,), daemon=True).start()


def post_youtube_login(h, body):
    """The exe's tray menu: sign in to YouTube Music in the music Firefox."""
    if not _local_origin(h.headers.get("Origin")):
        return h._send(403, '{"error":"player origin required"}')
    _accounts_cache["at"] = 0.0
    ok = desktop.open_signin("https://music.youtube.com", music.PROFILE, fallback=False)
    return h._json({"ok": ok, "error": "" if ok else "firefox not found"}, 200 if ok else 409)


def _take_report(pid, fields, whole=True):
    """The page's report (#596), which never stops the poll, the event or what follows them."""
    try:
        page_bus.report(pid, page_bus.parse_report(fields), whole=whole)
    except Exception as error:
        music.log(f"player: page report ignored: {type(error).__name__}: {error}"[:200])


def post_bye(h, body):
    """The page closed: forget it at once, so the keys can open a new one. Its final report goes with it (#596)."""
    try:
        fields = page_bus.parse_report(body)
    except Exception:   # a report never keeps a closed page from being forgotten
        fields = {}
    page_bus.forget(body.get("pid"), fields)
    return h._send(200, "{}")


def post_event(h, body):
    # Every event the page sends names its kind; without one player.on_event would fail half way or write a junk
    # row into plays, so it gets a 400 and nothing is written (issue #248).
    kind = body.get("kind")
    if not isinstance(kind, str) or not kind.strip():
        return h._send(400, '{"error":"kind must be a non-empty string"}')
    if body.get("pid"):   # an event may carry the page's report, such as a pause (#596)
        _take_report(body["pid"], body, whole=False)
    if kind == "start" and isinstance(body.get("pid"), str) and body["pid"]:
        page_bus.set_active(body["pid"])
        page_bus.sounding(body["pid"])   # a new page's first poll went out before its music (#108)
    # Acknowledging a move or a start means the next bet can already see it.
    player.on_event(body)


def post_cmd(h, body):
    """A command from the keys. The volume commands go to the volume owner, whose answer says "volume": "owner" and
    what it did; the held skip key's skimstart and skimstop go to a page that can skim, or as a pause (#545); every
    other command goes to the active page. Each one keeps a worker update from its quiet moment
    for a few seconds (updates.quiet)."""
    page_bus.key_command()
    owner = volume_owner.running()
    if owner and body.get("cmd") in volume_owner.COMMANDS:
        try:
            parsed = volume_owner.parse_command(body)
        except ValueError as error:
            return h._json({"error": str(error), "volume": "owner"}, 400)
        status, answer = owner.command(parsed)
        return h._json(answer, status)
    # When the keys pressed it (at) and when the worker got it (got), in ms since the epoch: the page judges a quick
    # second tap by the press times, never by when the commands reach it (issue #445), and logs both delays.
    stamps = {"got": int(time.time() * 1000)}
    at = body.get("at")
    if isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at):
        stamps["at"] = int(at)
    if body.get("cmd") in page_bus.HELD:
        # The held skip key (#545): the answer says what went to the page, so the keys' corner label can say when
        # the hold paused, and a keys process finds that this worker knows skimstart.
        held = page_bus.send_held(body["cmd"], stamps)
        if held is None:
            return h._send(409, '{"error":"no player page open"}')
        return h._json({"ok": True, "to": held[0], "shown": held[1]})
    if not page_bus.send(body.get("cmd"), stamps):
        return h._send(409, '{"error":"no player page open"}')


def post_startup(h, body):
    """Time from opening the page to the first sound: one log line per page."""
    if isinstance(body, dict) and isinstance(body.get("ms"), (int, float)):
        music.log(f"player: first sound {int(body['ms'])} ms after the page opened, "
                  f"worker up {int(time.monotonic() - WORKER_STARTED)} s ({str(body.get('videoId') or '')[:40]})")


def post_volume_page(h, body):
    """The page's volume report; queued for the owner's thread, answered at once."""
    owner = volume_owner.running()
    if owner is None:
        return h._send(404, '{"error":"no volume owner"}')
    try:
        report = volume_owner.parse_report(body)
    except ValueError as error:
        return h._json({"error": str(error)}, 400)
    owner.page_report(report)


def post_volume(h, body):
    """An older page sets the Windows volume. While the owner leads it sets nothing (the flow owns Windows then) and
    answers what Windows is; while it follows the set runs on the owner's thread."""
    try:
        parsed = volume_events.parse_set(body)
    except ValueError as error:
        return h._json({"error": str(error)}, 400)
    owner = volume_owner.running()
    if owner is None:
        return h._json(volume_events.set_volume(body))
    answer, did_set = owner.legacy_set(parsed)
    if did_set and "level" in parsed and parsed["videoId"] and not parsed["silent"] and answer["volume"] is not None:
        volume_events.record_volume_change(parsed["videoId"], answer["volume"])
    return h._json(answer)


def post_start_timing(h, body):
    """The page's record of the silence before a track start, or of a stall after it: one worker log line
    (start_timing.py, issues #287 and #371).
    It opens no database and takes no music._lock, so a busy worker never holds the beacon up."""
    now, up = time.time(), time.monotonic() - WORKER_STARTED   # WORKER_STARTED is monotonic (#89)
    # A stall of a track that had sounded (issue #371) comes the same way, with kind 'stall'.
    # A skip key command the page got (issue #445) too, with kind 'key', and a video of the track card (#497), 'video',
    # and how the window drew a change of track (#569), 'frames'.
    kind = body.get("kind") if isinstance(body, dict) else None
    line = (start_timing.stall(body, up) if kind == "stall" else start_timing.key(body, up) if kind == "key"
            else start_timing.video(body, up) if kind == "video" else start_timing.frames(body, up) if kind == "frames"
            else start_timing.record(body, now, up))
    if line is None:
        return h._send(400, '{"error":"not a start record"}')
    music.log(line)


def post_volume_event(h, body):
    """An older page's like. While the owner leads the flow makes the likes itself, so this one is dropped (a newer
    page meeting an older worker would otherwise like twice)."""
    try:
        event = volume_events.parse_event(body)
    except ValueError as error:
        return h._json({"error": str(error)}, 400)
    if event is None:
        return None
    owner = volume_owner.running()
    if owner and owner.snapshot()["lead"]:
        return h._json({"ok": True, "recorded": False})
    threading.Thread(target=volume_events.record_volume_change, daemon=True,
                     args=(event["videoId"], event["level"], event["direction"], event["pos"], event["queue_id"])).start()


def in_background(target):
    """A POST handler that answers at once and does the work in a thread."""
    return lambda h, body: threading.Thread(target=target, args=(body,), daemon=True).start()


# The largest POST body the worker reads. Every client sends a few kilobytes at most (an event's played segments are
# the longest); a bigger Content-Length gets a 413 without its body being read (issue #248).
MAX_POST_BYTES = 1 << 20

POST_ROUTES = {
    "/api/guest-active": post_guest_active,
    "/api/update": post_update,
    "/api/drive-login": post_drive_login,
    "/api/ffmpeg": post_ffmpeg,
    "/api/youtube-login": post_youtube_login,
    "/api/bye": post_bye,
    "/api/event": post_event,
    "/api/rate": in_background(player.on_rate),
    "/api/cmd": post_cmd,
    "/api/volume": post_volume,
    "/api/volume/page": post_volume_page,
    "/api/startup": post_startup,
    "/api/start-timing": post_start_timing,
    "/api/volume-event": post_volume_event,
}


# ---------------- slow answers in the worker log ----------------
# An answer slower than SLOW_S, or one that failed, leaves one line in worker.log (issue #288), so a client that saw a
# 2 s answer can tell whether the worker spent those seconds. Its clock starts when the handler starts: time spent
# before (accepting the connection, starting its thread) still shows only on the client's side.

SLOW_S = 1.0
SLOW_EVERY = 10.0   # at most one line per method, path and outcome in this many seconds; the next counts the rest
# The page's long polls (key commands, the volume owner's state) and the audio bodies last as long as the client keeps
# them open. So the time to the audio's headers (a Drive recording loads into RAM before them) is not timed here either.
NOT_TIMED = {("GET", "/api/cmd"), ("GET", "/api/volume-wait"), ("GET", "/api/volume/state"), ("GET", "/api/audio")}
_slow = {}          # (method, path, failed) -> [time.monotonic() of its last line, answers left out since]
_slow_guard = threading.Lock()


def answer_path(path, routes):
    """The path a line names: a route's own, '/app/*' or '/ui/*' for the page's files, '(no route)' for any other
    path. So the lines, and the rate limit's table, only ever hold a fixed set of paths."""
    if path in routes or path == "/video":
        return path
    if path.startswith("/app/"):
        return "/app/*"
    if path.startswith("/ui/"):
        return "/ui/*"
    return "(no route)"


def note_slow(method, path, started, now=None, failed=""):
    """One worker.log line for an answer slower than SLOW_S or one that failed (failed: the exception's type), at most
    one per method, path and outcome every SLOW_EVERY s: 'server: slow GET /api/ping 2370 ms (+1 more)'. A failure
    right after a slow line on the same path is still written. It names only the method, the path without its query
    string (answer_path), the time and counts: never a track id, a title or the exception's message (worker.err keeps
    the traceback). A slow or failed /api/next adds what it waited for (player.next_timing). started and now are
    time.monotonic() values."""
    now = time.monotonic() if now is None else now
    if (method, path) in NOT_TIMED or (now - started <= SLOW_S and not failed):
        return
    with _slow_guard:
        last = _slow.setdefault((method, path, failed), [None, 0])
        if last[0] is not None and now - last[0] < SLOW_EVERY:
            last[1] += 1
            return
        more, last[:] = last[1], [now, 0]
    line = f"server: {'failed' if failed else 'slow'} {method} {path} {round((now - started) * 1000)} ms"
    line += f", {failed}" if failed else ""
    line += f" (+{more} more)" if more else ""
    if path == "/api/next" and (steps := player.next_timing()):
        line += ": " + steps
    try:
        music.log(line)
    except OSError:
        pass   # a log that cannot be written must not change the answer


@contextmanager
def timed(method, path, started):
    """Around one route: its answer leaves a line in worker.log when slow or failed (note_slow)."""
    failed = ""
    try:
        yield
    except Exception as error:
        failed = type(error).__name__
        raise
    finally:
        note_slow(method, path, started, failed=failed)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def parse_request(self):
        """Runs before every do_* method: a request from another web page gets 403 here, before any route acts."""
        if not super().parse_request():
            return False
        if self._from_player():
            return True
        self.close_connection = True
        self._send(403, '{"error":"player origin required"}')
        return False

    def _from_player(self):
        """The player page or a program on this machine (the exe and the keys send no Origin), never another web page:
        - Host must name this machine, so a page whose own name resolves here (DNS rebinding) is refused;
        - a browser marks a request from another site with Sec-Fetch-Site, also a plain GET that has no Origin.
          Only opening the page itself in a window (a link to http://127.0.0.1:8791/ in the README) may come from
          another site: the page runs as itself, and that site can neither frame it nor read it. And /video may be
          framed: the player at 127.0.0.1 frames it from localhost, which a browser calls another site. It is a fixed
          page without any data, and its frame-ancestors lets only this machine's pages hold it;
        - Origin, when sent, must be the page itself on this server's port: not a foreign site, not "null"."""
        host = self.headers.get("Host")
        if host is not None and not LOOPBACK_HOST.fullmatch(host):
            return False
        opens_page = (self.command == "GET" and urlparse(self.path).path == "/"
                      and self.headers.get("Sec-Fetch-Mode") == "navigate"
                      and self.headers.get("Sec-Fetch-Dest") == "document")
        frames_video = (self.command == "GET" and urlparse(self.path).path == "/video"
                        and self.headers.get("Sec-Fetch-Mode") == "navigate"
                        and self.headers.get("Sec-Fetch-Dest") == "iframe")
        if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none") and not (opens_page or frames_video):
            return False
        origin = self.headers.get("Origin")
        if origin in (None, ""):
            return True
        ports = {PORT, self.server.server_address[1]}
        return origin in {f"http://{name}:{port}" for name in LOOPBACK_NAMES for port in ports}

    def _send(self, code, body, ctype="application/json", headers=()):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype if ctype.startswith("image/png") else ctype + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(b)
        return code

    def _json(self, value, code=200):
        return self._send(code, json.dumps(value, ensure_ascii=False))

    def do_GET(self):
        started = time.monotonic()
        u = urlparse(self.path)
        with timed("GET", answer_path(u.path, GET_ROUTES), started):
            if u.path.startswith("/app/") and u.path[5:] in APP_FILES:
                data = app_file(u.path[5:])
                if data is None:
                    return self._send(404, '{"error":"not found"}')
                return self._send(200, data, APP_FILES[u.path[5:]])
            if u.path == "/video":
                port = self.server.server_address[1]
                mine = " ".join(f"http://{name}:{port}" for name in ("127.0.0.1", "localhost"))
                data = app_file(VIDEO_PAGE.name)
                if data is None:
                    return self._send(404, '{"error":"not found"}')
                return self._send(200, data, "text/html", [("Content-Security-Policy", f"frame-ancestors {mine}")])
            block = UI_BLOCK.match(u.path)
            data = ui_block(block.group(1)) if block else None
            if data is not None:
                return self._send(200, data, "text/javascript")
            route = GET_ROUTES.get(u.path)
            if route is None:
                return self._send(404, '{"error":"not found"}')
            return route(self, parse_qs(u.query))

    def do_POST(self):
        # A malformed request gets a 400; an exception here would drop the connection without any answer.
        started = time.monotonic()
        u = urlparse(self.path)
        with timed("POST", answer_path(u.path, POST_ROUTES), started):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0:   # rfile.read(-1) would wait for the client to close the connection
                return self._send(400, '{"error":"invalid Content-Length"}')
            if length > MAX_POST_BYTES:   # answered before reading: rfile.read(n) would allocate or wait for n bytes
                self.close_connection = True   # the unread body must not be parsed as the next request
                return self._send(413, '{"error":"body too large"}')
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, RecursionError):   # not JSON, not UTF-8, or nested too deep
                body = None
            if not isinstance(body, dict):   # the handlers read its fields with body.get(...)
                return self._send(400, '{"error":"body must be a JSON object"}')
            route = POST_ROUTES.get(u.path)
            if route is None:
                return self._send(404, '{"error":"not found"}')
            sent = route(self, body)
            return self._send(200, '{"ok":true}') if sent is None else sent


class Server(ThreadingHTTPServer):
    # The accept loop needs the GIL for each connection, so a busy worker leaves a burst waiting in the listen queue
    # (the page's six plus the keys or the exe window). socketserver's default of 5 dropped the rest: Linux retries
    # after 1 s, Windows answers with a reset (#293).
    request_queue_size = 128


def open_server():
    return Server(("127.0.0.1", PORT), Handler)


def serve(server=None):
    server = server or open_server()
    threading.Thread(target=resource_usage.monitor, args=(music.DB, music.HERE), daemon=True,
                     name='music-resource-sampler').start()
    # 2026-12-08: the queue's Drive tracks go to disk while they wait, nearest first.
    threading.Thread(target=drive_audio.fill_forever, args=(music.DB,), daemon=True, name='drive-disk-fill').start()
    server.serve_forever()
