"""The player's global keys on Windows, without AutoHotkey (The owner 2026-12-08).

Keys only LISTEN: they are read through Windows Raw Input, which never blocks or swallows a key, so the keys still
do their usual job in any app while they also control the player. Since 2026-12-08: left Ctrl = volume, right Ctrl =
next track; a key counts only when tapped alone, so Ctrl+C and the like never
touch the player. Raw Input has no hook timeout either, so Windows cannot silently drop the keys the way it drops a slow keyboard hook.

  volume key (left Ctrl)   tap -> louder: "volup" to the worker, whose volume module raises toward the listener's
                           level (an older worker hands it to the page, dev/volume-flow.md). Nothing else: no Windows
                           volume key presses, so no Windows volume flyout (#278). The keys' corner label shows the
                           answer for 0.6 s: «Громче», «Это твой уровень», «Громче некуда» or «Музыка не играет», or
                           nothing when the worker could not carry the tap out.
                           hold 500 ms (the owner 2026-12-30) -> quieter: "voldown" {hold, n} about every 90 ms (75 ms,
                           rounded up to the keys' 30 ms timer) while the key is really down, "volcancel" {hold} when
                           the hold ends; label «Тише». When the answer does not say "volume": "owner" (an older
                           worker, or a volume module that cannot reach Windows) or nothing listens (no worker), the
                           hold lowers Windows itself, 2 points at the same pace; a mere timeout never makes it do that.
  skip key (right Ctrl)    tap -> next track at once ("altx"); tap again quickly -> the player restores the previous one
                           30% on; hold 600 ms -> pause / resume ("pausetoggle")
  both keys together       the player window shows at once (to look); a countdown with a bar shows when reassigning
                           starts (1.5 s); then press the new volume key and the new next-track key in turn: the window
                           hides again and the new keys work at once (Esc cancels). Letting go of either key before
                           that ends the countdown. Only two keys, no separate pause key.

Another key, a mouse button going down or up, or the mouse wheel while the volume key is down cancels its tap and
stops a hold; what the hold lowered until then stays (Raw Input listens to the mouse while the volume key is down, and
every tick the keys also look at the mouse buttons through GetAsyncKeyState). A key or a mouse button already held
when the volume key goes down (Shift+Ctrl, Ctrl during a drag) makes that press a shortcut too: no tap, no hold. Over
administrator windows the helper hands over keys only, so Raw Input does not hear the mouse there: Ctrl+wheel still
lowers after 0.5 s, and Ctrl+click still raises unless the keys can read the mouse buttons there and the click lasts a
tick. A hold's commands go out in order from one thread, so a volcancel never overtakes the voldown before it. Every
tick the keys check the keys they think are down against the real keyboard (GetAsyncKeyState): a key whose release
never came is forgotten without a tap, so a hold never runs on by itself (#261). Left and right Ctrl as player keys are
checked from the press Raw Input hears, other keys once the keyboard has shown them down. A key the administrator helper
hands over (docs/adr/0008) is checked once the keyboard has shown it down while handed, or once Raw Input hears a key
itself again (one the keyboard shows up then is forgotten before the heard key counts); until then a handed volume key
that stops repeating for 1.1 s is forgotten, and taken up again, without a tap, if a slow repeat comes after all.
Keys are saved per Windows user in state/hotkeys/<domain>_<user>_two-keys.txt as "volume,skip" virtual-key codes,
the same file the AutoHotkey script used;
a change to that file applies within two seconds, without a restart. Run by the worker: pythonw keys.py (one copy per session; a second exits).
cache/keys.log gets one line per tap, pause, and hold start and end, with the worker's answer and how long it took (#340).
"""
import collections
import hashlib
import http.client
import itertools
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PLAYER = "http://127.0.0.1:8791"
DEFAULTS = (0xA2, 0xA3)                # left Ctrl, right Ctrl
ASSIGN_AFTER_MS, SHOW_AFTER_MS, PAUSE_HOLD_MS = 1500, 0, 600
LOWER_AFTER_MS, LOWER_EVERY_MS, LOWER_STEP = 500, 75, 2      # the owner 2026-12-30: a hold starts after 0.5 s
SAID_MS = 600                          # how long the corner label shows the worker's answer to a tap
LOUDER, AT_LEVEL, NO_MUSIC, QUIETER = "Громче", "Это твой уровень", "Музыка не играет", "Тише"
NO_ROOM = "Громче некуда"
# The worker's 'said' for a tap. no_level: the volume module leads and the music sounds, but it knows no level for
# this output yet; it raises nothing, and what plays now becomes the level (R8), so "this is your level" is true.
# no_room: the music sounds under the level, but nothing it could see rose: mostly the player's gain is at its top and
# Windows is at 100%, the music plays on another output, or the share of the way left for Windows is less than one
# step of the sound card (Windows stays where it is, and further taps say the same); rarely the tap's Windows set
# failed or was overtaken by the listener's hand, and then the next tap may raise, or was never seen to land, and then
# the next tap shows no label until the volume module reads Windows again. One label covers all of these.
# windows_unknown: the music sounds, but the volume module cannot read the Windows volume now (a failed read not read
# again yet, an earlier set it never saw land, no sound card yet), so it raised nothing; that says nothing about the
# music, so no label shows.
# Any other 'said', or none (an older worker), is LOUDER. An answer with an 'error' and no 'ok' is NO_MUSIC when it
# says that no page is open (409 NO_PAGE, from an older worker or the volume module) or comes from an older worker,
# whose only error that is; any other error of the volume module ("busy": the tap was never carried out, "failed",
# "still at it") says nothing about the music, so it shows no label, as no answer does.
NO_PAGE = "no player page open"
SAID = {"raised": LOUDER, "at_level": AT_LEVEL, "silent": NO_MUSIC, "no_level": AT_LEVEL, "no_room": NO_ROOM,
        "windows_unknown": None}
