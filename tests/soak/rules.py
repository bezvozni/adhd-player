"""What counts as a finding in the live player's events (#565): one rule per thing a listener notices.

Each rule looks at one event and returns the measured value when the event breaks it, else None. A rule marked
`once` is a finding the first time it breaks (the music stood still, or the player got louder than the listener's
level); any other is a finding when it broke REPEAT times within WINDOW_H hours, so one slow moment of a busy PC is
no issue. The limits follow what the listener hears and the playback guard's limits
(tests/visual/playback/guard.mjs); never raise one to keep a finding quiet: fix the player, or ask the owner.

findings() is pure: events in, findings out, tested offline in tests/soak/test_soak.py.
"""
import statistics

REPEAT = 3
WINDOW_H = 24
EXCERPTS = 8

SKIP_CAUSES = ("alt_x", "early", "undo", "restore")
KEY_ACTIONS = ("skip", "restore", "later", "skim", "undo", "pause", "stop")


def _skip_silence(e):
    if e["kind"] == "start" and e.get("cause") in SKIP_CAUSES and e.get("ended") == "playing":
        return e.get("silence_ms") if (e.get("silence_ms") or 0) > 500 else None


def _end_silence(e):
    if e["kind"] == "start" and e.get("cause") == "end" and e.get("ended") == "playing":
        return e.get("silence_ms") if (e.get("silence_ms") or 0) > 1500 else None


def _stall(e):
    if e["kind"] == "stall":
        return e.get("stall_ms") if (e.get("stall_ms") or 0) > 150 else None


def _no_start(e):
    if e["kind"] == "no_start":
        return 0


def _slow_key(e):
    if e["kind"] == "key" and e.get("did") in KEY_ACTIONS and isinstance(e.get("press_ms"), int):
        return e["press_ms"] if e["press_ms"] > 250 else None


def _late_worker_key(e):
    # A press the exe's window had already handed the page, which the worker held on to: the listener did not wait
    # for it, but the worker's path is what the keys fall back on when the window cannot take a press.
    if e["kind"] == "key" and e.get("did") == "twin" and isinstance(e.get("to_worker_ms"), int):
        return e["to_worker_ms"] if e["to_worker_ms"] > 1000 else None


def _keys_unanswered(e):
    if e["kind"] == "keys" and e["outcome"] == "no_answer":
        return e["ms"]


def _keys_refused(e):
    if e["kind"] == "keys" and e["outcome"] == "error":
        return e["ms"]


def _keys_slow(e):
    if e["kind"] == "keys" and e["outcome"] == "ok":
        return e["ms"] if e["ms"] > 1000 else None


def _skip_frames(e):
    if e["kind"] == "frames" and e.get("cause") in ("skip", "restore") and e.get("shown") == "true":
        return e.get("worst_ms") if (e.get("worst_ms") or 0) > 100 else None


def _late_video(e):
    if e["kind"] == "video" and e.get("ended") == "shown":
        return e.get("playing_ms") if (e.get("playing_ms") or 0) > 5000 else None


def _failed_video(e):
    if e["kind"] == "video" and e.get("ended") == "failed":
        return e.get("end_ms") or 0


def _slow_next(e):
    if e["kind"] == "slow" and e["route"] == "/api/next":
        return e["ms"] if e["ms"] > 5000 else None


def _slow_event(e):
    if e["kind"] == "slow" and e["route"] == "/api/event":
        return e["ms"] if e["ms"] > 2000 else None


def _database(e):
    if e["kind"] == "database":
        return 0


def _heard_silence(e):
    if e["kind"] == "heard_silence":
        return e["ms"]


def _louder(e):
    if e["kind"] == "volume" and isinstance(e.get("gainDb"), (int, float)):
        return round(e["gainDb"], 2) if e["gainDb"] > 0.01 else None


