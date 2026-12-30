"""Windows' own record of the master volume, for the live end-to-end volume test (tests/exe/test_volume_e2e_live.py).

    <player>/runtime/python/python.exe volume_observer.py <out.jsonl> <parent pid> [events|sessions]

The end-to-end test does not take the player's word for the Windows volume. This process registers with Windows for
the master volume's change events (IAudioEndpointVolumeCallback) and appends one JSON line to <out.jsonl> for each:

    {"kind": "event", "t": <clock() when Windows called>, "scalar": 0..1, "muted": bool, "db": <dB or null>,
     "null_context": <the event's context GUID was GUID_NULL>, "context": "<that GUID>"}

Every "t" is `clock()`: the system's wall clock in seconds since 1970, read to a fraction of a microsecond. The test
process reads the same clock (tests/exe/e2e.py imports `clock` from here), so their times compare directly.

`db` is read right after the event and is null when Windows had moved on by then (the next line has it). A set made
with no event context (pycaw with None, as today's player code and a hand stand-in do) arrives with GUID_NULL; a set
the new volume owner makes carries its own GUID (design of #280). Lines of other kinds: "start" (the endpoint, its
range and step, the COM apartment), "read" (a change seen by the 0.2 s re-read with no event for it) and "error".

Every reading (read()) is one moment of Windows. Its dB, scalar and mute come from three calls, and a set can land
between two of them, so it is taken twice and kept only when both agree; a "read" line's "t" lies between the two,
where Windows held what the line says. A single read could pair the old dB with the new scalar, stamped after
Windows' event for that set, and put the harness's timeline back one step until the next event.

With `sessions` it writes, to its own file, a "sessions" line every 5 s instead: which programs have an audio session
on the endpoint and whether it is active. That listing asks every audio program's process for its name and runs
Python for tens of milliseconds, so it is a process of its own: Windows' callback needs this process's GIL to run, and
a listing on a thread here would make the event's "t" late by as long as it held it.

It runs on the exe's bundled Python because that is where comtypes and pycaw are, and it uses the multithreaded
apartment so Windows can call it without a message loop. The callback only copies what Windows hands it: the
notification's memory is valid during the call only, and Windows waits for the call. The process ends by itself when
the test process that started it is gone.
"""
import ctypes
import json
import os
import queue
import sys
import threading
import time
import traceback
import uuid

NULL_GUID = bytes(16)
RE_READ_S, SESSIONS_EVERY_S = 0.2, 5.0
READ_TRIES = 5                            # readings that may disagree in a row before a pass gives up
_FILETIME_EPOCH_S = 11644473600          # from 1601-01-01, where Windows counts its time, to 1970-01-01


def _precise_clock():
    if sys.platform != "win32":
        return None
    try:
        function = ctypes.windll.kernel32.GetSystemTimePreciseAsFileTime
    except AttributeError:                # older than Windows 8
        return None
    function.argtypes, function.restype = (ctypes.POINTER(ctypes.c_uint64),), None
    return function


_PRECISE = _precise_clock()


def clock():
    """The wall clock in seconds since 1970, for every time the observer and the end-to-end test compare. On Windows
    it is GetSystemTimePreciseAsFileTime: Python 3.11's time.time() there reads the coarse system time, which moves
    only at the timer tick (0.5 to 15.6 ms; on the runner two events half a millisecond apart got one time). Elsewhere
    it is time.time()."""
    if _PRECISE is None:
        return time.time()
    value = ctypes.c_uint64()
    _PRECISE(ctypes.byref(value))
    return value.value / 1e7 - _FILETIME_EPOCH_S


def apartment():
    """The calling thread's COM apartment: "MTA", "STA", "main STA", or a number."""
    kind, qualifier = ctypes.c_int(), ctypes.c_int()
    try:
        ctypes.oledll.ole32.CoGetApartmentType(ctypes.byref(kind), ctypes.byref(qualifier))
    except OSError:                   # no COM on this thread
        return None
    return {0: "STA", 1: "MTA", 2: "NA", 3: "main STA"}.get(kind.value, kind.value)


def writer(out):
    lock = threading.Lock()

    def write(line):
        text = json.dumps(line, ensure_ascii=False) + "\n"
        with lock, open(out, "a", encoding="utf-8") as f:   # one line must never split another
            f.write(text)
    return write


