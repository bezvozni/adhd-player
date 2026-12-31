"""desktop/windows/volume.py: the old functions initialize COM in every thread that reads or sets the volume, and the
Endpoint (#284) reads Windows as one moment, sets by compare-and-set, tells its own changes from others' and follows
the default device. Windows, comtypes, pycaw and psutil are fakes here; tests/exe/test_volume_live.py checks the same
code against Windows."""
import ctypes
import importlib.abc
import importlib.util
import queue
import sys
import threading
import types
import unittest
from unittest.mock import MagicMock, patch

from desktop.windows import volume


class WindowsVolumeTests(unittest.TestCase):
    def test_each_thread_initializes_com_once_before_reading(self):
        calls = []
        comtypes = types.SimpleNamespace(CoInitialize=lambda: calls.append(threading.get_ident()))
        endpoint = MagicMock()
        endpoint.GetMasterVolumeLevelScalar.return_value = .42
        utilities = MagicMock()
        utilities.GetSpeakers.return_value.EndpointVolume = endpoint
        pycaw = types.SimpleNamespace(pycaw=types.SimpleNamespace(AudioUtilities=utilities))
        with patch.dict(sys.modules, {"comtypes": comtypes, "pycaw": pycaw, "pycaw.pycaw": pycaw.pycaw}):
            results = []
            def read():
                results.append(volume.system_volume())
                results.append(volume.system_volume())
            for _ in range(2):
                t = threading.Thread(target=read)
                t.start()
                t.join()
        self.assertEqual(results, [42, 42, 42, 42])
        self.assertEqual(len(calls), 2)          # once per thread

    def test_decibels_are_kept_inside_the_device_range(self):
        endpoint = MagicMock()
        endpoint.GetVolumeRange.return_value = (-65.25, 0.0, 0.03125)
        endpoint.GetMasterVolumeLevel.return_value = -12.5
        with patch.object(volume, "_volume_interface", return_value=endpoint):
            self.assertEqual(volume.system_volume_db(), -12.5)
            volume.set_system_volume_db(5)
            volume.set_system_volume_db(-90)
        self.assertEqual([c.args[0] for c in endpoint.SetMasterVolumeLevel.call_args_list], [0.0, -65.25])

    def test_the_change_watch_registers_when_com_is_already_set_up_another_way(self):
        """comtypes sets up COM as a single-threaded apartment in the thread that imports it first; asking for
        multithreaded there raises. The watch registers anyway and a change wakes the wait (#130)."""
        def refuse(mode):
            raise OSError(-2147417850, "Cannot change thread mode after it is set.")
        comtypes = types.SimpleNamespace(CoInitialize=lambda: None, CoInitializeEx=refuse, COINIT_MULTITHREADED=0)
        endpoint = MagicMock()
        utilities = MagicMock()
        utilities.GetSpeakers.return_value.EndpointVolume = endpoint
        callbacks = types.SimpleNamespace(AudioEndpointVolumeCallback=type("AudioEndpointVolumeCallback", (), {}))
        pycaw = types.SimpleNamespace(pycaw=types.SimpleNamespace(AudioUtilities=utilities), callbacks=callbacks)
        modules = {"comtypes": comtypes, "pycaw": pycaw, "pycaw.pycaw": pycaw.pycaw, "pycaw.callbacks": callbacks}
        with patch.dict(sys.modules, modules), patch.dict(volume._watch, {"started": False, "callback": None}):
            volume.wait_volume_event(0.01)
            for _ in range(200):
                if volume._watch["callback"] is not None:
                    break
                threading.Event().wait(0.01)
            self.assertIsNotNone(volume._watch["callback"], "the watch did not register")
            endpoint.RegisterControlChangeNotify.assert_called_once_with(volume._watch["callback"])
            woke = []
            waiter = threading.Thread(target=lambda: (volume.wait_volume_event(5), woke.append(True)))
            waiter.start()
            threading.Event().wait(0.1)
            volume._watch["callback"].on_notify(0.5, 0, None, 2, [0.5, 0.5])
            waiter.join(2)
            self.assertEqual(woke, [True], "a change did not wake the wait")

    def test_a_thread_already_in_the_multithreaded_apartment_still_reads_the_volume(self):
        """An Endpoint's owner thread joins the multithreaded apartment (#284). The old functions' CoInitialize
        then raises RPC_E_CHANGED_MODE there, which means COM is ready, not that the volume is unknown."""
        calls = []

        def refuse():
            calls.append(threading.get_ident())
            raise OSError(-2147417850, "Cannot change thread mode after it is set.")
        endpoint = MagicMock()
        endpoint.GetMasterVolumeLevelScalar.return_value = .37
        utilities = MagicMock()
        utilities.GetSpeakers.return_value.EndpointVolume = endpoint
        pycaw = types.SimpleNamespace(pycaw=types.SimpleNamespace(AudioUtilities=utilities))
        comtypes = types.SimpleNamespace(CoInitialize=refuse)
        with patch.dict(sys.modules, {"comtypes": comtypes, "pycaw": pycaw, "pycaw.pycaw": pycaw.pycaw}):
            results = []
            thread = threading.Thread(target=lambda: results.extend([volume.system_volume(), volume.system_volume()]))
            thread.start()
            thread.join()
        self.assertEqual(results, [37, 37])
        self.assertEqual(len(calls), 1)


# ---- the Endpoint (#284), on fake comtypes, pycaw and psutil ----------------------------------------------------

E_INVALIDARG, E_NOTFOUND, DEVICE_INVALIDATED, E_FAIL = 0x80070057, 0x80070490, 0x88890004, 0x80004005


class GUID(ctypes.Structure):
    """comtypes.GUID's layout: the Endpoint builds its event ids from 16 raw bytes and reads them back."""
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8)]


class COMError(Exception):
    """_ctypes.COMError: (hresult, text, details), with the hresult signed as Windows gives it."""

    def __init__(self, code, text):
        signed = code - (1 << 32) if code & 0x80000000 else code
        super().__init__(signed, text, None)
        self.hresult, self.text = signed, text


class FakeCom:
    """A fake COM object. Every call is written to windows.calls, so a test sees any COM work a callback does."""

    def __init__(self, windows):
        self.windows = windows

    def note(self, method, *args):
        self.windows.calls.append((type(self).__name__, method, args))