REFUSED = "refused"                    # what post() returns when nothing listens on the worker's port
DROPPED = "dropped"                    # Sender's reply for a voldown it dropped as stale: it never went out
ANSWER_S = 4                           # Windows takes a second or more to refuse a connection to a closed port
# A hold's end line waits for the answer to its volcancel, which comes after the answers to its voldowns (one thread
# sends them in order). Ahead of it there may be a voldown on its way and earlier holds' volcancels, each up to
# ANSWER_S, so the wait runs from the last answer the keys read: while answers keep coming, the worker is working
# through that queue.
END_WAIT_MS = 2 * ANSWER_S * 1000 + 1000
MISSED_TICKS = 2                       # ticks in a row the real keyboard shows a key up before it is forgotten
# A held key repeats (only the key pressed last), and the helper hands the repeats over too. With the usual keyboard
# settings the first repeat comes within 1 s and the next ones faster, so a handed key the keys cannot read on the
# keyboard, with no key_down for REPEAT_GAP_MS, is taken as let go. Slower repeats exist (Filter Keys, or a keyboard at
# its longest delay): a handed key_down within SLOW_REPEAT_MS of the last one then takes the press up again.
REPEAT_GAP_MS, SLOW_REPEAT_MS = 1100, 2500
# Raw Input mouse button flags: a button (left, right, middle, 4, 5) going down or up, or a turn of the wheel or the
# tilt. Only a move is not mouse use. A button going up counts too: the drop that ends a drag with Ctrl.
MOUSE_USE = 0x0001 | 0x0002 | 0x0004 | 0x0008 | 0x0010 | 0x0020 | 0x0040 | 0x0080 | 0x0100 | 0x0200 | 0x0400 | 0x0800
MOUSE_BUTTONS = (0x01, 0x02, 0x04, 0x05, 0x06)     # VK_LBUTTON, VK_RBUTTON, VK_MBUTTON, VK_XBUTTON1, VK_XBUTTON2
IN_ORDER = ("voldown", "volcancel")                # a hold's commands, sent in order from one thread (Sender)
ESC = 0x1B
OTHER_KEY = 0xFF                       # "some other key", when only that much is known
# The keyboard state (GetAsyncKeyState) knows left and right Ctrl by these codes, as Raw Input reports them (sided), so
# a player key that is one of them is checked from the press Raw Input hears (_check_held).
CTRL_KEYS = (0xA2, 0xA3)               # VK_LCONTROL, VK_RCONTROL
# While a program started as administrator is active, Windows gives this one no keys. When the listener has turned it on
# (docs/adr/0008), a helper with administrator rights hands over the two player keys; keys.py starts it.
HELPER = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "ADHD Player keys" / "ADHDPlayerKeys.exe"
HELPER_TASK, HELPER_TITLE = "ADHD Player keys", "ADHD Player keys helper"
HELPER_EVERY_MS, HELPER_REST_MS = 15000, 3600000
KEYS_LOG = ROOT / "cache" / "keys.log"
LOG_MAX_BYTES = 1024 * 1024            # keys.log moves to keys.log.1 at this size, as cache/volume.log does


def settings_path():
    return ROOT / "state" / "hotkeys" / f"{os.environ.get('USERDOMAIN', '')}_{os.environ.get('USERNAME', '')}_two-keys.txt"


def load_keys(path):
    """(volume, skip) from the file; a third value (the old separate pause key) is ignored."""
    vol, skip = DEFAULTS
    try:
        parts = [int(p) for p in path.read_text(encoding="utf-8-sig").strip().split(",")]
    except (OSError, ValueError):
        return vol, skip
    if len(parts) >= 2 and parts[0] > 0 and parts[1] > 0 and parts[0] != parts[1]:
        vol, skip = parts[0], parts[1]
    return vol, skip


def sided(vk, make_code, flags):
    """Raw Input reports Ctrl, Alt and Shift without their side; tell left from right (E0 prefix / scan code)."""
    if vk == 0x11:
        return 0xA3 if flags & 2 else 0xA2
    if vk == 0x12:
        return 0xA5 if flags & 2 else 0xA4
    if vk == 0x10:
        return 0xA1 if make_code == 0x36 else 0xA0
    return vk


def file_stamp(path):
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def save_keys(path, keys):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(",".join(str(k) for k in keys), encoding="utf-8")


class KeysFile:
    """The keys file as the keys last read or wrote it. Another program (or the listener) may change it at any time;
    `changed()` says so until the keys `load()` it. Our own `save()` is not a change, and a change seen while the
    keys cannot apply it (a key held, a reassign open) stays a change until they can (#128)."""

    def __init__(self, path):
        self.path = path
        self.stamp = file_stamp(path)

    def changed(self):
        return file_stamp(self.path) != self.stamp

    def load(self):
        self.stamp = file_stamp(self.path)
        return load_keys(self.path)

    def save(self, keys):
        save_keys(self.path, keys)
        self.stamp = file_stamp(self.path)


def reload_if_changed(keys, keys_file, log=lambda line: None):
    """Take the keys from the file when it changed, unless a key is held or a reassign is open: then the change
    waits for the next call (#128). True when the keys were reloaded."""
    if not keys_file.changed() or keys.assigning or keys.down:
        return False
    keys.vol, keys.skip = keys_file.load()
    log(f"keys reloaded: volume {keys.vol:#04x}, skip {keys.skip:#04x}")
    return True


def handed_over(keys, vk, up, now):
    """A key event from the administrator helper: one of the player keys, or 0 for "another key went down"."""
    if up:
        keys.key_up(vk, now, handed=True)
    elif keys.assigning:                   # new keys are taken only from a press this process heard itself
        return
    elif vk in (keys.vol, keys.skip):
        keys.key_down(vk, now, handed=True)
    else:                                  # never kept as held: its release is not reported
        keys.key_down(OTHER_KEY, now)
        keys.key_up(OTHER_KEY, now)


class HelperStart:
    """When to start the administrator helper: it is turned on and not running. One that does not come up (its task was
    deleted, or belongs to another Windows user) is tried ever more rarely, up to once an hour."""

    def __init__(self):
        self.next, self.wait = 0, HELPER_EVERY_MS

    def due(self, now, installed, running):
        if now < self.next:
            return False
        start = installed() and not running()
        self.next = now + (self.wait if start else HELPER_EVERY_MS)
        self.wait = min(self.wait * 2, HELPER_REST_MS) if start else HELPER_EVERY_MS
        return start


def mouse_used(button_flags):
    """Whether a Raw Input mouse event is mouse use: a button going down or up, or a turn of the wheel (not a move)."""
    return bool(button_flags & MOUSE_USE)


def lowers_here(outcome):
    """Whether a hold has to lower Windows itself after this outcome of a command: nothing listens (no worker), or
    the worker answered without "volume": "owner" (an older worker, whose page does not know "voldown", or a volume
    module that cannot reach Windows, whose answer says "no_system_volume"). None, no answer at all (a timeout, a
    dropped connection), says nothing either way."""
    if outcome is REFUSED:
        return True
    return isinstance(outcome, dict) and outcome.get("volume") != "owner"


