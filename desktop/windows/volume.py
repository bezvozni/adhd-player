# -*- coding: utf-8 -*-
"""The Windows system (master endpoint) volume, via pycaw.

Two ways in, for two kinds of caller:

- The old functions (system_volume, set_system_volume, system_volume_db, set_system_volume_db, wait_volume_event)
  work from any thread and any process: the player keys (desktop/windows/hotkeys/keys.py), the worker's HTTP
  threads and the live tests (tests/exe). Each returns a value or None and never raises. Their sets carry no event
  context (NULL), so Windows' change events report them as somebody else's change.
- `Endpoint` (#284, step 3 of the volume module #280) is for the one thread that will own the Windows volume. It
  opens the default output device once, tells its own changes from everybody else's by a per-set event id, never
  overwrites a change the listener made a moment before (compare-and-set), snaps targets to the device's own
  volume steps and says honestly when a set failed or could not be read back. Each reading is one moment of
  Windows: its three calls are repeated until two passes agree, so a change landing between them never pairs the
  old dB with the new percent (Endpoint._get). The owner 2026-12-04: every automatic change is inaudible and the
  player is never louder than the listener's level; that needs to know exactly what Windows did.

COM is per thread: the player's HTTP server answers each request on its own thread, and a thread that never
initialized COM gets "CoInitialize has not been called" (/api/volume returned null after 04.12).
"""
import math
import os
import sys
import threading

_com = threading.local()

# COM error codes, as unsigned 32-bit numbers (_hresult() turns Python's signed ones into these).
RPC_E_CHANGED_MODE = 0x80010106            # this thread already joined the other apartment
E_INVALIDARG = 0x80070057                  # e.g. a dB level outside GetVolumeRange
E_NOTFOUND = 0x80070490                    # GetDefaultAudioEndpoint: Windows has no output device
AUDCLNT_E_DEVICE_INVALIDATED = 0x88890004  # the device went away (unplugged, disabled, audio service restarted)


def _hresult(error):
    """The HRESULT of a COMError or an OSError from COM as an unsigned 32-bit number, or None."""
    code = getattr(error, "hresult", None)
    if code is None:
        code = getattr(error, "winerror", None)
    if code is None and error.args and isinstance(error.args[0], int):
        code = error.args[0]
    return None if code is None else code & 0xFFFFFFFF


def _volume_interface():
    import comtypes
    from pycaw.pycaw import AudioUtilities
    if not getattr(_com, "ready", False):
        try:
            comtypes.CoInitialize()
        except OSError as error:
            # This thread already joined the multithreaded apartment (an Endpoint's owner thread does, #284): COM
            # is ready here, only in the other mode, and the volume calls work the same.
            if _hresult(error) != RPC_E_CHANGED_MODE:
                raise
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
# master volume (IAudioEndpointVolumeCallback); a waiting /api/volume-wait request wakes on it instead of polling. This
# module-level watch serves /api/volume-wait only when no volume owner runs; the owner's Endpoint has its own callback.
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


# ---- the Endpoint: one owner thread, compare-and-set, own changes told apart (#284) ----------------------------

E_RENDER, E_MULTIMEDIA = 0, 1        # pycaw.constants EDataFlow.eRender and ERole.eMultimedia, as pycaw GetSpeakers
SESSION_ACTIVE = 1                   # AudioSessionState.Active
HARDWARE_VOLUME = 0x1                # ENDPOINT_HARDWARE_SUPPORT_VOLUME in QueryHardwareSupport's mask
CHANGED_DB = 0.01                    # a reading this far from the basis means somebody else moved Windows
READ_TRIES = 5                       # readings after the first that may each differ from the one before (_get)
# The processes whose audio session on the endpoint means the player page plays there. The desktop window is Edge
# WebView2; the page also opens in an ordinary browser. Chromium browsers play from an audio-service process with
# the browser's own image name.
BROWSER_PROCESSES = frozenset({"msedgewebview2", "msedge", "chrome", "firefox", "opera", "brave", "vivaldi"})