class FakeVolume(FakeCom):
    """IAudioEndpointVolume of one device. As Microsoft documents it, a dB level outside GetVolumeRange is refused
    with E_INVALIDARG, and GetMasterVolumeLevel returns the level that was asked even where a hardware device went to
    its nearest step. The percent scale is linear here; Windows' own is a taper.

    after_set(volume) runs right after a set that went through (another writer, or a device that lands elsewhere);
    after_get(volume, method) runs right after a getter has taken its value, so a change it makes lands between two
    calls of one reading; failing_reads is how many of the next GetMasterVolumeLevel calls fail."""

    def __init__(self, windows, db=-20.0, low=-65.25, high=0.0, inc=0.75, hardware=0):
        super().__init__(windows)
        self.db, self.low, self.high, self.inc, self.hardware = db, low, high, inc, hardware
        self.muted, self.refuse, self.broken, self.on_unregister = False, None, None, None
        self.after_set, self.after_get, self.failing_reads = None, None, 0
        self.sets, self.callbacks = [], []

    def _alive(self):
        if self.broken:
            raise COMError(self.broken, "The audio endpoint device has been unplugged.")

    def GetVolumeRange(self):
        self.note("GetVolumeRange")
        self._alive()
        return self.low, self.high, self.inc

    def QueryHardwareSupport(self):
        self.note("QueryHardwareSupport")
        return self.hardware

    def _got(self, method, value):
        if self.after_get:
            self.after_get(self, method)
        return value

    def GetMasterVolumeLevel(self):
        self.note("GetMasterVolumeLevel")
        self._alive()
        if self.failing_reads:
            self.failing_reads -= 1
            raise COMError(E_FAIL, "Unspecified error")
        return self._got("GetMasterVolumeLevel", self.db)

    def GetMasterVolumeLevelScalar(self):
        self.note("GetMasterVolumeLevelScalar")
        self._alive()
        return self._got("GetMasterVolumeLevelScalar", (self.db - self.low) / (self.high - self.low))

    def GetMute(self):
        self.note("GetMute")
        self._alive()
        return self._got("GetMute", int(self.muted))

    def _set(self, method, value, guid, inside):
        self.note(method, value)
        self._alive()
        if self.refuse:
            raise COMError(self.refuse, "The parameter is incorrect.")
        if not inside:
            raise COMError(E_INVALIDARG, "The parameter is incorrect.")
        self.sets.append((method, value, bytes(guid) if guid is not None else None))

    def SetMasterVolumeLevel(self, db, guid):
        self._set("SetMasterVolumeLevel", db, guid, self.low <= db <= self.high)
        self.db = db
        if self.after_set:
            self.after_set(self)

    def SetMasterVolumeLevelScalar(self, scalar, guid):
        self._set("SetMasterVolumeLevelScalar", scalar, guid, 0.0 <= scalar <= 1.0)
        self.db = self.low + scalar * (self.high - self.low)
        if self.after_set:
            self.after_set(self)

    def RegisterControlChangeNotify(self, callback):
        self.note("RegisterControlChangeNotify")
        self.callbacks.append(callback)

    def UnregisterControlChangeNotify(self, callback):
        self.note("UnregisterControlChangeNotify")
        if self.on_unregister:
            self.on_unregister(callback)
        self.callbacks.remove(callback)


class FakeSession(FakeCom):
    """IAudioSessionControl and IAudioSessionControl2 of one audio session."""

    def __init__(self, windows, pid, state):
        super().__init__(windows)
        self.pid, self.state = pid, state

    def __bool__(self):
        return True

    def QueryInterface(self, interface):
        self.note("QueryInterface", interface._iid_)
        return self

    def GetState(self):
        self.note("GetState")
        return self.state

    def GetProcessId(self):
        self.note("GetProcessId")
        return self.pid


class FakeSessions(FakeCom):
    """IAudioSessionManager2 and the IAudioSessionEnumerator it gives."""

    def __init__(self, windows, sessions):
        super().__init__(windows)
        self.sessions, self.broken = sessions, None

    def GetSessionEnumerator(self):
        self.note("GetSessionEnumerator")
        if self.broken:
            raise COMError(self.broken, "The audio endpoint device has been unplugged.")
        return self

    def GetCount(self):
        self.note("GetCount")
        return len(self.sessions)

    def GetSession(self, index):
        self.note("GetSession", index)
        return self.sessions[index]


class FakeDevice(FakeCom):
    """IMMDevice: its id, and Activate(iid).QueryInterface(interface) for the volume or the session manager."""

    def __init__(self, windows, device_id, volume, sessions):
        super().__init__(windows)
        self.device_id, self.volume, self.sessions = device_id, volume, sessions

    def GetId(self):
        self.note("GetId")
        return self.device_id

    def Activate(self, iid, context, parameters):
        self.note("Activate", iid)
        target = self.volume if iid == "IAudioEndpointVolume" else self.sessions
        device = self

        class Activated:
            def QueryInterface(self, interface):
                device.note("QueryInterface", interface._iid_)
                return target
        return Activated()


class FakeEnumerator(FakeCom):
    """IMMDeviceEnumerator: the default output device and the registration for device changes."""

    def GetDefaultAudioEndpoint(self, flow, role):
        self.note("GetDefaultAudioEndpoint", flow, role)
        if (flow, role) != (0, 1):
            raise AssertionError(f"the Endpoint asked for flow {flow}, role {role}, not eRender/eMultimedia")
        if self.windows.default is None:
            raise COMError(E_NOTFOUND, "Element not found.")
        return self.windows.devices[self.windows.default]

    def RegisterEndpointNotificationCallback(self, client):
        self.note("RegisterEndpointNotificationCallback")
        self.windows.clients.append(client)

    def UnregisterEndpointNotificationCallback(self, client):
        self.note("UnregisterEndpointNotificationCallback")
        self.windows.clients.remove(client)


class FakeVolumeCallbackBase:
    """pycaw.callbacks.AudioEndpointVolumeCallback: Windows' OnNotify calls on_notify(volume, mute, event_context,
    channels, channel_volumes), with event_context pointing into the notification structure."""