def answer_text(outcome, volume=False):
    """The worker's answer to a command, for a keys.log line (#340): what a key that "does nothing" was told. volume:
    a volume command, whose answer also says whether the worker's volume module took it."""
    if outcome is REFUSED:
        return "no worker"
    if outcome is None:
        return "no answer"
    if not outcome:
        return "an empty or unreadable answer"      # post(): an empty body, no JSON, or not a JSON object
    if outcome.get("error") and not outcome.get("ok"):
        text = f"error {str(outcome['error'])[:80]}"
    elif isinstance(outcome.get("said"), str):
        text = f"said {outcome['said'][:40]}"
    else:
        text = "ok"
    if volume and outcome.get("volume") != "owner":
        text += ", no volume module"
    return text


TAPS = {"volup": "tap volume", "altx": "tap skip", "pausetoggle": "pause"}    # the commands logged one line each
UNANSWERED = object()                  # hold_text: the volcancel got no reply within END_WAIT_MS


def hold_text(lowering, cancelled=UNANSWERED):
    """The line for a hold that has ended, once the worker answered its volcancel (cancelled) or END_WAIT_MS passed:
    how long the key was held, what the worker answered to the voldowns (a voldown the Sender dropped as stale was
    never sent), how many the volume module took (said "lowering"), and the steps it moved Windows down by, which the
    answer to the volcancel tells ("steps"; an older worker does not)."""
    parts = [f"{lowering['n']} voldown sent"]
    if lowering["dropped"]:
        parts.append(f"{lowering['dropped']} of them dropped as stale")
    parts.append(f"{lowering['answered']} answered")
    if lowering["silent"]:
        parts.append(f"{lowering['silent']} no answer")
    if lowering["refused"]:
        parts.append(f"{lowering['refused']} no worker")
    taken = f"{lowering['taken']} taken by the volume module"
    steps = cancelled.get("steps") if isinstance(cancelled, dict) else None
    if isinstance(steps, int) and not isinstance(steps, bool):
        taken += f" ({steps} steps down)"
    parts.append(taken)
    line = (f"hold volume {lowering['id']} ended after {round(lowering['ended'] - lowering['since'])} ms: "
            + ", ".join(parts) + f", slowest answer {lowering['slowest']} ms")
    if cancelled is UNANSWERED:
        line += "; volcancel not answered"
    elif not isinstance(cancelled, dict):
        line += f"; volcancel: {answer_text(cancelled)}"
    if lowering["here"]:
        line += f"; the keys lowered Windows {lowering['steps']} steps themselves"
    return line


