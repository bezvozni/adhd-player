# -*- coding: utf-8 -*-
"""Commands from the keys to the player page.

Each open page has an id and long-polls `/api/cmd`. The page that started the last track is the active one;
commands go only to it, and every other page gets "yield" and pauses itself ("Playing in another window").
When the active page closes (`forget`), the most recently seen page still there receives the commands at once; when
it stops polling, the next page to poll receives them and the other pages are told to yield. A page whose long poll is still open is there, however long ago that poll began: after Windows sleep the
clock has jumped while the poll waited (#521). A page that took the keys by polling has not started anything, so a page
whose poll says its music sounds takes them from it, and the pause key reaches what the listener hears (after a worker
restart the first page to poll may be a paused one).
A page that reports (#596, update module step 15) says in each poll what it can report (`caps`), whether the
listener paused it (`paused`), how many seconds it holds buffered ahead (`ahead_s`), how many are left in the track
(`left_s`) and where it plays (`pos_s`); an event or its goodbye may carry them too. `pauses()` gives since when each
open page has reported the listener's pause, for the update rule U3 (updater/rules.py `pause_moment`), and a page that
reports counts as able to say it is silent (U1). A page that sends none of this blocks a pause moment, fail-safe.
So a page sends `caps` only where its `playing=1` is reliable (not a guest or preview page, which never says it
sounds), and every poll carries `paused`: a poll without it ends the pause. A page that says it sounds after its pause
began is not paused, whatever it reports.
The keys ask `alive()` instead of the Windows media session (2026-10-24: the media session saw the YouTube iframe's
metadata, so the keys thought nothing was playing).

A page that can skim (#544) says so in each poll, with whether its window shows (`skim=shown` or `skim=hidden`).
The held skip key's `skimstart` and `skimstop` go only to such a page; any other page gets `pausetoggle` for
`skimstart`, as every hold was before, and nothing for `skimstop` (`send_held`, #545).

A page whose music sounds says so in each poll (`playing=1`) and with each track start (`sounding`). An update the
listener asked for that restarts the worker waits for the end of the track while any page has sounded within
PLAYED_FOR seconds (`playing`, updates.apply, issue #108).
Whether any page has ever sounded to this worker, which open pages can say they are silent, and when the keys last
sent a command decide the moments an automatic worker update applies (`updates.booting`, `updates.quiet`, #368).
"""
import queue
import threading
import time

SEEN_FOR = 40   # a page that has not polled for this many seconds is closed
PLAYED_FOR = 60   # a page whose polls have not said its music sounds for this many seconds is silent (paused, waiting)

_queues, _seen, _active = {}, {}, [None]
_polls = {}         # page -> how many of its long polls are open now
_claimed = [False]  # the active page took the keys by polling, not by starting a track (set_active)
_heard = {}   # page -> when its poll last said its music sounds
_sounded = [False]   # when a page first said its music sounds to this worker (updates.booting); False until then
_key = [0.0]         # when the keys last sent a command (updates.quiet)
_skims = {}          # page -> whether its window showed, as its last poll said; only pages that can skim (#545)
HELD = ("skimstart", "skimstop")   # the held skip key's commands (send_held)
_reports = {}        # page -> its last report: {"caps", "paused", "ahead_s", "left_s", "pos_s", "at"} (#596)
_paused = {}         # page -> since when its reports say the listener paused it
_bye = [None]        # the last closed page's final report, with when it closed
REPORTS = ("ahead_s", "left_s", "pos_s")   # seconds a page reports (report)
MOST_SECONDS = 7 * 86400                    # a report beyond this is no report
MOST_CAPS = 99
_lock = threading.Lock()


def commands_for(pid):
    """The command queue of one page (created on first use)."""
    with _lock:
        return _queues.setdefault(pid, queue.Queue())


def _present(pid, now):
    """Page `pid` polled within SEEN_FOR seconds or has a long poll open now. Call with _lock held."""
    return _polls.get(pid, 0) > 0 or now - _seen.get(pid, 0) < SEEN_FOR


def _take(pid, claimed):
    """Make `pid` the page that receives commands and tell every other page to yield. Call with _lock held."""
    _active[0], _claimed[0] = pid, claimed
    for other, commands in _queues.items():
        if other != pid:
            commands.put("yield")