class FakeClientBase:
    """pycaw.callbacks.MMNotificationClient: OnDefaultDeviceChanged names the flow and role and calls the hook."""
    Roles = ["eConsole", "eMultimedia", "eCommunications", "ERole_enum_count"]
    DataFlow = ["eRender", "eCapture", "eAll", "EDataFlow_enum_count"]

    def OnDefaultDeviceChanged(self, flow_id, role_id, device_id):
        self.on_default_device_changed(self.DataFlow[flow_id], flow_id, self.Roles[role_id], role_id, device_id)

    def on_default_device_changed(self, flow, flow_id, role, role_id, device_id):
        pass


class FakeWindows:
    """The output devices, the registered device clients, COM initialisation and the processes behind sessions."""

    def __init__(self):
        self.calls, self.devices, self.default, self.clients, self.enumerators = [], {}, None, [], []
        self.coinit, self.uninit, self.coinit_error, self.names = [], 0, None, {}

    def add(self, device_id, sessions=(), **volume_settings):
        device = FakeDevice(self, device_id, FakeVolume(self, **volume_settings),
                            FakeSessions(self, [FakeSession(self, pid, state) for pid, state in sessions]))
        self.devices[device_id] = device
        if self.default is None:
            self.default = device_id
        return device

    def modules(self):
        windows = self

        def co_initialize_ex(flags):
            windows.coinit.append((flags, threading.get_ident()))
            if windows.coinit_error:
                raise OSError(windows.coinit_error - (1 << 32), "Cannot change thread mode after it is set.")

        def co_uninitialize():
            windows.uninit += 1

        class AudioUtilities:
            @staticmethod
            def GetDeviceEnumerator():
                enumerator = FakeEnumerator(windows)
                windows.enumerators.append(enumerator)
                return enumerator

        class NoSuchProcess(Exception):
            pass

        class Process:
            def __init__(self, pid):
                if pid not in windows.names:
                    raise NoSuchProcess(pid)
                self.pid = pid

            def name(self):
                return windows.names[self.pid]

        comtypes = types.SimpleNamespace(CoInitializeEx=co_initialize_ex, CoUninitialize=co_uninitialize,
                                         COINIT_MULTITHREADED=0, CLSCTX_ALL=23, GUID=GUID, COMError=COMError)
        interfaces = {name: type(name, (), {"_iid_": name}) for name in
                      ("IAudioEndpointVolume", "IAudioSessionManager2", "IAudioSessionControl2")}
        pycaw_pycaw = types.SimpleNamespace(AudioUtilities=AudioUtilities, **interfaces)
        callbacks = types.SimpleNamespace(AudioEndpointVolumeCallback=FakeVolumeCallbackBase,
                                          MMNotificationClient=FakeClientBase)
        pycaw = types.SimpleNamespace(pycaw=pycaw_pycaw, callbacks=callbacks)
        psutil = types.SimpleNamespace(Process=Process, NoSuchProcess=NoSuchProcess)
        return {"comtypes": comtypes, "pycaw": pycaw, "pycaw.pycaw": pycaw_pycaw, "pycaw.callbacks": callbacks,
                "psutil": psutil}


def notify(callback, scalar, muted, event_id):
    """Windows calling OnNotify. The event id lives in a structure that is gone after the call; None is a NULL
    pointer, bytes(16) the GUID_NULL that a set without an id produces."""
    if event_id is None:
        callback.on_notify(scalar, int(muted), ctypes.POINTER(GUID)(), 2, [scalar, scalar])
        return
    data = GUID.from_buffer_copy(event_id)
    callback.on_notify(scalar, int(muted), ctypes.pointer(data), 2, [scalar, scalar])
    ctypes.memset(ctypes.addressof(data), 0xAB, ctypes.sizeof(data))


def pct(db, low=-65.25, high=0.0):
    """The fake's percent for a dB level, as Endpoint.read() rounds it."""
    return round((db - low) / (high - low) * 100, 3)


def pct_db(percent, low=-65.25, high=0.0):
    """The fake's dB level for a percent, as Endpoint.read() rounds it."""
    return round(low + percent / 100 * (high - low), 3)


def lands_after(method, db, muted=False, nth=1):
    """An after_get hook: Windows goes to (db, muted) right after the nth next call of `method`."""
    seen = []

    def hook(volume_, called):
        if called == method:
            seen.append(called)
            if len(seen) == nth:
                volume_.db, volume_.muted = db, muted
    return hook


class Drift:
    """An after_get hook: Windows moves by `step` dB right after each of the next `left` GetMasterVolumeLevel calls,
    as under a listener's hand that keeps dragging the slider."""

    def __init__(self, left=0, step=-0.75):
        self.left, self.step = left, step

    def __call__(self, volume_, called):
        if called == "GetMasterVolumeLevel" and self.left > 0:
            self.left -= 1
            volume_.db += self.step


class EndpointCase(unittest.TestCase):
    def setUp(self):
        self.windows = FakeWindows()
        modules = patch.dict(sys.modules, self.windows.modules())
        modules.start()
        self.addCleanup(modules.stop)
        self.events = queue.SimpleQueue()

    def drain(self):
        items = []
        while True:
            try:
                items.append(self.events.get_nowait())
            except queue.Empty:
                return items