class Keys:
    """The key logic alone, driven by key events and a clock, so it can be tested anywhere. It calls
    send(body, reply=None) (a command to the worker; reply(outcome) later, from any thread, with post()'s outcome),
    volume() / set_volume(level) (only while a hold lowers Windows itself), show(text, fraction) / hide() (the corner
    label), save(keys), peek() / unpeek() (show the player window for a moment / put it back as it was), held(vk)
    (whether the real keyboard holds a key now; None trusts the key events alone), log(line) and clock() (ms, for how
    long the worker took to answer; the same clock as the events' `now` in run()). Every tap and pause leaves one log
    line with the worker's answer and how long it took; a hold leaves one when it starts and one when it ends (#340);
    a press of the skip key that ends with none of these leaves one with why (`press skip: no tap, ...`, #440), so a
    skip press that left no line at all never reached the keys."""

    def __init__(self, keys, *, send, volume, set_volume, show, hide, save, peek=lambda: None, unpeek=lambda: None,
                 held=None, hold_ids=None, log=lambda line: None, clock=None, wall=None):
        self.vol, self.skip = keys
        self.send, self.volume, self.set_volume = send, volume, set_volume
        self.show, self.hide, self.save, self.log = show, hide, save, log
        self.peek, self.unpeek = peek, unpeek
        self.down, self.tap, self.down_at = set(), set(), {}
        self.holding, self.hold_at = False, 0
        # the hold that lowers: {id, n (voldowns sent), here, last, and for its log line: since, ended, answered (a
        # dict came), silent (no answer), refused (no worker), taken (said "lowering"), slowest (ms), steps (the keys'
        # own steps, lowering here)}
        self.lowering = None
        self.ending = {}                        # hold id -> a hold that has ended, until its volcancel is answered
        self.last_reply = 0                     # when the keys last read an answer to any command (END_WAIT_MS)
        self.paused_by_hold = False
        self.assigning, self.assigned = False, []
        self.handed = set()                     # presses from the administrator helper, until both keys are up
        self.held, self.misses = held, {}       # misses: key -> ticks in a row the real keyboard showed it up
        self.latest, self.last_down = None, {}  # the key whose key_down came last; key -> when its last one came
        # (key, down_at, "tap" / "hold" / None, by the repeat rule): the latest key, just forgotten (see _resume)
        self.lost = None
        self.hold_ids = hold_ids or itertools.count(int(time.time() * 1000))   # unique across restarts too
        self.replies = collections.deque()      # (what, outcome, ms) from the sending threads, taken on the next tick
        self.clock = clock or (lambda: time.monotonic() * 1000)
        self.wall = wall or (lambda: time.time() * 1000)   # ms since the epoch, for the skip command's `at` (#448)
        self.said_until = 0                     # when the label with the answer to a tap goes
        # player key -> why its press will end without a tap (#440). Only the skip key's reason is logged; the volume
        # key's (a shortcut, the mouse) are kept the same way in case it logs one day.
        self.dropped = {}

    def key_down(self, vk, now, handed=False):
        since = now - self.last_down.get(vk, -REPEAT_GAP_MS)
        if vk in self.down and vk in self.handed and self.latest != vk:
            # Not an auto-repeat: only the key pressed last repeats, and another key went down after this one. Its
            # release was lost over an administrator window, and this is a new press.
            self._forget(vk, now, "pressed again, so its release never came")
        self.latest, self.last_down[vk] = vk, now
        if self.lost and self.lost[0] != vk:    # another key went down: the forgotten one repeats no more
            self.lost = None
        if not handed and vk < OTHER_KEY:
            self._heard(vk, now)
            if vk in CTRL_KEYS and vk in (self.vol, self.skip) and self.held is not None:
                self.misses.setdefault(vk, 0)   # checked at once, also if the keyboard never shows it down
        if handed:
            if vk not in self.handed:
                # Before the auto-repeat return, so this also holds for a key held in an ordinary window whose repeats
                # now come from the helper (an administrator window came to the front). The keys may not read the
                # keyboard over such a window: from now on only what it shows while the key is handed counts.
                self.handed.add(vk)
                self.misses.pop(vk, None)
            if vk not in self.down and self._resume(vk, now, since, up=False):
                return
        if vk in self.down:                     # auto-repeat while held
            return
        self.down.add(vk)
        if self.assigning:
            return self._assign(vk)
        if vk not in (self.vol, self.skip):
            # Another key while a player key is down: a shortcut such as Ctrl+C, not a tap for the player.
            return self._another(f"another key ({vk:#04x}) went down while it was held")
        self.down_at[vk] = now
        self.dropped.pop(vk, None)
        other = self.skip if vk == self.vol else self.vol
        if other in self.down:
            self._drop((other,), "both player keys were down")
            self.dropped[vk] = "both player keys were down"
            self._stop_lowering()
            if not self.holding:
                self.holding, self.hold_at = True, now
                self.peek()
                self._countdown(0)
            self.tap.discard(vk)
            self.tap.discard(other)
        elif vk == self.vol and self._held_before():
            # A shortcut begun before the volume key (Shift+Ctrl, Ctrl during a drag): no tap, and so no hold.
            self.dropped[vk] = "another key or a mouse button was already held as it went down"
            return
        else:
            self.tap.add(vk)

    def key_up(self, vk, now, handed=False):
        if handed and vk not in self.down:
            self._resume(vk, now, now - self.last_down.get(vk, -REPEAT_GAP_MS), up=True)
        elif self.lost and self.lost[0] == vk:
            self.lost = None
        if not handed and vk < OTHER_KEY:
            self._heard(vk, now)
        self._release(vk, now)

    def _release(self, vk, now):
        self.down.discard(vk)
        self.misses.pop(vk, None)
        why = self.dropped.pop(vk, None)
        if why and vk == self.skip and not self.assigning:
            # Only the skip key: the volume key is left Ctrl, and every Ctrl+C would leave a line.
            self.log(f"press skip: no tap, {why}")
        if not self.down & {self.vol, self.skip}:
            self.handed.clear()
        if self.assigning or vk not in (self.vol, self.skip):
            return
        if vk == self.skip and self.paused_by_hold:
            self.paused_by_hold = False
            self.tap.discard(vk)
            if not self.holding:
                return self._hide()
        other = self.skip if vk == self.vol else self.vol
        if self.holding:
            # Let go before the countdown ended: nothing changes. Every release of a player key comes here, also the
            # skip key's after a pause, and the first one, of either key, ends the countdown: a reassign follows only
            # 1.5 s of both keys held without a break (#261). The key still held does nothing more: the pair took its
            # tap.
            self._cancel_hold()
            return
        if vk == self.vol and self.lowering:    # never during a countdown: both keys down stop a hold
            return self._stop_lowering()
        if vk in self.tap:
            self.tap.discard(vk)
            if other not in self.down:
                self._fire(vk, now)

    def mouse(self, now):
        """A mouse button went down or up, or the wheel turned, while Raw Input listens to the mouse (`wants_mouse`).
        Ctrl+click, Ctrl+wheel and the drop of a drag with Ctrl are shortcuts like Ctrl+C: the volume key's tap is
        off, and a hold stops (what it lowered stays). While a reassign is open there is neither a tap nor a hold."""
        if self.vol in self.down:
            self._another("a mouse button or the wheel was used while it was held")

    def _held_before(self):
        """Whether another key or a mouse button is already held as the volume key goes down. A key counts when the
        real keyboard shows it down as well, so a key whose release never came cannot block the volume key; without
        the real keyboard (held is None), the key events alone decide."""
        others = {vk for vk in self.down - {self.vol, self.skip} if vk < OTHER_KEY}
        if self.held is None:
            return bool(others)
        return any(self.held(vk) for vk in sorted(others) + list(MOUSE_BUTTONS))

    def wants_mouse(self):
        """Raw Input listens to the mouse only while the volume key is down: a moving mouse would otherwise wake the
        keys hundreds of times a second."""
        return self.vol in self.down and not self.assigning

    def tick(self, now):
        """Every ~30 ms: the worker's answers, keys whose release never came, a mouse button held with the volume key,
        the label with the answer to a tap, hold-to-lower, hold-to-pause and the reassign countdown."""
        while self.replies:
            what, outcome, ms = self.replies.popleft()
            self.last_reply = now
            self._answered(what, outcome, now, ms)
        for hold, ended in list(self.ending.items()):
            if now >= max(ended["ended"], self.last_reply) + END_WAIT_MS:
                del self.ending[hold]
                self.log(hold_text(ended))
        self._check_held(now)
        self._check_repeats(now)
        if (self.held is not None and self.vol in self.down and (self.vol in self.tap or self.lowering)
                and any(self.held(button) for button in MOUSE_BUTTONS)):
            # Ctrl+click as a key: this also catches a click that Raw Input did not report (its mouse registration
            # failed, or an administrator window is in front), wherever the keys can read the mouse buttons.
            self._another("a mouse button was held with it")
        if self.said_until and now >= self.said_until:
            self._hide()
        if self.assigning:
            return
        if self._lower(now):
            return
        if (not self.holding and self.skip in self.down and self.skip in self.tap and self.vol not in self.down
                and now - self.down_at.get(self.skip, now) >= PAUSE_HOLD_MS):
            self.tap.discard(self.skip)
            self.paused_by_hold = True
            self.send({"cmd": "pausetoggle"}, reply=self._reply("pausetoggle"))
            self._show("Пауза / продолжить", 1)
            return
        if not self.holding:
            return
        elapsed = now - self.hold_at
        if self.handed:
            # Over an administrator window the new keys could not be heard: whatever is typed later in an ordinary
            # window would become the player keys.
            return self._show("Новые клавиши: сначала щёлкни по обычному окну", 0)
        if elapsed >= ASSIGN_AFTER_MS and not any(self.misses.get(vk) for vk in (self.vol, self.skip)):
            # Not while the keyboard shows a player key up: on the next tick it is held again, or forgotten (which
            # ends the countdown), so keys let go unheard in the countdown's last tick start no reassign.
            self._start_assign()
        elif elapsed >= SHOW_AFTER_MS:
            self._countdown(elapsed)

    def _countdown(self, elapsed):
        fraction = min(1.0, elapsed / ASSIGN_AFTER_MS)
        filled = int(round(fraction * 12))
        left = max(0, ASSIGN_AFTER_MS - elapsed) / 1000
        self._show(f"Переназначение через {left:.2f} с  " + "█" * filled + "░" * (12 - filled), fraction)

    def _show(self, text, fraction):
        self.said_until = 0                     # whatever shows now stays until its own end
        self.show(text, fraction)

    def _hide(self):
        self.said_until = 0
        self.hide()

    # ---- the worker's answers and the real keyboard ----

    def _reply(self, what):
        """The reply for send(): the outcome goes to the next tick with how long the answer took."""
        sent = self.clock()
        return lambda outcome: self.replies.append((what, outcome, round(self.clock() - sent)))

    def _answered(self, what, outcome, now, ms=0):
        if isinstance(what, tuple):             # ("volcancel", hold id): the hold's last answer, so its line
            ended = self.ending.pop(what[1], None)
            if ended:
                self.log(hold_text(ended, outcome))
            return
        if what in TAPS:
            self.log(f"{TAPS[what]}: {answer_text(outcome, what == 'volup')}, {ms} ms")
            if what == "volup":
                self._say(outcome, now)
            return
        lowering = self.lowering
        counted = lowering if lowering and lowering["id"] == what else self.ending.get(what)
        if counted:                             # an answer to one of its voldowns, also one read after the release
            if outcome is DROPPED:              # never went out: no answer to wait for or to time
                counted["dropped"] += 1
                return
            counted["slowest"] = max(counted["slowest"], ms)
            if outcome is None:
                counted["silent"] += 1
            elif outcome is REFUSED:
                counted["refused"] += 1
            else:
                counted["answered"] += 1
                counted["taken"] += outcome.get("said") == "lowering"
        if not lowering or lowering["id"] != what or lowering["here"] or not lowers_here(outcome):
            return                              # a hold that has ended, one already lowering here, or the module
        lowering["here"], lowering["last"] = True, None      # the first step here on this very tick
        if outcome is REFUSED:
            why = "no worker answers"
        elif outcome.get("said") == "no_system_volume":
            why = "the worker's volume module cannot reach Windows"
        else:
            why = "the worker has no volume module"
        self.log(f"hold: {why}; the keys lower Windows themselves")

    def _say(self, outcome, now):
        """The corner label with the worker's answer to a tap, unless the corner shows something else by now."""
        if outcome is None or self.lowering or self.holding or self.assigning or self.paused_by_hold:
            return                              # no answer came (a timeout): nothing to say
        if outcome is REFUSED:
            text = NO_MUSIC                     # no worker, so no music from the player
        elif outcome.get("error") and not outcome.get("ok"):
            if outcome.get("volume") == "owner" and outcome.get("error") != NO_PAGE:
                return                          # the volume module busy, failed or still at it: nothing to say
            text = NO_MUSIC                     # no page open (409): nothing was raised
        else:
            said = outcome.get("said")
            text = SAID.get(said, LOUDER) if isinstance(said, str) else LOUDER
            if text is None:
                return                          # windows_unknown: nothing raised, and nothing known about the music
        self._show(text, 1)
        self.said_until = now + SAID_MS

    def _check_held(self, now):
        """Windows delivers no release made over an administrator's window or on the secure desktop (#261). A key the
        real keyboard has shown down, and then shows up on MISSED_TICKS ticks in a row, is forgotten. Two ticks, not
        one: a release can reach the keyboard state a moment before its event reaches the keys. A player key that is
        left or right Ctrl counts as shown down from the press Raw Input hears (key_down, CTRL_KEYS), so one let go
        within a tick of an administrator window or a secure desktop coming up, where nobody hears it, is forgotten
        too. Another key the real keyboard never showed down (a reassigned one it may know by another code) works as
        it did before this check; so does a key the administrator helper hands over, until the keyboard shows it down
        while it is handed or Raw Input hears a key itself (_heard, which forgets at once one the keyboard shows up).
        The keys may not read the keyboard over an administrator window: then _check_repeats watches it."""
        if self.held is None:
            return
        for vk in list(self.down):
            if vk >= OTHER_KEY:
                continue
            if self.held(vk):
                self.misses[vk] = 0
            elif vk in self.misses:
                self.misses[vk] += 1
                if self.misses[vk] >= MISSED_TICKS:
                    self._forget(vk, now, "the keyboard has it up, but its release never came")

    def _check_repeats(self, now):
        """A held key repeats as long as it is the key pressed last, and the helper hands the repeats over. So a handed
        volume key that is the latest key, with no key_down for REPEAT_GAP_MS, has been let go where nobody heard it
        (a secure desktop opened over the administrator window, or the helper ended): it is forgotten, and a hold
        stops. Only while the keyboard has not shown it down since it was handed: where the keys can read the keyboard
        there, _check_held knows, also when the keyboard repeats slowly or not at all. A key pressed earlier does not
        repeat, so the both-keys countdown is left alone."""
        vk = self.vol
        if (vk in self.down and vk in self.handed and vk not in self.misses and self.latest == vk
                and now - self.last_down.get(vk, now) >= REPEAT_GAP_MS):
            self._forget(vk, now, f"no repeat for {REPEAT_GAP_MS} ms, and its release never came", by_repeats=True)

    def _heard(self, heard, now):
        """Raw Input heard a key itself, so normally no administrator window is in front and the keyboard can be read.
        A key the helper handed over that the keyboard shows up now was let go over that window where nobody heard it
        (a secure desktop, or the helper ended): it is forgotten at once, before the heard key counts, so the heard key
        is not taken for a shortcut or for the second key of the pair. No two ticks of grace as in _check_held: the
        helper posts its release as a message, and Windows hands posted messages over before keyboard input. The other
        handed keys, and the heard key itself (its release, or its repeat after that window went), are checked from
        now on like any other."""
        if self.held is None:
            return
        for vk in sorted(self.handed & self.down):
            if vk == heard or self.held(vk):
                self.misses.setdefault(vk, 0)
            else:
                self._forget(vk, now, "the keyboard has it up as Raw Input hears a key, and its release never came")

    def _forget(self, vk, now, why, by_repeats=False):
        self.log(f"key {vk:#04x} forgotten: {why}")
        was = "tap" if vk in self.tap else "hold" if vk == self.vol and self.lowering else None
        self.tap.discard(vk)                    # no tap from a release nobody saw
        if self.holding and vk in (self.vol, self.skip):
            self._cancel_hold()                 # no reassign from a player key that is not held
        self._release(vk, now)
        if vk == self.latest:                   # it may still repeat: see _resume
            self.lost = (vk, self.down_at.get(vk, now), was, by_repeats)

    def _resume(self, vk, now, since, up):
        """A handed key_down or release of the key just forgotten, with no other key pressed since: the key was held
        all along. True when its press goes on.

        Less than REPEAT_GAP_MS after its last key_down: an administrator window came to the front before the helper's
        first repeat, and the keys could not read the keyboard there. The press goes on as it was: a tap stays a tap
        (but a release after the time a hold or a pause would have started does nothing), and a hold that stopped
        starts again at once with a new id.

        A key_down later than that, but less than SLOW_REPEAT_MS after the last one, of a key the repeat rule forgot:
        the keyboard repeats slowly. The press goes on, and the hold that stopped starts again at once with a new id:
        a hold with a gap, never a raise at its end. A release that late does nothing. (The repeat rule forgets only
        the volume key, more than 0.5 s into its press: then it was a hold, or a shortcut with no tap.)"""
        lost, self.lost = self.lost, None
        if not lost or lost[0] != vk:
            return False
        _, down_at, was, by_repeats = lost
        late = since >= REPEAT_GAP_MS
        if late and (up or not by_repeats or since >= SLOW_REPEAT_MS):
            return False
        self.log(f"key {vk:#04x} was held all along: its press goes on")
        self.down.add(vk)
        self.down_at[vk] = down_at
        hold_after = LOWER_AFTER_MS if vk == self.vol else PAUSE_HOLD_MS
        if (was == "tap" and not (up and now - down_at >= hold_after)) or (was == "hold" and not up):
            self.tap.add(vk)
        return True

    # ---- actions ----

    def _fire(self, vk, now=0):
        if vk == self.skip:
            # When the key went down, as wall-clock ms: the page tells a quick second tap (restore the previous track)
            # by the presses, not by when the commands arrive, which a slow worker can bunch together (#445, #448).
            at = round(self.wall() - (self.clock() - self.down_at.get(vk, self.clock())))
            return self.send({"cmd": "altx", "at": at}, reply=self._reply("altx"))
        # Only the command: the worker's volume module raises (an older worker hands it to the page). The Windows
        # volume key presses that used to show Windows' flyout moved the volume themselves (#278).
        self.send({"cmd": "volup"}, reply=self._reply("volup"))

    def _another(self, why):
        """Another key, a mouse button or the wheel while a player key is down: no tap, and a hold stops."""
        self._drop(self.tap, why)
        self.tap.clear()
        self._stop_lowering()

    def _drop(self, keys, why):
        """The presses of these player keys will end without a tap: their release logs why (#440), so a press that
        did nothing is told from one that never reached the keys (no line at all)."""
        for vk in keys:
            if vk in (self.vol, self.skip) and vk in self.tap:
                self.dropped.setdefault(vk, why)

    def _lower(self, now):
        if self.holding or self.vol not in self.down or self.skip in self.down:
            self._stop_lowering()
            return False
        lowering = self.lowering
        if not lowering:
            if self.vol not in self.tap or now - self.down_at.get(self.vol, now) < LOWER_AFTER_MS:
                return False
            self.tap.discard(self.vol)          # the release is not a tap
            lowering = self.lowering = {"id": next(self.hold_ids), "n": 0, "here": False, "last": None,
                                        "since": now, "ended": None, "answered": 0, "silent": 0, "refused": 0,
                                        "dropped": 0, "taken": 0, "slowest": 0, "steps": 0}
            self.log(f"hold volume {lowering['id']} started")
            self._show(QUIETER, 0)
        if lowering["last"] is None or now - lowering["last"] >= LOWER_EVERY_MS:
            lowering["last"] = now
            if lowering["here"]:                # an older worker, or none: as before the volume module
                vol = self.volume()
                if vol:
                    self.set_volume(max(0, vol - LOWER_STEP))
                    lowering["steps"] += 1
            else:                               # each repeat renews the module's lease on the hold
                lowering["n"] += 1
                self.send({"cmd": "voldown", "hold": lowering["id"], "n": lowering["n"]},
                          reply=self._reply(lowering["id"]))
        return True

    def _stop_lowering(self):
        lowering, self.lowering = self.lowering, None
        if lowering:
            lowering["ended"] = self.clock()
            if lowering["n"]:
                # Its line waits for the answer to the volcancel, which comes after the answers to the voldowns.
                self.ending[lowering["id"]] = lowering
                self.send({"cmd": "volcancel", "hold": lowering["id"]}, reply=self._reply(("volcancel", lowering["id"])))
            else:
                self.log(hold_text(lowering, {}))
            self._hide()

    def _cancel_hold(self):
        self.holding, self.hold_at = False, 0
        self._hide()
        self.unpeek()

    def _start_assign(self):
        # The skip key's release while the prompt shows returns early in _release (assigning), before the pause
        # branch, so the pause ends here: else the next skip tap would only end it, and the answer to a volume tap
        # would not show.
        self.holding, self.paused_by_hold = False, False
        self.assigning, self.assigned = True, []
        self.tap.clear()
        self._show("Нажми новую клавишу громкости (Esc — отмена)", 1)

    def _assign(self, vk):
        if vk == ESC:
            return self._end_assign()
        if vk in self.assigned:
            return
        self.assigned.append(vk)
        if len(self.assigned) == 1:
            return self._show("Теперь клавишу «следующий трек»", 1)
        self.vol, self.skip = self.assigned
        self.save(tuple(self.assigned))
        self._end_assign()

    def _end_assign(self):
        # The keys still held stay in `down`, so their auto-repeat is not taken for a fresh press.
        self.assigning, self.assigned = False, []
        self.tap.clear()
        self._hide()
        self.unpeek()


