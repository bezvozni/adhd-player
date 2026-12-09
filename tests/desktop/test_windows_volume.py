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


if __name__ == "__main__":
    unittest.main()