class EndpointSetTests(EndpointCase):
    def test_a_set_never_overwrites_a_change_made_after_its_basis(self):
        speakers = self.windows.add("speakers", db=-20.0)
        endpoint = volume.Endpoint(self.events)
        self.assertEqual(endpoint.read(), (-20.0, pct(-20.0), False))
        # The step was computed from -26 dB; the listener has moved Windows to -20 dB since.
        self.assertEqual(endpoint.compare_and_set(-26.0, -25.25), ("changed", -20.0, pct(-20.0), False))
        self.assertEqual(endpoint.set_pct(-26.0, 10), ("changed", -20.0, pct(-20.0), False))
        self.assertEqual(speakers.volume.sets, [])
        # CHANGED_DB is 0.01 dB: a basis 0.02 dB off, on either side, is already somebody else's change.
        for basis in (-20.02, -19.98):
            with self.subTest(basis=basis):
                self.assertEqual(endpoint.compare_and_set(basis, basis + 0.75), ("changed", -20.0, pct(-20.0), False))
                self.assertEqual(endpoint.set_pct(basis, 50), ("changed", -20.0, pct(-20.0), False))
        self.assertEqual(speakers.volume.sets, [])
        # A change the listener makes with a mute comes back with the mute, and so does a set while muted.
        speakers.volume.db, speakers.volume.muted = -24.0, True
        self.assertEqual(endpoint.compare_and_set(-20.0, -19.25), ("changed", -24.0, pct(-24.0), True))
        self.assertEqual(speakers.volume.sets, [])
        self.assertEqual(endpoint.compare_and_set(-24.0, -23.25), ("moved", -23.25, pct(-23.25), True))
        speakers.volume.db, speakers.volume.muted, speakers.volume.sets = -20.0, False, []
        # Within 0.01 dB of the basis it is the same reading, and the set goes ahead.
        self.assertEqual(endpoint.compare_and_set(-20.005, -19.5), ("moved", -19.5, pct(-19.5), False))
        self.assertEqual(endpoint.set_pct(-19.495, 50), ("moved", -32.625, 50.0, False))
        self.assertEqual([s[1] for s in speakers.volume.sets], [-19.5, 0.5])

    def test_targets_snap_to_the_device_grid_toward_the_basis(self):
        """An up target rounds down and a down target rounds up, so neither ends beyond what was asked; with no
        grid point between the basis and the target nothing is set."""
        cases = {
            (-65.25, 0.75): [(-19.9, -20.25), (-22.1, -21.75), (-20.5, None)],
            (-66.0, 1.5): [(-19.0, -19.5), (-23.2, -22.5), (-20.0, None), (-21.9, None)],
        }
        for (low, inc), targets in cases.items():
            device = self.windows.add(f"grid {inc}", db=-21.0, low=low, inc=inc)
            self.windows.default = device.device_id
            endpoint = volume.Endpoint(self.events)
            for target, expected in targets:
                with self.subTest(increment=inc, target=target):
                    device.volume.db, device.volume.sets = -21.0, []
                    result = endpoint.compare_and_set(-21.0, target)
                    if expected is None:
                        self.assertEqual(result, ("moved", -21.0, pct(-21.0, low), False))
                        self.assertEqual(device.volume.sets, [])
                    else:
                        self.assertEqual(result, ("moved", expected, pct(expected, low), False))
                        self.assertEqual([s[1] for s in device.volume.sets], [expected])

    def test_targets_are_kept_inside_the_device_range(self):
        speakers = self.windows.add("speakers", db=-1.5)
        endpoint = volume.Endpoint(self.events)
        self.assertEqual(endpoint.compare_and_set(-1.5, 4.0), ("moved", 0.0, 100.0, False))
        speakers.volume.db = -60.0
        self.assertEqual(endpoint.compare_and_set(-60.0, -90.0), ("moved", -65.25, 0.0, False))
        speakers.volume.db, speakers.volume.sets = 0.0, []
        self.assertEqual(endpoint.compare_and_set(0.0, 3.0), ("moved", 0.0, 100.0, False))     # already at the top
        self.assertEqual(speakers.volume.sets, [])
        speakers.volume.muted = True        # a set with nothing to do still tells the mute
        self.assertEqual(endpoint.compare_and_set(0.0, 3.0), ("moved", 0.0, 100.0, True))
        self.assertEqual(speakers.volume.sets, [])
        speakers.volume.muted = False
        self.assertEqual(endpoint.set_pct(0.0, -5), ("moved", -65.25, 0.0, False))
        self.assertEqual([s[1] for s in speakers.volume.sets], [0.0])
        # A device that gives no increment has no grid, and the range still holds.
        gridless = self.windows.add("gridless", db=-1.5, inc=0.0)
        self.windows.default = "gridless"
        endpoint.reacquire()
        self.assertEqual(endpoint.inc_db, 0.0)
        self.assertEqual(endpoint.compare_and_set(-1.5, 4.0), ("moved", 0.0, 100.0, False))
        self.assertEqual(endpoint.compare_and_set(0.0, -70.0), ("moved", -65.25, 0.0, False))
        self.assertEqual(endpoint.compare_and_set(-65.25, -65.0), ("moved", -65.0, pct(-65.0), False))
        self.assertEqual([s[1] for s in gridless.volume.sets], [0.0, -65.25, -65.0])

    def test_each_set_carries_a_new_event_id_with_this_endpoints_prefix(self):
        speakers = self.windows.add("speakers", db=-20.0)
        endpoint = volume.Endpoint(self.events)
        endpoint.compare_and_set(-20.0, -19.5)
        endpoint.set_pct(-19.5, 40)
        first, second = (s[2] for s in speakers.volume.sets)
        self.assertEqual(len(first), 16)
        self.assertNotEqual(first, second)
        self.assertTrue(first.startswith(endpoint.guid_prefix) and second.startswith(endpoint.guid_prefix))
        self.assertNotEqual(volume.Endpoint(queue.SimpleQueue()).guid_prefix, endpoint.guid_prefix)

    def test_a_refused_set_fails_and_the_reading_stays_honest(self):
        speakers = self.windows.add("speakers", db=-20.0)
        endpoint = volume.Endpoint(self.events)
        speakers.volume.refuse = E_INVALIDARG
        result = endpoint.compare_and_set(-20.0, -19.5)
        self.assertEqual(result[0], "failed")
        self.assertIn("0x80070057", result[1])
        self.assertEqual(endpoint.read(), (-20.0, pct(-20.0), False))
        self.assertTrue(endpoint.needs_reacquire)
        self.assertEqual(endpoint.set_pct(-20.0, 40)[0], "failed")
        self.assertEqual(endpoint.read(), (-20.0, pct(-20.0), False))

    def test_the_result_is_what_windows_has_after_the_set_not_what_was_asked(self):
        """The flow credits a step with what Windows did and counts the rest as the listener's change, so the result
        is the read-back, even when another writer moved Windows right after the set or the device landed
        elsewhere."""
        speakers = self.windows.add("speakers", db=-20.0)
        endpoint = volume.Endpoint(self.events)

        def another_writer(v):
            v.db = -12.0

        def lands_lower(v):
            v.db -= 0.25
        cases = [(another_writer, lambda: endpoint.compare_and_set(-20.0, -19.5), -12.0),
                 (another_writer, lambda: endpoint.set_pct(-20.0, 40.0), -12.0),
                 (lands_lower, lambda: endpoint.compare_and_set(-20.0, -19.5), -19.75),
                 (lands_lower, lambda: endpoint.set_pct(-20.0, 40.0), round(pct_db(40.0) - 0.25, 3))]
        for index, (hook, set_one, landed) in enumerate(cases):
            with self.subTest(case=index, hook=hook.__name__):
                speakers.volume.db, speakers.volume.after_set = -20.0, hook
                self.assertEqual(set_one(), ("moved", landed, pct(landed), False))

    def test_a_set_whose_read_back_fails_is_unknown_not_failed(self):
        """Windows moved, so 'failed' (nothing moved) would be a lie. A read-back that fails once is tried again;
        one that keeps failing gives 'unknown', and the owner's next reading is the step's read-back."""
        speakers = self.windows.add("speakers", db=-20.0)
        endpoint = volume.Endpoint(self.events)
        speakers.volume.after_set = lambda v: setattr(v, "failing_reads", 1)
        self.assertEqual(endpoint.compare_and_set(-20.0, -19.5), ("moved", -19.5, pct(-19.5), False))
        self.assertFalse(endpoint.needs_reacquire)
        for set_one in (lambda: endpoint.compare_and_set(-19.5, -18.75), lambda: endpoint.set_pct(-18.75, 40.0)):
            speakers.volume.after_set = lambda v: setattr(v, "failing_reads", 2)
            result = set_one()
            self.assertEqual(result[0], "unknown")
            self.assertIn("0x80004005", result[1])
            self.assertTrue(endpoint.needs_reacquire)
            # What the owner does next: reacquire, which reads Windows again; the set had gone through.
            self.assertEqual(endpoint.reacquire(), (speakers.volume.db, pct(speakers.volume.db), False))
            self.assertEqual(endpoint.device_id(), "speakers")      # the same device: a flow.reading read-back
        self.assertEqual([s[1] for s in speakers.volume.sets], [-19.5, -18.75, 0.4])
        # The device went away right after the set. reacquire() opens the new default, and device_id() differs
        # from the one before the set, so the owner sends flow.device and no read-back of the old device's move.
        self.windows.add("headphones", db=-26.0)

        def unplugged(v):
            v.broken = DEVICE_INVALIDATED
            self.windows.default = "headphones"
        speakers.volume.db, speakers.volume.after_set = -20.0, unplugged
        before = endpoint.device_id()
        result = endpoint.compare_and_set(-20.0, -21.0)
        self.assertEqual(result[0], "unknown")
        self.assertIn("0x88890004", result[1])
        self.assertTrue(endpoint.needs_reacquire)
        self.assertEqual(speakers.volume.sets[-1][1], -21.0)
        self.assertEqual(endpoint.device_id(), before, "a failure changed device_id() before reacquire()")
        self.assertEqual(endpoint.reacquire(), (-26.0, pct(-26.0), False))
        self.assertEqual((before, endpoint.device_id()), ("speakers", "headphones"))
        # The last device was unplugged right after the set, and Windows has none left. reacquire() finds nothing,
        # and device_id() is None, which differs from the one before the set: the owner sends flow.device(None,
        # None, None, False, 0.0, now).
        headphones = self.windows.devices["headphones"]

        def last_one_unplugged(v):
            v.broken = DEVICE_INVALIDATED
            self.windows.default = None
        headphones.volume.after_set = last_one_unplugged
        result = endpoint.compare_and_set(-26.0, -27.0)
        self.assertEqual(result[0], "unknown")
        self.assertIn("0x88890004", result[1])
        self.assertEqual(headphones.volume.sets[-1][1], -27.0)
        self.assertEqual(endpoint.device_id(), "headphones")
        self.assertIsNone(endpoint.reacquire())
        self.assertIsNone(endpoint.device_id())
        self.assertEqual((endpoint.inc_db, endpoint.needs_reacquire, endpoint.last_error),
                         (0.0, False, "no output device"))

    def test_set_pct_only_lowers(self):
        """The hold lowers Windows. A target above the current reading is a slip of the caller: nothing is set."""
        speakers = self.windows.add("speakers", db=pct_db(40.0))
        endpoint = volume.Endpoint(self.events)
        for target in (40.5, 60, 150):
            with self.subTest(target=target):
                result = endpoint.set_pct(pct_db(40.0), target)
                self.assertEqual(result[0], "failed")
                self.assertIn("only lowers", result[1])
        self.assertEqual(speakers.volume.sets, [])
        self.assertFalse(endpoint.needs_reacquire)
        self.assertEqual(endpoint.set_pct(pct_db(40.0), 40.0)[0], "moved")      # the same level is no raise
        self.assertEqual(endpoint.set_pct(pct_db(40.0), 38.0), ("moved", pct_db(38.0), 38.0, False))

    def test_a_basis_or_target_that_is_not_a_number_sets_nothing(self):
        speakers = self.windows.add("speakers", db=-20.0)
        endpoint = volume.Endpoint(self.events)
        for basis, target in ((-20.0, float("nan")), (float("inf"), -19.5), (-20.0, None), (True, -19.5)):
            with self.subTest(basis=basis, target=target):
                self.assertEqual(endpoint.compare_and_set(basis, target)[0], "failed")
        self.assertEqual(endpoint.set_pct(-20.0, float("nan"))[0], "failed")
        self.assertEqual(speakers.volume.sets, [])