def post(body, url=PLAYER, timeout=ANSWER_S):
    """POST a command to the worker's /api/cmd. The answer as a dict, whatever the HTTP status ({} when it is no JSON
    object); REFUSED when nothing listens (no worker); None when no answer came (a timeout, a dropped connection)."""
    request = urllib.request.Request(url + "/api/cmd", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:     # 409 "no player page open" and the like still answer
        try:
            raw = error.read()
        except (OSError, http.client.HTTPException):
            return None
    except urllib.error.URLError as error:
        return REFUSED if isinstance(error.reason, ConnectionRefusedError) else None
    except (OSError, http.client.HTTPException):
        return None
    try:
        answer = json.loads(raw or b"{}")
    except (ValueError, RecursionError):        # not JSON, or nested too deep
        return {}
    return answer if isinstance(answer, dict) else {}


class Sender:
    """Keys.send: a command to the worker, so that a slow worker never holds up the keys; reply(outcome) runs on the
    sending thread. A tap, a skip or a pause goes out on a thread of its own. A hold's commands (IN_ORDER) go out one
    after another from a single thread, so a volcancel never reaches the worker before the voldown sent ahead of it
    (the volume module would take that voldown for a new hold). A voldown still waiting to go when a newer voldown or
    a volcancel comes is dropped, and its reply says DROPPED: what it says is stale. A volcancel is dropped only when
    a delivery finds no worker, and its reply says REFUSED: there is nothing to cancel then, and the next hold need
    not wait behind it. So every command with a reply gets exactly one (the keys' hold line counts them)."""

    def __init__(self, deliver=None):
        self.deliver = deliver or post
        self.waiting = collections.deque()      # (body, reply) of the hold's commands not yet sent
        self.ready = threading.Condition()
        self.thread = None

    def __call__(self, body, reply=None):
        if body.get("cmd") not in IN_ORDER:
            threading.Thread(target=self._send, args=(body, reply), daemon=True).start()
            return
        with self.ready:
            dropped = [item for item in self.waiting if item[0].get("cmd") == "voldown"]
            kept = [item for item in self.waiting if item[0].get("cmd") != "voldown"]
            self.waiting.clear()
            self.waiting.extend(kept)
            for _, stale in dropped:            # told before the new command can go out and be answered
                if stale:
                    stale(DROPPED)
            self.waiting.append((body, reply))
            if self.thread is None:
                self.thread = threading.Thread(target=self._in_order, daemon=True)
                self.thread.start()
            self.ready.notify()

    def _send(self, body, reply, in_order=False):
        outcome = self.deliver(body)
        dropped = []
        # No worker: nothing to cancel. Only a refusal on the in-order thread drops them: everything sent there before
        # a volcancel has been answered by then, while a tap's thread may be refused with a voldown still on its way.
        if outcome is REFUSED and in_order:
            with self.ready:
                dropped = [item for item in self.waiting if item[0].get("cmd") == "volcancel"]
                kept = [item for item in self.waiting if item[0].get("cmd") != "volcancel"]
                self.waiting.clear()
                self.waiting.extend(kept)
        if reply:
            reply(outcome)
        for _, cancelled in dropped:
            if cancelled:
                cancelled(REFUSED)

    def _in_order(self):
        while True:
            with self.ready:
                while not self.waiting:
                    self.ready.wait()
                body, reply = self.waiting.popleft()
            try:
                self._send(body, reply, in_order=True)
            except Exception as error:      # pragma: no cover - post() catches what a request can raise
                log(f"sending {body.get('cmd')} failed: {type(error).__name__}: {error}")


_log_lock = threading.Lock()


def log(line, path=None, max_bytes=None):
    """One line in cache/keys.log. At LOG_MAX_BYTES the file moves to keys.log.1 (one older file kept); when a reader
    holds a file so that it cannot move (Windows), the line still goes in, and past twice the cap the file starts over
    in place, so the disk stays bounded (as cache/volume.log)."""
    path = KEYS_LOG if path is None else path
    cap = LOG_MAX_BYTES if max_bytes is None else max_bytes
    text = time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n"
    with _log_lock:
        try:
            mode = "a"
            try:
                size = path.stat().st_size
                if size + len(text.encode("utf-8")) > cap:
                    try:
                        os.replace(path, path.with_name(path.name + ".1"))
                    except OSError:
                        if size + len(text.encode("utf-8")) > 2 * cap:
                            mode = "w"
            except FileNotFoundError:
                path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, mode, encoding="utf-8") as f:
                f.write(text)
        except OSError:
            pass


