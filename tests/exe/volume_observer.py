"""Windows' own record of the master volume, for the live end-to-end volume test (tests/exe/test_volume_e2e_live.py).

    <player>/runtime/python/python.exe volume_observer.py <out.jsonl> <parent pid>

The end-to-end test does not take the player's word for the Windows volume. This process registers with Windows for
the master volume's change events (IAudioEndpointVolumeCallback) and appends one JSON line to <out.jsonl> for each:

    {"kind": "event", "t": <time.time() when Windows called>, "scalar": 0..1, "muted": bool, "db": <dB or null>,
     "null_context": <the event's context GUID was GUID_NULL>, "context": "<that GUID>"}

`db` is read right after the event and is null when Windows had moved on by then (the next line has it). A set made
with no event context (pycaw with None, as today's player code and a hand stand-in do) arrives with GUID_NULL; a set
the new volume owner makes carries its own GUID (design of #280). Lines of other kinds: "start" (the endpoint, its
range and step, the COM apartment), "read" (a change seen by the 0.2 s re-read with no event for it), "sessions"
(every 5 s: which programs have an audio session on the endpoint and whether it is active) and "error".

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


def apartment():
    """The calling thread's COM apartment: "MTA", "STA", "main STA", or a number."""
    kind, qualifier = ctypes.c_int(), ctypes.c_int()
    try:
        ctypes.oledll.ole32.CoGetApartmentType(ctypes.byref(kind), ctypes.byref(qualifier))
    except OSError:                   # no COM on this thread
        return None
    return {0: "STA", 1: "MTA", 2: "NA", 3: "main STA"}.get(kind.value, kind.value)


def main(out, parent):
    lock = threading.Lock()

    def write(line):
        text = json.dumps(line, ensure_ascii=False) + "\n"
        with lock, open(out, "a", encoding="utf-8") as f:   # two threads write; one line must never split another
            f.write(text)

    events = queue.SimpleQueue()
    try:
        sys.coinit_flags = 0          # COINIT_MULTITHREADED: comtypes initialises COM this way when first imported
        import comtypes               # initialises COM on this thread
        import psutil
        from pycaw.callbacks import AudioEndpointVolumeCallback
        from pycaw.pycaw import AudioUtilities

        class Watch(AudioEndpointVolumeCallback):
            def on_notify(self, new_volume, new_mute, event_context, channels, channel_volumes):
                guid = ctypes.string_at(ctypes.addressof(event_context.contents), 16)
                events.put((time.time(), float(new_volume), bool(new_mute), guid))

        device = AudioUtilities.GetSpeakers()
        endpoint = device.EndpointVolume
        callback = Watch()
        endpoint.RegisterControlChangeNotify(callback)

        def read():
            return (round(float(endpoint.GetMasterVolumeLevel()), 3),
                    round(float(endpoint.GetMasterVolumeLevelScalar()), 6), bool(endpoint.GetMute()))

        db, scalar, muted = read()
        low, high, inc = (round(float(v), 4) for v in endpoint.GetVolumeRange()[:3])
        step, steps = endpoint.GetVolumeStepInfo()
        write({"kind": "start", "t": time.time(), "pid": os.getpid(), "db": db, "scalar": scalar, "muted": muted,
               "range": [low, high, inc], "steps": [int(step), int(steps)],
               "hardware": int(endpoint.QueryHardwareSupport()), "device": device.id,
               "name": device.FriendlyName, "apartment": apartment()})
    except Exception:
        write({"kind": "error", "t": time.time(), "text": traceback.format_exc()})
        return 1

    def list_sessions():
        # Listing the sessions asks every audio program's process for its name and takes tens of milliseconds, so it
        # runs on its own thread: the event lines must reach the file at once, because the test trusts a reading only
        # when no event line around it arrives within a tenth of a second (Ear.GAP_S in e2e.py).
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except Exception:             # the thread still joins the process's multithreaded apartment implicitly
            write({"kind": "error", "t": time.time(), "text": traceback.format_exc()})
        while True:
            try:
                seen = []
                for session in AudioUtilities.GetAllSessions():
                    process = session.Process
                    seen.append({"pid": session.ProcessId, "process": process.name() if process else None,
                                 "active": session.State == 1})
                write({"kind": "sessions", "t": time.time(), "sessions": seen})
            except Exception as error:
                write({"kind": "sessions", "t": time.time(), "error": f"{type(error).__name__}: {error}"})
            time.sleep(SESSIONS_EVERY_S)

    threading.Thread(target=list_sessions, daemon=True).start()
    last, failed, alive_at = (db, scalar, muted), None, time.monotonic()
    while True:
        try:
            item = events.get(timeout=RE_READ_S)
        except queue.Empty:
            item = None
        try:
            now = read()
            failed = None
        except Exception as error:
            now = None
            if f"{type(error).__name__}: {error}" != failed:     # one line per new error, not five a second
                failed = f"{type(error).__name__}: {error}"
                write({"kind": "error", "t": time.time(), "text": traceback.format_exc()})
        if item is not None:
            at, scalar, muted, guid = item
            fresh = now is not None and abs(now[1] - scalar) < 1e-6 and now[2] == muted
            write({"kind": "event", "t": at, "scalar": round(scalar, 6), "muted": muted,
                   "db": now[0] if fresh else None, "null_context": guid == NULL_GUID,
                   "context": str(uuid.UUID(bytes_le=guid))})
            if fresh:
                last = now
        elif now is not None and now != last:
            write({"kind": "read", "t": time.time(), "db": now[0], "scalar": now[1], "muted": now[2]})
            last = now
        if time.monotonic() - alive_at >= 1.0:
            alive_at = time.monotonic()
            if not psutil.pid_exists(parent):
                return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], int(sys.argv[2])))