class EndpointReadTests(EndpointCase):
    """Windows gives the dB, the percent and the mute in three calls, and a change can land between two of them.
    Every reading, the basis check of a set and its read-back included, is one moment of Windows all the same."""

    def test_a_change_between_the_calls_of_a_reading_never_pairs_the_old_db_with_the_new_percent(self):
        speakers = self.windows.add("speakers", db=-20.0)
        endpoint = volume.Endpoint(self.events)
        # The listener moves Windows to -12 dB and mutes it, right after one call of the first or the second pass.
        # A single pass gave (-20.0, the percent of -12.0, True), or (-20.0, the percent of -20.0, True) after the
        # percent call; a second pass compared by its dB alone kept such a pass when it was the second one.
        for method in ("GetMasterVolumeLevel", "GetMasterVolumeLevelScalar"):
            for nth in (1, 2):
                with self.subTest(after=method, nth=nth):
                    speakers.volume.db, speakers.volume.muted = -20.0, False
                    speakers.volume.after_get = lands_after(method, -12.0, True, nth)
                    self.assertEqual(endpoint.read(), (-12.0, pct(-12.0), True))
                    self.assertFalse(endpoint.needs_reacquire)

    def test_a_set_never_overwrites_a_change_that_lands_inside_its_basis_reading(self):
        """The set reads Windows to compare with its basis. A change landing right after a dB call of that reading
        left the old dB in a single pass, the basis matched, and the set overwrote the listener's change."""
        speakers = self.windows.add("speakers", db=-20.0)
        endpoint = volume.Endpoint(self.events)
        cases = [lambda: endpoint.compare_and_set(-20.0, -19.5), lambda: endpoint.set_pct(-20.0, 40.0)]
        for index, set_one in enumerate(cases):
            for nth in (1, 2):
                with self.subTest(case=index, nth=nth):
                    speakers.volume.db = -20.0
                    speakers.volume.after_get = lands_after("GetMasterVolumeLevel", -12.0, nth=nth)
                    self.assertEqual(set_one(), ("changed", -12.0, pct(-12.0), False))
                    self.assertEqual((speakers.volume.sets, speakers.volume.db), ([], -12.0))

    def test_a_read_back_is_one_moment_too(self):
        """Another writer moves Windows between the calls of a set's read-back: the result is where Windows went,
        never the set's own dB with the other writer's percent."""
        speakers = self.windows.add("speakers", db=-20.0)
        endpoint = volume.Endpoint(self.events)

        def another_writer_soon(v):
            v.after_get = lands_after("GetMasterVolumeLevel", -12.0)
        cases = [lambda: endpoint.compare_and_set(-20.0, -19.5), lambda: endpoint.set_pct(-20.0, 40.0)]
        for index, set_one in enumerate(cases):
            with self.subTest(case=index):
                speakers.volume.db, speakers.volume.after_get = -20.0, None
                speakers.volume.after_set = another_writer_soon
                self.assertEqual(set_one(), ("moved", -12.0, pct(-12.0), False))
                self.assertFalse(endpoint.needs_reacquire)
        self.assertEqual([s[1] for s in speakers.volume.sets], [-19.5, 0.4])

    def test_windows_that_never_holds_still_is_a_failed_read(self):
        """Readings are bounded. When each differs from the one before, the read fails as a COM failure does, for
        every caller: read() gives None (the owner sends flow.reading(None, None, False) and reacquires), a set's
        basis reading makes it 'failed', and a read-back that fails twice makes the set 'unknown'."""
        speakers = self.windows.add("speakers", db=-20.0)
        endpoint = volume.Endpoint(self.events)
        calls = self.windows.calls

        def passes(since):
            return sum(1 for call in calls[since:] if call[1] == "GetMasterVolumeLevel")
        mark = len(calls)
        self.assertEqual(endpoint.read(), (-20.0, pct(-20.0), False))
        self.assertEqual(passes(mark), 2, "a reading of a Windows that holds still is two passes")
        drift = speakers.volume.after_get = Drift(left=100)
        mark = len(calls)
        self.assertIsNone(endpoint.read())
        self.assertEqual(passes(mark), volume.READ_TRIES + 1)
        self.assertTrue(endpoint.needs_reacquire)
        self.assertIn(f"changed between every two of {volume.READ_TRIES + 1} readings", endpoint.last_error)
        result = endpoint.compare_and_set(speakers.volume.db, speakers.volume.db + 0.75)
        self.assertEqual(result[0], "failed")
        self.assertIn("changed between every two", result[1])
        self.assertEqual(speakers.volume.sets, [])
        # Windows holds still until the set and keeps moving after it.
        drift.left, endpoint.needs_reacquire = 0, False
        speakers.volume.db = -20.0
        speakers.volume.after_set = lambda v: setattr(drift, "left", 100)
        mark = len(calls)
        result = endpoint.compare_and_set(-20.0, -19.5)
        self.assertEqual(result[0], "unknown")
        self.assertIn("reading the volume back after a set failed", result[1])
        self.assertIn("changed between every two", result[1])
        self.assertTrue(endpoint.needs_reacquire)
        self.assertEqual([s[1] for s in speakers.volume.sets], [-19.5])
        self.assertEqual(passes(mark), 2 + 2 * (volume.READ_TRIES + 1))
        # The owner reacquires at once. Still moving: no reading, the same device, so flow.reading(None, None, False).
        self.assertIsNone(endpoint.reacquire())
        self.assertEqual((endpoint.device_id(), endpoint.needs_reacquire), ("speakers", True))
        # Once Windows holds still, the reading is back.
        drift.left = 0
        self.assertEqual(endpoint.reacquire(), (speakers.volume.db, pct(speakers.volume.db), False))
        self.assertFalse(endpoint.needs_reacquire)
        self.assertEqual(endpoint.read(), (speakers.volume.db, pct(speakers.volume.db), False))