# key: (title for the issue, what the listener notices, the rule, unit, once)
RULES = {
    "skip-silence": ("A skip was silent for over half a second",
                     "After a skip the next track must sound at once (dev/SPEC.md H10); these skips were silent "
                     "for longer than 500 ms (`silence_ms` of `player: start`).", _skip_silence, "ms", False),
    "end-silence": ("The next track started over 1.5 s after a track ended",
                    "A track that ends must hand over to the next one without a gap the listener waits through "
                    "(`silence_ms` of `player: start`, cause `end`).", _end_silence, "ms", False),
    "stall": ("A playing track stood still",
              "A playing track must never stall (H10); it stood still for longer than 150 ms (`player: stall`).",
              _stall, "ms", True),
    "no-start": ("A track's audio did not start",
                 "The page gave up on a track whose audio never started (`player: stalled, its audio did not "
                 "start`); the listener hears silence until the next one.", _no_start, "", False),
    "slow-key": ("A key press reached the page late",
                 "A press of the skip key must act at once; these took longer than 250 ms from the press to the "
                 "page (`press_ms` of `player: key`).", _slow_key, "ms", False),
    "late-worker-key": ("The worker held key presses for over a second",
                        "The exe's window handed these presses to the page at once, but the worker's copy took over "
                        "a second to arrive (`to_worker_ms` of a `twin`): when the window cannot take a press, the "
                        "listener waits that long.", _late_worker_key, "ms", False),
    "keys-unanswered": ("The worker did not answer a key",
                        "The keys got no answer from the worker for a press within their wait (`keys.log`).",
                        _keys_unanswered, "ms", False),
    "keys-refused": ("The worker refused a key press",
                     "The worker answered a press of the keys with an error, such as no player page open "
                     "(`keys.log`).", _keys_refused, "ms", False),
    "keys-slow": ("The worker answered keys after over a second",
                  "The worker took more than a second to answer a press of the keys (`keys.log`).",
                  _keys_slow, "ms", False),
    "skip-frames": ("The window stuttered on a skip",
                    "The window must draw the new track smoothly; a frame took longer than 100 ms after these skips "
                    "(`worst_ms` of `player: frames`).", _skip_frames, "ms", False),
    "late-video": ("A track's video came on over 5 s late",
                   "The card's video played more than 5 s after its frame was made (`playing_ms` of "
                   "`player: video`).", _late_video, "ms", False),
    "failed-video": ("A track's video failed to play",
                     "YouTube said the card's video cannot play (`ended=failed` of `player: video`).",
                     _failed_video, "ms", False),
    "slow-next": ("Choosing the next tracks took over 5 s",
                  "`/api/next` answered after more than 5 s; when the queue runs dry, the listener waits for it "
                  "(`server: slow GET /api/next`).", _slow_next, "ms", False),
    "slow-event": ("The worker took over 2 s to take the page's events",
                   "`/api/event` answered after more than 2 s (`server: slow POST /api/event`).", _slow_event,
                   "ms", False),
    "database": ("The worker hit database errors",
                 "The worker or the recommendations failed on the database (often a lock held too long).",
                 _database, "", False),
    "heard-silence": ("The player went silent while it said it played",
                      "The player's sound on Windows (its audio session's peak meter) stayed silent for seconds "
                      "while the volume owner said the page was sounding.", _heard_silence, "ms", False),
    "louder": ("The player's gain went above 0 dB",
               "The player must never be louder than the listener's level (the gain stays at or under 0 dB, "
               "AGENTS.md section 7, Volume).", _louder, "dB", True),
}


# The order in which new findings become issues when there are more than a pass files: what the listener hears first.
PRIORITY = ("stall", "no-start", "heard-silence", "skip-silence", "louder", "slow-key", "end-silence",
            "keys-unanswered", "late-worker-key", "skip-frames", "slow-next", "slow-event", "keys-slow",
            "database", "keys-refused", "late-video", "failed-video")


# Findings that an open issue written by a person already covers: the watcher tells its numbers there instead of
# opening a second issue. Drop an entry when its issue closes for good.
KNOWN = {
    "slow-next": 370,         # The worker answers quickly while it picks the next track
    "slow-event": 370,
    "keys-slow": 370,
    "late-worker-key": 370,
    "skip-frames": 576,       # Smooth the change-of-track animation in the listener's window
}


