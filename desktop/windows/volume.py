# -*- coding: utf-8 -*-
"""Windows system (master endpoint) volume as 0..100, via pycaw.

The player keys (desktop/windows/hotkeys/keys.py) read and set the volume through this module too, so the
worker and the volume key see the same master endpoint.

COM is per thread: the player's HTTP server answers each request on its own thread, and a thread that never
initialized COM gets "CoInitialize has not been called" (/api/volume returned null after 04.12).
"""
import threading

_com = threading.local()


def _volume_interface():
    import comtypes
    from pycaw.pycaw import AudioUtilities
    if not getattr(_com, "ready", False):
        comtypes.CoInitialize()
        _com.ready = True
    return AudioUtilities.GetSpeakers().EndpointVolume


def system_volume():
    try:
        return round(_volume_interface().GetMasterVolumeLevelScalar() * 100)
    except Exception:
        return None


def set_system_volume(level):
    level = max(0, min(100, int(level)))
    try:
        _volume_interface().SetMasterVolumeLevelScalar(level / 100.0, None)
    except Exception:
        pass
    return system_volume()


def system_volume_db():
    """The master volume in decibels (Windows' own taper: equal steps sound equal), or None."""
    try:
        return round(float(_volume_interface().GetMasterVolumeLevel()), 3)
    except Exception:
        return None


def set_system_volume_db(db):
    """Set the master volume in decibels, kept inside the device's range; returns the new value (or None)."""
    try:
        endpoint = _volume_interface()
        low, high = endpoint.GetVolumeRange()[:2]
        endpoint.SetMasterVolumeLevel(max(float(low), min(float(high), float(db))), None)
    except Exception:
        pass
    return system_volume_db()


# The owner 2026-12-08: the page's Windows bar mirrors the real volume at once. Windows tells us about every change of the
# master volume (IAudioEndpointVolumeCallback); a waiting /api/volume-wait request wakes on it instead of polling.
_changed = threading.Condition()
_watch = {"started": False, "callback": None, "endpoint": None}


def _watch_thread():
    try:
        import comtypes
        from pycaw.callbacks import AudioEndpointVolumeCallback

        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)   # callbacks then arrive without a message loop
        except OSError:
            # comtypes already initialized COM in this thread, as a single-threaded apartment, when this thread was
            # the first to import it (#130). Windows calls the volume callback on a thread of its own either way.
            pass
        _com.ready = True

        class Changed(AudioEndpointVolumeCallback):
            def on_notify(self, *args):
                with _changed:
                    _changed.notify_all()

        endpoint = _volume_interface()
        callback = Changed()
        endpoint.RegisterControlChangeNotify(callback)
        _watch["endpoint"], _watch["callback"] = endpoint, callback   # keep both alive
        threading.Event().wait()
    except Exception:
        pass


def wait_volume_event(timeout):
    """Sleep until Windows reports a volume change or `timeout` seconds pass."""
    if not _watch["started"]:
        _watch["started"] = True
        threading.Thread(target=_watch_thread, name="volume-events", daemon=True).start()
    with _changed:
        _changed.wait(timeout)