class EndpointEventTests(EndpointCase):
    def test_an_own_event_id_is_own_and_a_null_or_foreign_one_is_not(self):
        speakers = self.windows.add("speakers", db=-20.0)
        endpoint = volume.Endpoint(self.events)
        callback = speakers.volume.callbacks[0]
        endpoint.compare_and_set(-20.0, -19.5)
        own = speakers.volume.sets[-1][2]
        foreign_prefix = bytes(b ^ 0xFF for b in endpoint.guid_prefix) + own[8:]   # another Endpoint, same count
        notify(callback, 0.7, False, own)
        notify(callback, 0.5, True, bytes(16))          # GUID_NULL: the old functions, the Windows flyout
        notify(callback, 0.5, False, None)
        notify(callback, 0.4, False, foreign_prefix)
        self.assertEqual(self.drain(), [("volume", True, 0.7, False), ("volume", False, 0.5, True),
                                        ("volume", False, 0.5, False), ("volume", False, 0.4, False)])

    def test_only_the_multimedia_output_device_change_reaches_the_queue(self):
        self.windows.add("speakers")
        volume.Endpoint(self.events)
        client = self.windows.clients[0]
        for role in (0, 1, 2):                          # one change of the default output, once per role
            client.OnDefaultDeviceChanged(0, role, "headphones")
        client.OnDefaultDeviceChanged(1, 1, "microphone")
        client.OnDefaultDeviceChanged(0, 1, None)       # the last output device went away
        self.assertEqual(self.drain(), [("device", "eRender", "eMultimedia", "headphones"),
                                        ("device", "eRender", "eMultimedia", None)])

    def test_callbacks_only_copy_their_data_onto_the_queue(self):
        speakers = self.windows.add("speakers")
        volume.Endpoint(self.events)
        callback, client = speakers.volume.callbacks[0], self.windows.clients[0]
        before = len(self.windows.calls)
        with self.assertNoLogs(level="DEBUG"):
            notify(callback, 0.25, False, bytes(16))
            client.OnDefaultDeviceChanged(0, 1, "headphones")
            client.OnDefaultDeviceChanged(0, 0, "headphones")
            # A broken event context still gives a (foreign) event, and nothing escapes into comtypes, which would
            # log it.
            callback.on_notify(0.3, 0, types.SimpleNamespace(), 2, [0.3, 0.3])
        self.assertEqual(self.windows.calls[before:], [], "a callback called into COM")
        self.assertEqual(self.drain(), [("volume", False, 0.25, False), ("device", "eRender", "eMultimedia",
                                         "headphones"), ("volume", False, 0.3, False)])

        class Refusing:
            def put(self, item):
                raise RuntimeError("full")
        callback.events = client.events = Refusing()
        with self.assertNoLogs(level="DEBUG"):
            notify(callback, 0.25, False, bytes(16))
            client.OnDefaultDeviceChanged(0, 1, "headphones")

    def test_a_callback_runs_while_the_owner_unregisters_it(self):
        """Microsoft: UnregisterControlChangeNotify may wait for a callback that is running. The callbacks take no
        lock the owner holds, so a callback delivered then finishes and the owner goes on."""
        speakers = self.windows.add("speakers")
        endpoint = volume.Endpoint(self.events)
        finished = []

        def wait_for_a_callback(callback):
            thread = threading.Thread(target=lambda: (notify(callback, 0.6, False, bytes(16)), finished.append(1)))
            thread.start()
            thread.join(2)
        speakers.volume.on_unregister = wait_for_a_callback
        endpoint.reacquire()
        self.assertEqual(finished, [1])
        self.assertEqual(self.drain(), [], "an event of the device being left reached the queue")


