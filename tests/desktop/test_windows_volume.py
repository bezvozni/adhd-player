"""desktop/windows/volume.py initializes COM in every thread that reads or sets the volume."""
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


if __name__ == "__main__":
    unittest.main()