def _describe(where, error):
    """A one-line text for a failed COM call: where, the HRESULT in hex, and Windows' message."""
    code = _hresult(error)
    text = getattr(error, "text", None)
    if text is None and len(error.args) > 1 and isinstance(error.args[1], str):
        text = error.args[1]
    if text is None:
        text = str(error)
    return f"{where} failed: {type(error).__name__}" + (f" 0x{code:08X}" if code is not None else "") + \
        (f" {text}" if text else "")


def _join_multithreaded_apartment():
    """Initialize COM on this thread as a multithreaded apartment. True when this call must be balanced by
    CoUninitialize, False when the thread already had COM.

    The owner thread waits on a queue and runs no window message loop. In a multithreaded apartment Windows calls
    the callbacks directly on threads of its own and nothing has to be delivered into the owner thread; a
    single-threaded apartment would need that message loop. comtypes initializes COM in the thread that imports it
    first, as a single-threaded apartment unless sys.coinit_flags says otherwise (#130), so the flag is set to
    COINIT_MULTITHREADED (0) around that first import and put back after it, which leaves every other thread as it
    was.
    """
    if "comtypes" not in sys.modules:
        missing = object()
        before = getattr(sys, "coinit_flags", missing)
        sys.coinit_flags = 0
        try:
            import comtypes  # noqa: F401  (initializes COM in this thread, now as MTA)
        finally:
            if before is missing:
                del sys.coinit_flags
            else:
                sys.coinit_flags = before
    import comtypes
    try:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)    # S_FALSE (already MTA here) does not raise
    except OSError as error:
        if _hresult(error) != RPC_E_CHANGED_MODE:
            raise
        return False    # another apartment came first on this thread: it stays, and close() leaves it alone
    return True


class Unsettled(Exception):
    """Windows' volume changed between every two readings of one Endpoint._get(): no reading of one moment."""