class EndpointDeviceTests(EndpointCase):
    def test_reacquire_follows_the_new_default_device(self):
        speakers = self.windows.add("speakers", db=-20.0)
        headphones = self.windows.add("headphones", db=-30.0, low=-60.0, inc=1.5, hardware=1)
        endpoint = volume.Endpoint(self.events)
        self.assertEqual((endpoint.device_id(), endpoint.range_db, endpoint.inc_db, endpoint.top_db,
                          endpoint.hardware_volume), ("speakers", (-65.25, 0.0, 0.75), 0.75, 0.0, False))
        old = speakers.volume.callbacks[0]
        self.windows.default = "headphones"
        self.windows.clients[0].OnDefaultDeviceChanged(0, 1, "headphones")
        self.assertEqual(self.drain(), [("device", "eRender", "eMultimedia", "headphones")])
        mark = len(self.windows.calls)
        self.assertEqual(endpoint.reacquire(), (-30.0, 50.0, False))
        self.assertEqual((endpoint.device_id(), endpoint.range_db, endpoint.inc_db, endpoint.hardware_volume),
                         ("headphones", (-60.0, 0.0, 1.5), 1.5, True))
        self.assertEqual((speakers.volume.callbacks, len(headphones.volume.callbacks)), ([], 1))
        order = [call[1] for call in self.windows.calls[mark:]]
        self.assertLess(order.index("UnregisterControlChangeNotify"), order.index("RegisterControlChangeNotify"))
        self.assertLess(order.index("RegisterControlChangeNotify"), order.index("GetMasterVolumeLevel"))
        self.assertEqual(len(self.windows.enumerators), 1, "a plain device change made a new enumerator")
        notify(old, 0.9, False, bytes(16))
        self.assertEqual(self.drain(), [], "an event of the old device reached the queue")
        self.assertEqual(endpoint.compare_and_set(-30.0, -28.0), ("moved", -28.5, pct(-28.5, -60.0), False))

    def test_without_an_output_device_every_answer_says_so(self):
        endpoint = volume.Endpoint(self.events)
        self.assertEqual((endpoint.device_id(), endpoint.read(), endpoint.inc_db, endpoint.top_db),
                         (None, None, 0.0, None))
        self.assertEqual(endpoint.compare_and_set(-20.0, -19.5), ("failed", "no output device"))
        self.assertEqual(endpoint.set_pct(-20.0, 40), ("failed", "no output device"))
        self.assertIsNone(endpoint.browser_session_active())
        self.assertFalse(endpoint.needs_reacquire)
        self.windows.add("speakers", db=-12.0)
        self.assertEqual(endpoint.reacquire(), (-12.0, pct(-12.0), False))
        self.assertEqual(endpoint.device_id(), "speakers")

    def test_a_device_that_went_away_is_opened_again_with_a_new_enumerator(self):
        speakers = self.windows.add("speakers", db=-20.0)
        endpoint = volume.Endpoint(self.events)
        first_client = self.windows.clients[0]
        speakers.volume.broken = DEVICE_INVALIDATED
        self.assertIsNone(endpoint.read())
        self.assertTrue(endpoint.needs_reacquire)
        self.assertIn("0x88890004", endpoint.last_error)
        self.assertEqual(endpoint.compare_and_set(-20.0, -19.5)[0], "failed")
        speakers.volume.broken = None                   # the audio service is back
        self.assertEqual(endpoint.reacquire(), (-20.0, pct(-20.0), False))
        self.assertFalse(endpoint.needs_reacquire)
        self.assertEqual(len(self.windows.enumerators), 2)
        self.assertEqual(len(self.windows.clients), 1)
        self.assertIsNot(self.windows.clients[0], first_client)
        first_client.OnDefaultDeviceChanged(0, 1, "speakers")
        self.assertEqual(self.drain(), [], "the old device client still reports")

    def test_a_switch_during_a_failure_shows_only_in_device_id(self):
        """The device rule (Endpoint): after every reacquire() the owner compares device_id() with the id before it.
        Here the speakers break, Windows makes the headphones the default, and the owner reacquires before Windows
        reports the switch. Windows then reports it to the old device client, which a reacquire after a failure has
        replaced: nothing reaches the queue, and device_id() is the only sign of the new device.

        The rule holds only because the reacquire registers the new device client before it asks for the default: a
        switch before the registration shows in the default it gets, and one after it reaches the new client. The
        other order would lose a switch in between, and the Endpoint would stay on a device that no longer plays."""
        speakers = self.windows.add("speakers", db=-20.0)
        self.windows.add("headphones", db=-26.0)
        endpoint = volume.Endpoint(self.events)
        old_client = self.windows.clients[0]
        speakers.volume.broken = DEVICE_INVALIDATED
        self.assertIsNone(endpoint.read())
        self.assertTrue(endpoint.needs_reacquire)
        self.windows.default = "headphones"
        before = endpoint.device_id()
        mark = len(self.windows.calls)
        self.assertEqual(endpoint.reacquire(), (-26.0, pct(-26.0), False))
        order = [call[1] for call in self.windows.calls[mark:]]
        self.assertLess(order.index("RegisterEndpointNotificationCallback"), order.index("GetDefaultAudioEndpoint"))
        old_client.OnDefaultDeviceChanged(0, 1, "headphones")       # late, to the client the owner has left
        self.assertEqual(self.drain(), [], "the switch reached the queue after all")
        self.assertEqual((len(self.windows.enumerators), len(self.windows.clients)), (2, 1))
        self.assertIsNot(self.windows.clients[0], old_client)
        self.assertEqual((before, endpoint.device_id()), ("speakers", "headphones"))

    def test_the_browser_check_wants_an_active_browser_session_on_this_device(self):
        inactive, active = 0, 1
        self.windows.names = {10: "msedgewebview2.exe", 11: "game.exe", 12: "FireFox.EXE"}
        speakers = self.windows.add("speakers", sessions=[(10, inactive), (11, active), (0, active), (99, active)])
        endpoint = volume.Endpoint(self.events)
        self.assertIs(endpoint.browser_session_active(), False)
        speakers.sessions.sessions[0].state = active
        self.assertIs(endpoint.browser_session_active(), True)
        speakers.sessions.sessions[:] = [FakeSession(self.windows, 12, active)]
        self.assertIs(endpoint.browser_session_active(), True)
        speakers.sessions.broken = DEVICE_INVALIDATED
        self.assertIsNone(endpoint.browser_session_active())
        self.assertTrue(endpoint.needs_reacquire)


