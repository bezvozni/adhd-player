"""What happens when the player asks Windows for volume change events, step by step (tests/exe/test_volume_live.py
runs it with the exe's own Python when the wait did not wake). desktop/windows/volume.py does the same in a thread
of its own and keeps quiet about errors, so this says which step fails.

    <player>/runtime/python/python.exe volume_probe.py <player folder>

Prints one line per step.
"""
import subprocess
import sys
import threading
import time
import traceback

SET_ELSEWHERE = ("from pycaw.pycaw import AudioUtilities; "
                 "AudioUtilities.GetSpeakers().EndpointVolume.SetMasterVolumeLevelScalar(%s, None)")


def step(text):
    print(text, flush=True)


def probe(player):
    sys.path.insert(0, player)
    heard = threading.Event()
    try:
        from desktop.windows import volume
        started = time.monotonic()
        volume.wait_volume_event(0.01)
        while volume._watch["callback"] is None and time.monotonic() - started < 15:
            time.sleep(0.05)
        step(f"desktop.windows.volume: watch thread registered a callback: {volume._watch['callback'] is not None} "
             f"after {time.monotonic() - started:.2f} s")
    except Exception:
        step("desktop.windows.volume failed:\n" + traceback.format_exc())

    def watch():
        try:
            import comtypes
            from pycaw.callbacks import AudioEndpointVolumeCallback
            from pycaw.pycaw import AudioUtilities
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
            step("CoInitializeEx(multithreaded): ok")

            class Changed(AudioEndpointVolumeCallback):
                def on_notify(self, *args):
                    heard.set()

            endpoint = AudioUtilities.GetSpeakers().EndpointVolume
            step(f"endpoint: {endpoint!r}")
            callback = Changed()
            endpoint.RegisterControlChangeNotify(callback)
            step("RegisterControlChangeNotify: ok")
            watch.keep = (endpoint, callback)
            threading.Event().wait()
        except Exception:
            step("the watch thread failed:\n" + traceback.format_exc())

    threading.Thread(target=watch, daemon=True).start()
    time.sleep(1)
    for level in (0.3, 0.6):
        heard.clear()
        done = subprocess.run([sys.executable, "-c", SET_ELSEWHERE % level], capture_output=True, text=True)
        step(f"another process set {level}: exit {done.returncode} {done.stderr.strip()[-300:]}")
        step(f"the callback heard it within 3 s: {heard.wait(3)}")


if __name__ == "__main__":
    probe(sys.argv[1])