def _finite(value):
    """A real number that a set can use (a bool is not one, although Python counts it as an int)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _process_name(pid):
    """The image name of a process in lower case without '.exe', or '' when it is gone or cannot be read."""
    try:
        import psutil       # the runtime ships it (pycaw needs it)
        name = psutil.Process(pid).name().lower()
    except Exception:
        return ""
    return name[:-4] if name.endswith(".exe") else name


def _callback_classes(callbacks):
    """The two callback classes on pycaw's bases. Windows calls them on threads of its own. Following Microsoft's
    rules for these interfaces, they never block, never call COM and never release an audio object; they also take
    no lock and log nothing (a lock there can deadlock an UnregisterControlChangeNotify on the owner thread). They
    copy their data into a tuple and put it on the owner's queue.SimpleQueue, whose put() is safe from any thread.
    Setting `events` to None makes a callback that starts after that put nothing. A callback that was already
    running can still put its event, so an event of a device the owner has just left can reach the queue."""

    class VolumeCallback(callbacks.AudioEndpointVolumeCallback):
        def __init__(self, events, prefix):
            super().__init__()
            self.events, self.prefix = events, prefix

        def on_notify(self, new_volume, new_mute, event_context, channels, channel_volumes):
            events = self.events
            if events is None:
                return
            try:
                # The event id lives in Windows' notification structure only during this call: compare it now.
                # A set without an id (the old functions, the Windows flyout, another program) never matches.
                own = bool(event_context) and bytes(event_context.contents)[:len(self.prefix)] == self.prefix
            except Exception:
                own = False
            try:
                events.put(("volume", own, float(new_volume), bool(new_mute)))
            except Exception:
                pass

    class DeviceClient(callbacks.MMNotificationClient):
        def __init__(self, events):
            super().__init__()
            self.events = events

        def on_default_device_changed(self, flow, flow_id, role, role_id, default_device_id):
            # Windows calls this once per role (console, multimedia, communications) and for microphones too. Only
            # the output device of the multimedia role is the one the Endpoint controls (pycaw GetSpeakers). A NULL
            # id means no output device is left.
            events = self.events
            if events is None or flow_id != E_RENDER or role_id != E_MULTIMEDIA:
                return
            try:
                events.put(("device", flow, role, str(default_device_id) if default_device_id else None))
            except Exception:
                pass

    return VolumeCallback, DeviceClient


class Endpoint:
    """The default output device's master volume, for one owner thread.

    Create it on the thread that will own the Windows volume and use it only there. Windows' change events arrive
    on `events` (a queue.SimpleQueue) as tuples:

        ("volume", own, scalar, muted)        own: the change came from a set of this Endpoint
        ("device", flow, role, device_id)     the default output device changed; device_id None: no device left

    A "volume" event only says that the volume changed, maybe by this Endpoint's own set. The owner answers every
    one with read() and uses that reading. It never takes the event's scalar as the reading: events can come late,
    and one from a device the Endpoint has just left can still arrive after reacquire() (a callback that was
    already running when the device was released). `own` tells whose change it was, for the log.

    After a "device" event, and whenever a call failed (`needs_reacquire`), the owner calls reacquire() on its own
    thread; Microsoft forbids releasing an endpoint or unregistering a callback inside a callback. Every method
    except the constructor returns a result instead of raising for anything Windows does.

    The device rule. After every reacquire(), for any reason, the owner compares device_id() with the id it had
    just before that call (a failure does not change device_id(); only reacquire() and close() do). If they differ,
    it sends flow.device(device_id(), db, pct, muted, inc_db, now, top_db=top_db) with reacquire()'s reading, or
    with None, None, False when there is none, and never flow.reading(). The "device" event for that switch may never come: a
    reacquire after a failure makes a new device enumerator, and Windows can still deliver the switch to the old
    one, whose callback then puts nothing on the queue. If the ids are the same, the reading goes to
    flow.reading(db, pct, muted, now) like any reading, as None, None, False when there is none.
    A device() sent with no reading needs nothing more. While the flow leads, it applies the silence clamp (R7) at
    the first finite reading after Windows was unknown, as device() does, so the next flow.reading() of that same
    device cannot leave the music above its level.
    """

    def __init__(self, events):
        self._thread = threading.get_ident()
        self._events = events
        self._com_owned = _join_multithreaded_apartment()
        import comtypes
        from pycaw import callbacks
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume, IAudioSessionControl2, IAudioSessionManager2
        self._comtypes, self._utilities = comtypes, AudioUtilities
        self._IAudioEndpointVolume, self._IAudioSessionManager2 = IAudioEndpointVolume, IAudioSessionManager2
        self._IAudioSessionControl2 = IAudioSessionControl2
        self._VolumeCallback, self._DeviceClient = _callback_classes(callbacks)
        # Each set carries its own event id: this instance's random 8-byte prefix and a counter. Windows hands the
        # id back in the change event, so only this instance's sets come back as own: not the old functions'
        # (NULL), not keys.py in another process, not a second Endpoint.
        prefix = os.urandom(8)
        while not any(prefix):
            prefix = os.urandom(8)
        self.guid_prefix = prefix
        self._sets = 0
        self.needs_reacquire = False    # a COM call failed: the owner should call reacquire()
        self.last_error = None          # the text of the last failure, for the owner's log
        self.range_db = None            # (min, max, increment) of the open device, read at every acquire
        self.hardware = None            # its QueryHardwareSupport mask
        self._enumerator = self._client = None
        self._device = self._device_id = self._volume = self._callback = self._sessions = None
        if self._watch_devices():
            self._acquire()

    # ---- device lifetime ----

    def _check_thread(self):
        if threading.get_ident() != self._thread:
            raise RuntimeError("an Endpoint is used only on the thread that created it")

    def _fail(self, where, error):
        self.last_error = _describe(where, error)
        self.needs_reacquire = True

    def _watch_devices(self):
        """Create the device enumerator and register for default-device changes."""
        try:
            enumerator = self._utilities.GetDeviceEnumerator()
            client = self._DeviceClient(self._events)
            enumerator.RegisterEndpointNotificationCallback(client)
        except Exception as error:
            self._fail("watching output devices", error)
            return False
        self._enumerator, self._client = enumerator, client
        return True

    def _unwatch_devices(self):
        enumerator, client = self._enumerator, self._client
        self._enumerator = self._client = None
        if client is not None:
            client.events = None
            try:
                enumerator.UnregisterEndpointNotificationCallback(client)
            except Exception:
                pass

    def _acquire(self):
        """Open the default output device, read its range and hardware support, and register the volume callback.
        No output device at all, or one that cannot be opened (then `needs_reacquire`), leaves the Endpoint without a
        device."""
        try:
            device = self._enumerator.GetDefaultAudioEndpoint(E_RENDER, E_MULTIMEDIA)
        except Exception as error:
            if _hresult(error) == E_NOTFOUND:
                self.last_error = "no output device"    # not a failure: a "device" event brings the next one
            else:
                self._fail("finding the output device", error)
            return
        try:
            device_id = str(device.GetId())
            volume = device.Activate(self._IAudioEndpointVolume._iid_, self._comtypes.CLSCTX_ALL, None) \
                .QueryInterface(self._IAudioEndpointVolume)
            low, high, increment = (float(value) for value in volume.GetVolumeRange())
            hardware = int(volume.QueryHardwareSupport())
            callback = self._VolumeCallback(self._events, self.guid_prefix)
            volume.RegisterControlChangeNotify(callback)
        except Exception as error:
            self._fail("opening the output device", error)
            return
        self._device, self._device_id, self._volume, self._callback = device, device_id, volume, callback
        self.range_db, self.hardware = (low, high, increment), hardware

    def _release(self):
        volume, callback = self._volume, self._callback
        self._device = self._device_id = self._volume = self._callback = self._sessions = None
        self.range_db = self.hardware = None
        if callback is not None:
            callback.events = None      # a callback that starts from now on puts nothing (see Endpoint)
            try:
                volume.UnregisterControlChangeNotify(callback)
            except Exception:
                pass

    def reacquire(self):
        """Unregister from the old device, release it, open the current default, register, then read the baseline:
        (db, pct, muted), or None when there is no device or it failed again (`needs_reacquire`, `last_error`).
        After a failure the device enumerator is made anew as well, since a restart of the Windows audio service
        leaves the old one dead; after a plain device change it is kept."""
        self._check_thread()
        renew = self.needs_reacquire or self._enumerator is None
        self._release()
        self.needs_reacquire, self.last_error = False, None
        if renew:
            self._unwatch_devices()
            if not self._watch_devices():
                return None
        self._acquire()
        return self.read() if self._volume is not None else None

    def close(self):
        """Unregister both callbacks, release the device, and end COM on this thread if the Endpoint started it."""
        self._check_thread()
        self._release()
        self._unwatch_devices()
        if self._com_owned:
            self._com_owned = False
            try:
                self._comtypes.CoUninitialize()
            except Exception:
                pass

    def device_id(self):
        """The open device's endpoint id (IMMDevice.GetId), or None without a device."""
        self._check_thread()
        return self._device_id

    @property
    def inc_db(self):
        """The device's volume increment in dB, 0.0 when unknown."""
        return self.range_db[2] if self.range_db and self.range_db[2] > 0 else 0.0

    @property
    def top_db(self):
        """The device's 100% in dB (the top of GetVolumeRange), None when unknown."""
        return self.range_db[1] if self.range_db else None

    @property
    def hardware_volume(self):
        """Whether the device sets its volume in hardware (in steps of the increment)."""
        return bool(self.hardware is not None and self.hardware & HARDWARE_VOLUME)

    # ---- reading and setting ----

    def read(self):
        """(db, pct, muted) as Windows has them now, one moment of it (see _get), or None without a device or when
        the read failed. Windows changing during every reading of _get is a failed read too (`needs_reacquire`,
        `last_error`), so the owner answers it as any other: flow.reading(None, None, False, now) and a reacquire."""
        self._check_thread()
        if self._volume is None:
            return None
        try:
            return self._get()
        except Exception as error:
            self._fail("reading the volume", error)
            return None

    def _get(self):
        """(db, pct, muted) of the open device at one moment; raises what COM raises, or Unsettled.

        Windows gives the three in three calls, and a change can land between two of them: the listener's hand,
        another program, a device that moves itself. One pass could then pair the old dB with the new percent, and a
        compare-and-set would take that old dB for its basis and overwrite the listener's change. So the reading is
        taken again, and kept once two in a row agree; after READ_TRIES more readings that each differ from the one
        before, Unsettled, which every caller treats as a failed read: read() gives None, a set's read-back is tried
        once more and then 'unknown', and _begin's reading makes the set 'failed'. Two that agree mean that the
        volume held from the first one's dB call to the second one's percent call, unless it went back and forth
        between the same two values in step with the calls (three changes within two readings)."""
        before = self._reading()
        for _ in range(READ_TRIES):
            now = self._reading()
            if now == before:
                return now
            before = now
        raise Unsettled(f"Windows' volume changed between every two of {READ_TRIES + 1} readings")

    def _reading(self):
        """One pass of the three calls, rounded as the Endpoint gives them; not one moment by itself (see _get)."""
        db = float(self._volume.GetMasterVolumeLevel())
        scalar = float(self._volume.GetMasterVolumeLevelScalar())
        muted = bool(self._volume.GetMute())
        return round(db, 3), round(scalar * 100, 3), muted

    def _snap(self, basis_db, target_db):
        """The target inside the device's range and on its grid min + k * increment, rounded toward the basis: a
        raise never ends above the target and a lowering never below it. Microsoft: a device with hardware volume
        goes to the closest step but reports the level that was asked, so an off-grid raise could be heard louder
        than reported. None when no grid point lies between the basis and the target: nothing to set."""
        low, high, increment = self.range_db
        target = max(low, min(high, target_db))
        if increment > 0:
            steps = (target - low) / increment
            if target_db > basis_db:
                steps = math.floor(steps + 1e-6)
            elif target_db < basis_db:
                steps = math.ceil(steps - 1e-6)
            else:
                steps = round(steps)
            target = max(low, min(high, low + steps * increment))
        if target_db > basis_db and target > basis_db + 1e-3:
            return target
        if target_db < basis_db and target < basis_db - 1e-3:
            return target
        return None

    def _next_guid(self):
        self._sets += 1
        return self._comtypes.GUID.from_buffer_copy(self.guid_prefix + self._sets.to_bytes(8, "big"))

    def _begin(self, basis_db, target):
        """The common start of a set: the current reading, or the result that ends the set before it starts."""
        if not (_finite(basis_db) and _finite(target)):
            return None, ("failed", "the basis or the target is not a finite number")
        now = self.read()
        if now is None:
            return None, ("failed", self.last_error or "no output device")
        if abs(now[0] - basis_db) > CHANGED_DB:
            return now, ("changed",) + now      # somebody moved Windows since the basis: never overwrite it
        return now, None

    def _write(self, method, value):
        """Set with a fresh own event id and read back what Windows has now. The result is what Windows reports
        after the set, not what was asked: another writer or the device itself may have put it elsewhere."""
        try:
            getattr(self._volume, method)(value, self._next_guid())
        except Exception as error:
            self._fail(method, error)
            return "failed", self.last_error
        # Windows moved. A read-back that fails is tried once more; if it fails again the move stays unknown.
        for _ in range(2):
            try:
                return ("moved",) + self._get()
            except Exception as error:
                failure = error
        self._fail("reading the volume back after a set", failure)
        return "unknown", self.last_error

    def compare_and_set(self, basis_db, target_db):
        """Move Windows from `basis_db` to `target_db` (dB), unless it is no longer at the basis.

        ('changed', db, pct, muted): Windows differs from the basis by more than CHANGED_DB; nothing was set.
        ('moved', db, pct, muted): set (clamped, snapped toward the basis) and read back; the reading is what
            Windows has now, which can differ from the target. Also when there was nothing to set (no grid point
            between basis and target, or the basis already at the end of the range).
        ('failed', text): nothing was set: no device, a basis or target that is not a finite number, or Windows
            failed the reading before the set (also by changing during every reading of it, see _get) or refused
            the set (these two set `needs_reacquire`).
        ('unknown', text): the set went through, but Windows could not be read back, even on a second try (a failed
            call, or a change during every reading); then `needs_reacquire`. The owner then:
            1. calls flow.set_result(action, 'unknown', None, None, now), with no reading in it;
            2. reads Windows again at once with reacquire() (`needs_reacquire` is always set after 'unknown'), and
               does not wait for the next sanity read;
            3. sends that reading by the device rule (see Endpoint): flow.device(...) if device_id() changed, also
               to None when no device is left; otherwise flow.reading(db, pct, muted, now), or
               flow.reading(None, None, False, now) when reacquire() gave no reading.
            Either call ends the set's wait for its read-back, and so does flow.follow(). From a flow.reading()
            read-back the flow re-baselines: it never opens or extends a gesture, never likes and never changes a
            level from it. After a raise (step_up or tap), whatever Windows went above the planned target comes off
            the gain (down to -40 dB), so the music is never louder than planned; when Windows landed short of the
            target or did not move, the gain is not raised to make up for it, and the music is that much quieter
            until the next return step or tap. After a down step (step_down), the gain makes up the move, at most
            what was asked plus one rounding allowance and never above what was heard before the step; anything
            beyond is not booked as the listener's and only makes the music quieter.
            The exception is a hold step (set_pct): its read-back is the held key's lowering, the listener's own, as
            it is for a hold step that came back 'moved'. It opens or extends the hold's gesture and settles like
            one, and the gain does not make it up, because that would undo the listener's lowering.
            The accepted cost, for a step's or a tap's read-back: a change the listener makes between the set and
            that reading is not seen as theirs. It can only make the music quieter than planned, never louder, and
            it never sinks a level or makes a false like. Step 2 comes at once to keep that window short.

        After ('changed', db, pct, muted) the owner calls flow.set_result(action, 'changed', db, pct, now,
        muted=muted). The flow then judges whether the music was heard at that change by the result's muted, not by
        the muted it had before.
        """
        self._check_thread()
        now, early = self._begin(basis_db, target_db)
        if early is not None:
            return early
        target = self._snap(basis_db, target_db)
        if target is None:
            return ("moved",) + now
        return self._write("SetMasterVolumeLevel", float(target))

    def set_pct(self, basis_db, target_pct):
        """Like compare_and_set, with the target as Windows' percent (clamped to 0..100), for the hold of the
        volume key, which lowers Windows in points of this scale. It only lowers: a target above the current
        reading sets nothing and returns ('failed', text), so a slip in the caller can never make an automatic
        raise.

        The results, the steps after 'unknown' and the way muted reaches the flow are those of compare_and_set; its
        read-back after 'unknown' is the held key's lowering (see there). The target is not snapped to the device's
        dB steps: Windows gives no percent-to-dB mapping before a set. On a device with hardware volume steps the
        level heard can then sit up to half a step from the one read back (Microsoft, GetVolumeRange)."""
        self._check_thread()
        now, early = self._begin(basis_db, target_pct)
        if early is not None:
            return early
        if target_pct > now[1]:
            return "failed", f"set_pct only lowers: {target_pct:g}% is above Windows' {now[1]:g}%"
        return self._write("SetMasterVolumeLevelScalar", max(0.0, min(100.0, float(target_pct))) / 100.0)

    # ---- where the page's audio goes ----

    def browser_session_active(self):
        """True when a browser process (BROWSER_PROCESSES) has an Active audio session on this device, False when
        none has, None without a device or when the sessions could not be read. A listener can route the browser
        to another output in Windows' volume mixer; then moving this device's volume does not change the music."""
        self._check_thread()
        if self._device is None:
            return None
        try:
            if self._sessions is None:
                self._sessions = self._device.Activate(self._IAudioSessionManager2._iid_, self._comtypes.CLSCTX_ALL,
                                                       None).QueryInterface(self._IAudioSessionManager2)
            listing = self._sessions.GetSessionEnumerator()
            count = listing.GetCount()
        except Exception as error:
            self._fail("listing audio sessions", error)
            return None
        for index in range(count):
            try:
                control = listing.GetSession(index)
                if not control:
                    continue
                control = control.QueryInterface(self._IAudioSessionControl2)
                if control.GetState() != SESSION_ACTIVE:
                    continue
                pid = control.GetProcessId()
            except Exception:
                continue        # a session that ended while being read
            if pid and _process_name(pid) in BROWSER_PROCESSES:     # pid 0 is the system sounds session
                return True
        return False