class EndpointComTests(EndpointCase):
    def test_com_is_a_multithreaded_apartment_on_the_owner_thread_and_close_ends_it(self):
        speakers = self.windows.add("speakers")
        endpoint = volume.Endpoint(self.events)
        self.assertEqual(self.windows.coinit, [(0, threading.get_ident())])
        endpoint.close()
        self.assertEqual((self.windows.uninit, speakers.volume.callbacks, self.windows.clients), (1, [], []))

    def test_a_thread_already_in_another_apartment_keeps_it(self):
        self.windows.add("speakers", db=-20.0)
        self.windows.coinit_error = volume.RPC_E_CHANGED_MODE
        endpoint = volume.Endpoint(self.events)
        self.assertEqual(endpoint.read(), (-20.0, pct(-20.0), False))
        endpoint.close()
        self.assertEqual(self.windows.uninit, 0)
        self.windows.coinit_error = E_FAIL
        with self.assertRaises(OSError):
            volume.Endpoint(self.events)

    def test_comtypes_imported_first_by_the_owner_makes_its_thread_multithreaded(self):
        """comtypes initializes COM in the thread that imports it first, with sys.coinit_flags (#130). The Endpoint
        sets the flag to COINIT_MULTITHREADED for that import and puts it back after."""
        fake = sys.modules.pop("comtypes")

        class FirstImport(importlib.abc.MetaPathFinder, importlib.abc.Loader):
            flags = []

            def find_spec(self, name, path, target=None):
                return importlib.util.spec_from_loader(name, self) if name == "comtypes" else None

            def create_module(self, spec):
                return None

            def exec_module(self, module):
                self.flags.append(getattr(sys, "coinit_flags", "unset"))
                module.__dict__.update(vars(fake))
        finder = FirstImport()
        sys.meta_path.insert(0, finder)
        self.addCleanup(sys.meta_path.remove, finder)
        had = sys.__dict__.get("coinit_flags", "unset")
        self.addCleanup(lambda: setattr(sys, "coinit_flags", had) if had != "unset"
                        else sys.__dict__.pop("coinit_flags", None))
        sys.__dict__.pop("coinit_flags", None)
        self.windows.add("speakers")
        volume.Endpoint(self.events)
        self.assertEqual((finder.flags, hasattr(sys, "coinit_flags")), ([0], False))
        sys.modules.pop("comtypes")
        sys.coinit_flags = 2                            # somebody's own choice for the process stays
        volume.Endpoint(self.events)
        self.assertEqual((finder.flags, sys.coinit_flags), ([0, 0], 2))

    def test_the_endpoint_is_used_only_on_its_own_thread(self):
        self.windows.add("speakers")
        endpoint = volume.Endpoint(self.events)
        errors = []

        def elsewhere():
            try:
                endpoint.read()
            except RuntimeError as error:
                errors.append(error)
        thread = threading.Thread(target=elsewhere)
        thread.start()
        thread.join()
        self.assertEqual(len(errors), 1)


if __name__ == "__main__":
    unittest.main()
