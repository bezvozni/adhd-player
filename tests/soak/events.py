"""The live player's log lines as events, with every trace of listening history taken out (#565).

The player already measures what a listener notices and writes it to its logs (start_timing.py says how): the
silence before each track sounds (`player: start`), a track that stood still (`player: stall`), how the window drew a
change of track (`player: frames`), the videos of the track card (`player: video`), how long a key press took to
reach the page (`player: key`), slow and failed worker answers (`server: slow`, `server: failed`), the keys' own log
(`keys.log`) and the worker's tracebacks (`worker.err`). parse_*() turn one line into an event: a dict with its time
(`t`, seconds since the epoch), its `kind`, its numbers and words, and `text`, the line as an issue may quote it.

`text` is built from the fields this module knows, never copied from the line: no titles, artists, video ids
(`v=`), queries or user paths, because findings go to public issues (AGENTS.md section 8). Lines this module does not
know give None and are never quoted.
"""
import datetime
import re

STRUCTURED = ("start", "stall", "frames", "video", "key")
# The tokens an issue may show for each structured line: every token of start_timing's lines except the video id.
DROPPED = ("v",)
TOKEN = re.compile(r"([a-z_]+)=(\S*)")
SAFE_VALUE = re.compile(r"[A-Za-z0-9:._,+x-]{1,120}")
STAMP = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (.*)$")
ROUTE = re.compile(r"/[A-Za-z0-9/_.-]{0,60}")
SLOW = re.compile(r"^server: slow (GET|POST) (\S+) (\d+) ms(?: \(\+(\d+) more\))?(?::\s*(.*))?$")
FAILED = re.compile(r"^server: failed (GET|POST) (\S+) (\d+) ms, (\w+)")
FIRST = re.compile(r"^player: first sound (\d+) ms after the page opened")
BREAKDOWN = re.compile(r"[a-z ]+ \d+ ms|\d+ options|Drive \w+")
KEYS = re.compile(r"^(tap|hold) (skip|volume)(?: \d+)?: (.*?), (\d+) ms(.*)$")
EXCEPTION = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt))\b")
FRAME = re.compile(r'^\s*File "(.+?)", line (\d+), in (\S+)')
WORD = re.compile(r"[a-z][a-z _]{0,40}")
# A client that hung up before its answer was written: a symptom of a slow answer, which the slow lines already show.
HANG_UPS = ("ConnectionAbortedError", "ConnectionResetError", "BrokenPipeError")


def stamp(text):
    """Seconds since the epoch for a log time, which the player writes in the PC's local time."""
    return datetime.datetime.strptime(text, "%Y-%m-%d %H:%M:%S").timestamp()


def clock(t):
    return datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S")