def _rank(finding):
    key = finding["key"]
    return (PRIORITY.index(key) if key in PRIORITY else len(PRIORITY), key)


def exception_rule(e):
    """A traceback in worker.err: one finding per exception type and place."""
    return f"exception-{e['error']}-{e['site']}".replace(":", "-").replace(".py", "")


def findings(events, now, window_h=WINDOW_H, repeat=REPEAT):
    """The findings among `events` of the last `window_h` hours before `now`: dicts with the rule's key, title,
    why, count, worst and median value, first and last time, and the excerpts an issue quotes (the worst ones and
    the latest)."""
    hits = {}
    for e in events:
        if e["t"] < now - window_h * 3600 or e["t"] > now + 60:
            continue
        if e["kind"] == "exception":
            key = exception_rule(e)
            hits.setdefault(key, (f"The worker raised {e['error']}",
                                  f"The worker raised {e['error']} at `{e['site']}` (`worker.err`; its message is "
                                  "left out, it may name a track).", "", False, []))[4].append((0, e))
            continue
        for key, (title, why, rule, unit, once) in RULES.items():
            value = rule(e)
            if value is not None:
                hits.setdefault(key, (title, why, unit, once, []))[4].append((value, e))
    found = []
    for key, (title, why, unit, once, seen) in hits.items():
        if len(seen) < (1 if once else repeat):
            continue
        values = [v for v, _ in seen]
        worst = sorted(seen, key=lambda pair: -pair[0])[:EXCERPTS // 2]
        latest = [pair for pair in seen[-EXCERPTS:] if pair not in worst][-(EXCERPTS - len(worst)):]
        shown = sorted(worst + latest, key=lambda pair: pair[1]["t"])
        found.append({"key": key, "title": title, "why": why, "unit": unit, "count": len(seen),
                      "worst": max(values), "median": statistics.median(values),
                      "first": seen[0][1]["t"], "last": seen[-1][1]["t"], "once": once,
                      "times": [pair[1]["t"] for pair in seen],
                      "excerpts": [pair[1]["text"] for pair in shown]})
    return sorted(found, key=_rank)


def _percentile(values, share):
    values = sorted(values)
    return values[min(len(values) - 1, int(round(share * (len(values) - 1))))] if values else None


def summary(events, now, window_h=WINDOW_H):
    """The numbers a person reads to see how the player does: counts and the median and 95th percentile of each
    measure over the last `window_h` hours."""
    recent = [e for e in events if now - window_h * 3600 <= e["t"] <= now + 60]
    def measure(kind, field, test=lambda e: True):
        values = [e[field] for e in recent if e["kind"] == kind and isinstance(e.get(field), (int, float)) and test(e)]
        return {"n": len(values), "median": _percentile(values, 0.5), "p95": _percentile(values, 0.95),
                "worst": max(values) if values else None}
    return {
        "skip_silence_ms": measure("start", "silence_ms", lambda e: e.get("cause") in SKIP_CAUSES),
        "end_silence_ms": measure("start", "silence_ms", lambda e: e.get("cause") == "end"),
        "key_press_ms": measure("key", "press_ms", lambda e: e.get("did") in KEY_ACTIONS),
        "skip_worst_frame_ms": measure("frames", "worst_ms", lambda e: e.get("cause") == "skip"),
        "video_playing_ms": measure("video", "playing_ms", lambda e: e.get("ended") == "shown"),
        "slow_next_ms": measure("slow", "ms", lambda e: e["route"] == "/api/next"),
        "first_sound_ms": measure("first_sound", "ms"),
        "stall_ms": measure("stall", "stall_ms"),
        "heard_silence_ms": measure("heard_silence", "ms"),
        "gain_db": measure("volume", "gainDb"),
        "heard_peak_db": measure("loudness", "peak_db"),
    }