def alive():
    """{"pages": open pages, "active": the active page or None}."""
    now = time.time()
    with _lock:
        pages = {p for p in _seen if _present(p, now)}
    return {"pages": len(pages), "active": _active[0] if _active[0] in pages else None}


def sounding(pid):
    """Page `pid` says its music sounds: in a poll (at least every 25 s, and again at once after a command) or with
    a track start."""
    with _lock:
        _heard[pid] = time.time()
        _sounded[0] = _sounded[0] or _heard[pid]


def playing():
    """True while some page has said within PLAYED_FOR seconds that its music sounds."""
    now = time.time()
    with _lock:
        return any(now - t < PLAYED_FOR for t in _heard.values())


def ever_sounded():
    """True once any page has said its music sounds to this worker, even a page closed since."""
    with _lock:
        return bool(_sounded[0])


def first_sound():
    """When a page first said its music sounds to this worker (seconds since the epoch), or 0 (updates' history)."""
    with _lock:
        return _sounded[0] or 0


def key_command():
    """The keys sent a command (POST /api/cmd), a volume command included."""
    with _lock:
        _key[0] = time.time()


def last_key():
    """When the keys last sent a command; 0 when never."""
    with _lock:
        return _key[0]


def open_pages():
    """[(seconds since its last poll, whether it can say it is silent)] for every open page: it has said its music
    sounds, or it reports (`caps`, #596). A page that has done neither cannot tell a pause from music it does not
    report, so the updater treats it as sounding."""
    now = time.time()
    with _lock:
        return [(now - t, p in _heard or p in _reports) for p, t in _seen.items() if now - t < SEEN_FOR]


def set_active(pid):
    """Page `pid` started a track: it receives the commands, and every other page is told to yield. Also when it
    already held the keys by polling: the pages it took them from were never told (#521)."""
    with _lock:
        if _active[0] == pid and not _claimed[0]:
            return
        _take(pid, False)


def poll_command(pid, timeout=25, sounds=False):
    """The next command for page `pid`, or None after `timeout` seconds. `sounds`: its poll says its music sounds.
    The first page to poll takes the keys, and so does the next page to poll once the active one is gone: closed
    (`forget`) with no other page there to take them at once, or silent for SEEN_FOR seconds with no long poll open. So does a page whose music sounds while the
    active page holds the keys only by polling. Every other page is then told to yield."""
    with _lock:
        now = _seen[pid] = time.time()
        active = _active[0]
        # A page that started a track before its first poll reached us is not gone: it is still opening.
        if active is None or (active in _seen and not _present(active, now)) or (
                sounds and active != pid and _claimed[0]):
            _take(pid, not sounds)
        elif sounds and active == pid:
            _claimed[0] = False
        commands = _queues.setdefault(pid, queue.Queue())
        _polls[pid] = _polls.get(pid, 0) + 1
    try:
        command = commands.get(timeout=timeout)
    except queue.Empty:
        command = None
    finally:   # the poll is over however the wait ended, so the page never stays present by a lost count
        with _lock:
            _polls[pid] -= 1
            if not _polls[pid]:
                del _polls[pid]
    with _lock:
        if _queues.get(pid) is not commands:
            return None
        _seen[pid] = time.time()
        if command == "yield" and _active[0] == pid:
            return None
    return command


def send(command, extra=None):
    """Queue a command for the active page. False when no page is open. `extra` (a dict) goes with it: the page then
    gets {"cmd": command, **extra}, such as the press time of a key (issue #445)."""
    active = alive()["active"]
    if not active:
        return False
    commands_for(active).put(dict(extra, cmd=command) if extra else command)
    return True


def skim_view(pid, shown):
    """Page `pid` can skim, and its window shows (`shown`) or not, as its poll says (#545). shown None: its poll
    does not say so, and a claim it made before goes (a page swapped in place keeps its id, and a build that cannot
    skim would else get skimstart, which it ignores, instead of a pause). A closed page's claim goes with it (forget)."""
    with _lock:
        if shown is None:
            _skims.pop(pid, None)
        else:
            _skims[pid] = bool(shown)


def send_held(command, extra=None):
    """The held skip key's skimstart or skimstop for the active page (#545). A page that can skim gets it as it is;
    any other page gets pausetoggle for skimstart (a hold paused or resumed before #544) and nothing for skimstop.
    Returns (what went to the page or None, whether its window showed or None when it cannot skim), or None when no
    page is open."""
    active = alive()["active"]
    if not active:
        return None
    with _lock:
        skims = active in _skims
        shown = _skims.get(active)
    sent = command if skims else "pausetoggle" if command == "skimstart" else None
    if sent:
        commands_for(active).put(dict(extra, cmd=sent) if extra else sent)
    return sent, shown