def number(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def route(path):
    """A worker route without its query, or '?' when it does not look like one."""
    path = path.split("?", 1)[0]
    return path if ROUTE.fullmatch(path) else "?"


def parse_worker(line):
    """One line of cache/worker.log as an event, or None."""
    found = STAMP.match(line.rstrip("\r\n"))
    if not found:
        return None
    t, rest = stamp(found.group(1)), found.group(2)
    for kind in STRUCTURED:
        if rest.startswith(f"player: {kind} "):
            fields = {}
            for key, value in TOKEN.findall(rest[len(f"player: {kind} "):]):
                if key in DROPPED or value in ("", "-"):
                    continue
                fields[key] = number(value) if re.fullmatch(r"-?\d+", value) else value
            shown = " ".join(f"{k}={v}" for k, v in fields.items() if SAFE_VALUE.fullmatch(str(v)))
            return {"t": t, "kind": kind, **fields, "text": f"{clock(t)} player: {kind} {shown}"}
    slow = SLOW.match(rest)
    if slow:
        method, path, ms, more, why = slow.groups()
        parts = BREAKDOWN.findall(why or "")
        text = f"{clock(t)} server: slow {method} {route(path)} {ms} ms" + (f" (+{more} more)" if more else "")
        return {"t": t, "kind": "slow", "method": method, "route": route(path), "ms": int(ms),
                "text": text + (": " + ", ".join(parts) if parts else "")}
    failed = FAILED.match(rest)
    if failed:
        method, path, ms, error = failed.groups()
        return {"t": t, "kind": "failed", "method": method, "route": route(path), "ms": int(ms), "error": error,
                "text": f"{clock(t)} server: failed {method} {route(path)} {ms} ms, {error}"}
    first = FIRST.match(rest)
    if first:
        return {"t": t, "kind": "first_sound", "ms": int(first.group(1)),
                "text": f"{clock(t)} player: first sound {first.group(1)} ms after the page opened"}
    if rest.startswith("player: stalled, its audio did not start"):
        return {"t": t, "kind": "no_start", "text": f"{clock(t)} player: stalled, its audio did not start (title left out)"}
    if rest.startswith("worker error: database") or rest.startswith("recommendations: deferred OperationalError"):
        where = "worker error: database" if rest.startswith("worker") else "recommendations: deferred OperationalError"
        error = EXCEPTION.search(rest.split(":", 2)[-1].strip())
        return {"t": t, "kind": "database", "text": f"{clock(t)} {where}" + (f" ({error.group(1)})" if error else "")}
    return None


def parse_keys(line):
    """One line of cache/keys.log as an event, or None. The keys write how the worker answered each tap."""
    found = STAMP.match(line.rstrip("\r\n"))
    if not found:
        return None
    t, rest = stamp(found.group(1)), found.group(2)
    keys = KEYS.match(rest)
    if not keys:
        return None
    press, key, answer, ms, tail = keys.groups()
    if answer.startswith("ok") or answer.startswith("said "):
        outcome = "ok"
    elif answer == "no answer":
        outcome = "no_answer"
    else:
        outcome = "error"
    words = answer if WORD.fullmatch(answer) else outcome
    handed = ", also handed to the exe window" if "handed to the exe window" in tail else ""
    return {"t": t, "kind": "keys", "press": press, "key": key, "outcome": outcome, "answer": words, "ms": int(ms),
            "text": f"{clock(t)} keys: {press} {key}: {words}, {ms} ms{handed}"}


def parse_tracebacks(lines, t):
    """The tracebacks in new lines of cache/worker.err, each an event at time `t` (the file carries no times): the
    exception's type and the last frame in a player file, never its message, which may hold a title."""
    found, frames = [], []
    for line in lines:
        frame = FRAME.match(line)
        if frame:
            path = frame.group(1).replace("\\", "/")
            if "/" in path and not re.search(r"/(lib|Lib|runtime/python)/", path):
                frames.append((path.rsplit("/", 1)[-1], int(frame.group(2)), frame.group(3)))
            continue
        error = EXCEPTION.match(line)
        if error:
            name = error.group(1).rsplit(".", 1)[-1]
            site = frames[-1] if frames else None
            where = f" at {site[0]}:{site[1]} in {site[2]}" if site else ""
            if name not in HANG_UPS:
                found.append({"t": t, "kind": "exception", "error": name,
                              "site": f"{site[0]}:{site[2]}" if site else "-",
                              "text": f"{clock(t)} worker.err: {name}{where}"})
            frames = []
    return found


def parse_volume(line):
    """One line of cache/volume.log (JSON) as the volume owner's state, or None: gain, level and whether it sounds."""
    import json
    try:
        entry = json.loads(line)
    except ValueError:
        return None
    state = entry.get("state") if isinstance(entry, dict) else None
    if not isinstance(state, dict) or not isinstance(entry.get("t"), (int, float)):
        return None
    t = entry["t"] / 1000
    keep = {k: state.get(k) for k in ("gainDb", "levelDb", "windowsDb", "sounding", "audible")}
    if not isinstance(keep["gainDb"], (int, float)):
        return None
    return {"t": t, "kind": "volume", **keep,
            "text": f"{clock(t)} volume: gain {keep['gainDb']:+.2f} dB, level {keep['levelDb']} dB, "
                    f"Windows {keep['windowsDb']} dB, sounding {keep['sounding']}"}