# The code these keys run, and where they say which code that was: the worker restarts the keys only when the files
# now hold other code than they started with (desktop/windows/__init__.py keys_outdated, #339). An update writes every
# file anew, so a newer file time alone says nothing.
CODE_FILES = (HERE / "keys.py", ROOT / "desktop" / "windows" / "volume.py")
CODE_STAMP = ROOT / "cache" / "keys-code.json"


def code_id(paths=CODE_FILES):
    """The same digest as desktop/windows/__init__.py keys_code_id(): each file's bytes, then a zero byte."""
    digest = hashlib.sha256()
    for path in paths:
        try:
            digest.update(Path(path).read_bytes())
        except OSError:
            pass
        digest.update(b"\0")
    return digest.hexdigest()


def stamp_code(code, path=CODE_STAMP):
    """Say which code this copy of the keys started with, and its process (and the parent: under a venv the pythonw
    the worker starts is a launcher whose child runs this). Written whole or not at all; a failure only means the worker
    judges these keys by file times, as before #339."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + ".part")
        part.write_text(json.dumps({"pid": os.getpid(), "parent": os.getppid(), "code": code}), encoding="utf-8")
        os.replace(part, path)
    except OSError:
        pass


def run():  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes
    code = code_id()                            # read as this copy starts, before it loads the volume module
    sys.path.insert(0, str(ROOT))
    from desktop.windows.volume import set_system_volume, system_volume

    user32, kernel32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    mutex = kernel32.CreateMutexW(None, False, "Local\\ADHDPlayerKeys")
    if ctypes.get_last_error() == 183:          # ERROR_ALREADY_EXISTS: keys already run in this session
        return
    stamp_code(code)                            # only the copy that runs says so; a second one has just left
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.DefWindowProcW.restype = LRESULT
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                       wintypes.HINSTANCE, wintypes.LPVOID]
    user32.GetRawInputData.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPVOID, ctypes.POINTER(wintypes.UINT),
                                       wintypes.UINT]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

    class RAWINPUTDEVICE(ctypes.Structure):
        _fields_ = [("usUsagePage", wintypes.USHORT), ("usUsage", wintypes.USHORT), ("dwFlags", wintypes.DWORD),
                    ("hwndTarget", wintypes.HWND)]

    class RAWINPUTHEADER(ctypes.Structure):
        _fields_ = [("dwType", wintypes.DWORD), ("dwSize", wintypes.DWORD), ("hDevice", wintypes.HANDLE),
                    ("wParam", wintypes.WPARAM)]

    class RAWKEYBOARD(ctypes.Structure):
        _fields_ = [("MakeCode", wintypes.USHORT), ("Flags", wintypes.USHORT), ("Reserved", wintypes.USHORT),
                    ("VKey", wintypes.USHORT), ("Message", wintypes.UINT), ("ExtraInformation", wintypes.ULONG)]

    class RAWMOUSE(ctypes.Structure):           # ulButtons: usButtonFlags in the low word, usButtonData in the high
        _fields_ = [("usFlags", wintypes.USHORT), ("ulButtons", wintypes.ULONG), ("ulRawButtons", wintypes.ULONG),
                    ("lLastX", wintypes.LONG), ("lLastY", wintypes.LONG), ("ulExtraInformation", wintypes.ULONG)]

    class RAWDATA(ctypes.Union):
        _fields_ = [("mouse", RAWMOUSE), ("keyboard", RAWKEYBOARD)]

    class RAWINPUT(ctypes.Structure):
        _fields_ = [("header", RAWINPUTHEADER), ("data", RAWDATA)]

    WM_INPUT, WM_TIMER, WM_SETTEXT = 0x00FF, 0x0113, 0x000C
    hinstance = kernel32.GetModuleHandleW(None)

    # A small always-on-top label in the top-right corner (the answer to a tap, "Quieter", hold timer, assignment
    # prompts).
    overlay = user32.CreateWindowExW(0x08 | 0x80 | 0x08000000 | 0x20, "STATIC", "", 0x80000000 | 0x1 | 0x200,
                                     user32.GetSystemMetrics(0) - 460, 24, 420, 34, None, None, hinstance, None)

    def show(text, fraction):
        user32.SetWindowTextW(overlay, text)
        user32.ShowWindow(overlay, 4)          # SW_SHOWNOACTIVATE

    def hide():
        user32.ShowWindow(overlay, 0)

    def held(vk):
        return bool(user32.GetAsyncKeyState(vk) & 0x8000)

    kernel32.OpenEventW.restype = ctypes.c_void_p
    kernel32.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.SetEvent.argtypes = kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)

    def signal(name):
        # The exe waits on these named events: show the player window for a look, then put it back as it was.
        handle = kernel32.OpenEventW(0x0002, False, name)    # EVENT_MODIFY_STATE
        if handle:
            kernel32.SetEvent(handle)
            kernel32.CloseHandle(handle)

    keys_file = KeysFile(settings_path())
    keys = Keys(keys_file.load(), send=Sender(), volume=system_volume, set_volume=set_system_volume,
                show=show, hide=hide, save=keys_file.save, held=held, log=log, clock=lambda: time.monotonic() * 1000,
                peek=lambda: signal("Local\\ADHDPlayerPeek"), unpeek=lambda: signal("Local\\ADHDPlayerUnpeek"))
    log(f"keys started: volume {keys.vol:#04x}, skip {keys.skip:#04x}, code {code[:8]}")
    watch = {"next": 0, "told": None}
    helper_start = HelperStart()

    user32.FindWindowW.restype = wintypes.HWND
    user32.SetPropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.HANDLE]
    handed = user32.RegisterWindowMessageW("ADHDPlayerKeyEvent")

    def helper(hwnd, now):
        """Tell the administrator helper which keys are the player's, and start it when it is turned on and not there."""
        if watch["told"] != (keys.vol, keys.skip):
            watch["told"] = (keys.vol, keys.skip)
            user32.SetPropW(hwnd, "ADHDPlayerVolumeKey", keys.vol)
            user32.SetPropW(hwnd, "ADHDPlayerSkipKey", keys.skip)
        if helper_start.due(now, HELPER.is_file, lambda: user32.FindWindowW(None, HELPER_TITLE)):
            log("starting the administrator helper")
            schtasks = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "schtasks.exe"
            subprocess.Popen([str(schtasks), "/Run", "/TN", HELPER_TASK], creationflags=0x08000000)   # no console

    buffer = ctypes.create_string_buffer(256)
    mouse = {"on": False, "told": False}

    def listen_to_mouse(hwnd):
        """Raw Input hears the mouse while the volume key is down (Keys.wants_mouse), and only then."""
        want = keys.wants_mouse()
        if want == mouse["on"]:
            return
        # generic desktop / mouse: RIDEV_INPUTSINK to our window, or RIDEV_REMOVE (which takes no window)
        device = RAWINPUTDEVICE(1, 2, 0x00000100 if want else 0x00000001, hwnd if want else None)
        if user32.RegisterRawInputDevices(ctypes.byref(device), 1, ctypes.sizeof(RAWINPUTDEVICE)):
            mouse["on"] = want
        elif not mouse["told"]:
            mouse["told"] = True
            log(f"RegisterRawInputDevices for the mouse ({'on' if want else 'off'}) failed {ctypes.get_last_error()}")

    def wndproc(hwnd, msg, wparam, lparam):
        try:
            if msg == WM_INPUT:
                size = wintypes.UINT(len(buffer))
                if user32.GetRawInputData(lparam, 0x10000003, buffer, ctypes.byref(size),
                                          ctypes.sizeof(RAWINPUTHEADER)) > 0:
                    raw = RAWINPUT.from_buffer_copy(buffer.raw[:ctypes.sizeof(RAWINPUT)])
                    now = time.monotonic() * 1000
                    if raw.header.dwType == 1 and raw.data.keyboard.VKey < 0xFF:     # RIM_TYPEKEYBOARD
                        key = raw.data.keyboard
                        vk = sided(key.VKey, key.MakeCode, key.Flags)
                        if key.Flags & 1:   # RI_KEY_BREAK
                            keys.key_up(vk, now)
                        else:
                            keys.key_down(vk, now)
                    elif raw.header.dwType == 0 and mouse_used(raw.data.mouse.ulButtons & 0xFFFF):  # RIM_TYPEMOUSE
                        keys.mouse(now)
                listen_to_mouse(hwnd)
            elif msg == handed:
                handed_over(keys, wparam, bool(lparam), time.monotonic() * 1000)
                listen_to_mouse(hwnd)
            elif msg == WM_TIMER:
                now = time.monotonic() * 1000
                keys.tick(now)
                listen_to_mouse(hwnd)
                helper(hwnd, now)
                if now >= watch["next"]:
                    watch["next"] = now + 2000
                    reload_if_changed(keys, keys_file, log)
        except Exception as error:   # one bad event must never end the keys
            log(f"error {type(error).__name__}: {error}")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    proc = WNDPROC(wndproc)
    cls = WNDCLASSW(lpfnWndProc=proc, hInstance=hinstance, lpszClassName="ADHDPlayerKeys")
    user32.RegisterClassW(ctypes.byref(cls))
    hwnd = user32.CreateWindowExW(0, "ADHDPlayerKeys", "ADHD Player keys", 0, 0, 0, 0, 0, None, None, hinstance, None)
    device = RAWINPUTDEVICE(1, 6, 0x00000100, hwnd)      # generic desktop / keyboard, RIDEV_INPUTSINK
    if not user32.RegisterRawInputDevices(ctypes.byref(device), 1, ctypes.sizeof(RAWINPUTDEVICE)):
        log(f"RegisterRawInputDevices failed {ctypes.get_last_error()}")
        return
    user32.SetTimer(hwnd, 1, 30, None)
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    log("keys stopped")
    kernel32.CloseHandle(mutex)


if __name__ == "__main__":
    try:
        run()
    except Exception as error:  # pragma: no cover
        log(f"fatal {type(error).__name__}: {error}")
        raise