def parse_report(fields):
    """The valid part of a page's report: `fields` maps names to query strings, JSON values or lists of them (a query
    string's values). Returns {"caps": int} and the rest only as far as each value is valid; anything else is left out,
    so a page with a bad value still polls."""
    def one(value):
        return value[0] if isinstance(value, list) and value else value

    out = {}
    if not isinstance(fields, dict):
        return out
    caps = one(fields.get("caps"))
    try:
        caps = int(caps) if not isinstance(caps, (bool, float)) else None
    except (TypeError, ValueError, OverflowError):
        caps = None
    if caps is not None and 1 <= caps <= MOST_CAPS:
        out["caps"] = caps
    paused = one(fields.get("paused"))
    if paused in ("1", 1, True):
        out["paused"] = True
    elif paused in ("0", 0, False):
        out["paused"] = False
    for name in REPORTS:
        value = one(fields.get(name))
        if isinstance(value, bool):
            continue
        try:
            value = float(value)
        except (TypeError, ValueError, OverflowError):   # an integer too large for a float
            continue
        if value == value and 0 <= value <= MOST_SECONDS:   # NaN is not equal to itself
            out[name] = round(value, 3)
    return out


def report(pid, fields, whole=True):
    """Page `pid` reported (parse_report's result). whole: a poll, which carries the page's whole report; one without
    `caps` withdraws what the page reported before (a page swapped in place to a build that does not report keeps its
    id). Not whole: an event, whose fields update the last report."""
    if not isinstance(pid, str):   # the page's id is a string; anything else is no report
        return
    now = time.time()
    with _lock:
        if whole and "caps" not in fields:
            _reports.pop(pid, None)
            _paused.pop(pid, None)
            return
        last = {} if whole else dict(_reports.get(pid, {}))
        last.update(fields, at=now)
        if not whole and "caps" not in last:   # an event from a page that never polled with caps is no report
            return
        _reports[pid] = last
        if last.get("paused"):
            _paused.setdefault(pid, now)
        else:
            _paused.pop(pid, None)


def pauses():
    """[(since when it has reported the listener's pause or None, stalled)] for every open page, as
    updater.rules.pause_moment takes them (U3). A page that never reported, or reports that it plays, gives None.
    stalled is always False here: a page reports paused only for the listener's own pause, never for a stall. A page
    that said its music sounds after its pause began is not paused (fail-safe)."""
    now = time.time()
    with _lock:
        return [(_paused.get(p) if p in _paused and _heard.get(p, 0) < _paused[p] else None, False)
                for p, t in _seen.items() if now - t < SEEN_FOR]


def reports():
    """{page: its last report with "polled", seconds since its last poll} for every open page that reports. It is what
    the page said: pauses() may still count a page that reports paused as playing, once it said it sounds."""
    now = time.time()
    with _lock:
        return {p: dict(_reports[p], polled=round(now - t, 1)) for p, t in _seen.items()
                if now - t < SEEN_FOR and p in _reports}


def last_bye():
    """The last closed page's final report with "at", when it closed, or None."""
    with _lock:
        return dict(_bye[0]) if _bye[0] else None


def forget(pid, fields=None):
    """The page closed: drop it at once, so the next window opens without waiting for a timeout. When it held the keys,
    they move at once to the most recently seen page that is still there, so a key pressed right after the close
    reaches that window instead of waiting for its next poll (#250). Only the keys move: that page is not told to
    play, nobody is told to yield (the others already were), and it holds the keys as if it had polled its way to them,
    so a page whose poll says its music sounds still takes them."""
    with _lock:
        _seen.pop(pid, None)
        _queues.pop(pid, None)
        _heard.pop(pid, None)
        _skims.pop(pid, None)
        _paused.pop(pid, None)
        last = _reports.pop(pid, None)
        if fields or last:
            _bye[0] = dict(last or {}, **(fields or {}), at=time.time())
        if _active[0] == pid:
            now = time.time()
            there = [p for p in _seen if _present(p, now)]
            _active[0] = max(there, key=_seen.get) if there else None
            _claimed[0] = bool(there)