def sessions(out, parent):
    """Every SESSIONS_EVERY_S, a "sessions" line: the programs with an audio session on the default endpoint, the one
    whose volume the events are about, and whether each is active. Ends when `parent` is gone."""
    write = writer(out)
    try:
        sys.coinit_flags = 0          # COINIT_MULTITHREADED, as in main()
        import comtypes               # noqa: F401  initialises COM on this thread
        import psutil
        from pycaw.pycaw import AudioUtilities
    except Exception:
        write({"kind": "error", "t": clock(), "text": traceback.format_exc()})
        return 1
    while True:
        try:
            seen = []
            for session in AudioUtilities.GetAllSessions():
                process = session.Process
                seen.append({"pid": session.ProcessId, "process": process.name() if process else None,
                             "active": session.State == 1})
            write({"kind": "sessions", "t": clock(), "sessions": seen})
        except Exception as error:
            write({"kind": "sessions", "t": clock(), "error": f"{type(error).__name__}: {error}"})
        until = time.monotonic() + SESSIONS_EVERY_S
        while True:
            if not psutil.pid_exists(parent):
                return 0
            left = until - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(1.0, left))


def main(out, parent):
    write = writer(out)
    events = queue.SimpleQueue()
    try:
        sys.coinit_flags = 0          # COINIT_MULTITHREADED: comtypes initialises COM this way when first imported
        import comtypes               # noqa: F401  initialises COM on this thread
        import psutil
        from pycaw.callbacks import AudioEndpointVolumeCallback
        from pycaw.pycaw import AudioUtilities

        class Watch(AudioEndpointVolumeCallback):
            def on_notify(self, new_volume, new_mute, event_context, channels, channel_volumes):
                guid = ctypes.string_at(ctypes.addressof(event_context.contents), 16)
                events.put((clock(), float(new_volume), bool(new_mute), guid))

        device = AudioUtilities.GetSpeakers()
        endpoint = device.EndpointVolume
        callback = Watch()
        endpoint.RegisterControlChangeNotify(callback)

        def state():
            return (float(endpoint.GetMasterVolumeLevel()), float(endpoint.GetMasterVolumeLevelScalar()),
                    bool(endpoint.GetMute()))

        def read():
            """(t, (db, scalar, muted)): what Windows held at clock() t, or (None, None) when it moved during each of
            READ_TRIES readings. The owner's set can land between two of state()'s three calls; a re-read that paired
            the old dB with the new scalar, written after Windows' event for the step, put the harness's Windows a
            step back, and the page's make-up gain read 0.46 dB louder for one step that was never played (the f1
            failure on the runner fits this to the millisecond, #285)."""
            for _ in range(READ_TRIES):
                before = state()
                at = clock()
                if state() == before:
                    db, scalar, muted = before
                    return at, (round(db, 3), round(scalar, 6), muted)
            return None, None

        held_at, now = read()
        if now is None:
            raise RuntimeError("Windows' volume moved during every reading at the start")
        db, scalar, muted = now
        low, high, inc = (round(float(v), 4) for v in endpoint.GetVolumeRange()[:3])
        step, steps = endpoint.GetVolumeStepInfo()
        write({"kind": "start", "t": held_at, "pid": os.getpid(), "db": db, "scalar": scalar, "muted": muted,
               "range": [low, high, inc], "steps": [int(step), int(steps)],
               "hardware": int(endpoint.QueryHardwareSupport()), "device": device.id,
               "name": device.FriendlyName, "apartment": apartment()})
    except Exception:
        write({"kind": "error", "t": clock(), "text": traceback.format_exc()})
        return 1

    last, failed, alive_at = (db, scalar, muted), None, time.monotonic()
    while True:
        try:
            item = events.get(timeout=RE_READ_S)
        except queue.Empty:
            item = None
        try:
            held_at, now = read()
            failed = None
        except Exception as error:
            held_at, now = None, None
            if f"{type(error).__name__}: {error}" != failed:     # one line per new error, not five a second
                failed = f"{type(error).__name__}: {error}"
                write({"kind": "error", "t": clock(), "text": traceback.format_exc()})
        if item is not None:
            at, scalar, muted, guid = item
            fresh = now is not None and abs(now[1] - scalar) < 1e-6 and now[2] == muted
            write({"kind": "event", "t": at, "scalar": round(scalar, 6), "muted": muted,
                   "db": now[0] if fresh else None, "null_context": guid == NULL_GUID,
                   "context": str(uuid.UUID(bytes_le=guid))})
            if fresh:
                last = now
        elif now is not None and now != last:
            write({"kind": "read", "t": held_at, "db": now[0], "scalar": now[1], "muted": now[2]})
            last = now
        if time.monotonic() - alive_at >= 1.0:
            alive_at = time.monotonic()
            if not psutil.pid_exists(parent):
                return 0


if __name__ == "__main__":
    mode = sys.argv[3] if len(sys.argv) > 3 else "events"
    sys.exit((sessions if mode == "sessions" else main)(sys.argv[1], int(sys.argv[2])))
