from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import resource_usage


def process(pid, parent, name, command=()):
    obj = SimpleNamespace(pid=pid, info={"ppid": parent, "name": name, "create_time": 200 + pid}, used=0.)
    facts = dict(obj.info)
    obj.as_dict = lambda attrs: {key: facts[key] for key in attrs}
    obj.cmdline = lambda: list(command)
    obj.oneshot = nullcontext
    obj.cpu_times = lambda: SimpleNamespace(user=obj.used, system=0)
    obj.memory_info = lambda: SimpleNamespace(rss=20 * 1024 ** 2)
    return obj


class ResourceTests(unittest.TestCase):
    def test_other_process_iteration_cannot_replace_sampler_identity(self):
        worker = process(1, 0, 'pythonw.exe')
        decoder = process(2, 1, 'ffmpeg.exe')

        def processes(*args, **kwargs):
            yield worker
            # psutil reuses Process objects; another process_iter(attrs) replaces info.
            worker.info = {'name': 'pythonw.exe'}
            yield decoder
            decoder.info = {'cmdline': ['fixture-ffmpeg']}

        with patch.object(resource_usage.psutil, 'process_iter', side_effect=processes):
            self.assertEqual(resource_usage.Sampler('D:/fixture/adhd-player', 1).sample(10),
                             {'cpu_percent': None, 'cpu_peak': None, 'ram_mib': 40, 'processes': 2})

    def test_only_player_trees_count_and_cpu_is_a_share_of_the_machine(self):
        worker = process(1, 0, "pythonw.exe")
        decoder = process(2, 1, "ffmpeg.exe")
        chrome = process(3, 0, "chrome.exe", ["--user-data-dir=D:/project/music/browser/chrome-player"])
        renderer = process(4, 3, "chrome.exe")
        unrelated = process(5, 0, "chrome.exe", ["--user-data-dir=D:/other"])
        tasks = [worker, decoder, chrome, renderer, unrelated]
        with (patch.object(resource_usage.psutil, 'process_iter', return_value=tasks),
              patch.object(resource_usage.os, 'cpu_count', return_value=4)):
            sampler = resource_usage.Sampler("D:/project/music", 1)
            self.assertEqual(sampler.sample(10), {"cpu_percent": None, "cpu_peak": None, "ram_mib": 80, "processes": 4})
            worker.used = 1
            decoder.used = 1
            unrelated.used = 50
            self.assertEqual(sampler.sample(12), {"cpu_percent": 25, "cpu_peak": 25, "ram_mib": 80, "processes": 4})
            self.assertEqual(sampler.sample(73)["cpu_peak"], 0)

    def test_exe_window_webview2_processes_count_with_their_children(self):
        # ADHDPlayer.exe hosts the window and the YouTube sign-in in WebView2 with profiles in <root>/webview
        # and <root>/webview-signin; WebView2 adds EBWebView, and Windows gives backslashes and any case.
        exe = process(10, 0, "ADHDPlayer.exe")
        worker = process(11, 0, "pythonw.exe")
        window = process(12, 10, "msedgewebview2.exe",
                         ["msedgewebview2.exe", "--embedded-browser-webview=1",
                          "--user-data-dir=D:\\Fixture\\Player\\webview\\EBWebView"])
        renderer = process(13, 12, "msedgewebview2.exe", ["msedgewebview2.exe", "--type=renderer"])
        signin = process(14, 10, "msedgewebview2.exe",
                         ["msedgewebview2.exe", "--user-data-dir=D:\\Fixture\\Player\\webview-signin\\EBWebView"])
        other_app = process(15, 0, "msedgewebview2.exe",
                            ["msedgewebview2.exe", "--user-data-dir=D:/other/EBWebView"])
        near_miss = process(16, 0, "msedgewebview2.exe",
                            ["msedgewebview2.exe", "--user-data-dir=D:/fixture/player/webview-old/EBWebView"])
        tasks = [exe, worker, window, renderer, signin, other_app, near_miss]
        with patch.object(resource_usage.psutil, 'process_iter', return_value=tasks):
            usage = resource_usage.Sampler("D:/fixture/player", 11).sample(10)
        self.assertEqual(usage, {"cpu_percent": None, "cpu_peak": None, "ram_mib": 80, "processes": 4})

    def test_the_exe_that_names_itself_counts_with_its_window_when_the_worker_runs_elsewhere(self):
        # #253: the worker runs from a checkout (--root or ADHD_PLAYER_ROOT), while the exe's WebView2 profiles stay
        # in <exe folder>/player. The exe names its pid and that folder on its /api/accounts poll.
        exe = process(10, 0, "ADHDPlayer.exe")
        worker = process(11, 10, "pythonw.exe")
        window = process(12, 10, "msedgewebview2.exe",
                         ["msedgewebview2.exe", "--user-data-dir=D:\\Apps\\ADHD\\player\\webview\\EBWebView"])
        renderer = process(13, 12, "msedgewebview2.exe", ["msedgewebview2.exe", "--type=renderer"])
        # A WebView2 of the exe folder whose parent is not the exe (a broker, a parent that quit) counts by its profile.
        signin = process(14, 0, "msedgewebview2.exe",
                         ["msedgewebview2.exe", "--user-data-dir=D:/apps/adhd/player/webview-signin/EBWebView"])
        other_app = process(15, 0, "msedgewebview2.exe", ["msedgewebview2.exe", "--user-data-dir=D:/other/EBWebView"])
        tasks = [exe, worker, window, renderer, signin, other_app]
        with (patch.object(resource_usage, "_exe", None),
              patch.object(resource_usage.psutil, "process_iter", return_value=tasks),
              patch.object(resource_usage.psutil, "Process",
                           side_effect=lambda pid: SimpleNamespace(create_time=lambda: 200 + pid))):
            sampler = resource_usage.Sampler("D:/src/adhd-player", 11)
            # An older exe names nothing: only the worker counts, as before.
            self.assertEqual(sampler.sample(10)["processes"], 1)
            resource_usage.exe_reported("10", "D:\\Apps\\ADHD\\player")
            self.assertEqual(sampler.sample(12), {"cpu_percent": 0, "cpu_peak": 0, "ram_mib": 100, "processes": 5})

    def test_an_exe_pid_that_windows_gave_to_another_program_is_not_counted(self):
        exe = process(10, 0, "ADHDPlayer.exe")
        worker = process(11, 0, "pythonw.exe")
        with (patch.object(resource_usage, "_exe", None),
              patch.object(resource_usage.psutil, "process_iter", return_value=[exe, worker]),
              patch.object(resource_usage.psutil, "Process",
                           side_effect=lambda pid: SimpleNamespace(create_time=lambda: 200 + pid))):
            resource_usage.exe_reported("10")
            sampler = resource_usage.Sampler("D:/fixture/player", 11)
            self.assertEqual(sampler.sample(10)["processes"], 2)
            # The exe quit and pid 10 now belongs to a process started later.
            exe.as_dict = lambda attrs: {"name": "notepad.exe", "ppid": 0, "create_time": 999}
            self.assertEqual(sampler.sample(12)["processes"], 1)

    def test_a_bad_or_vanished_exe_pid_is_ignored(self):
        def gone(pid):
            raise resource_usage.psutil.NoSuchProcess(pid)
        with (patch.object(resource_usage, "_exe", None),
              patch.object(resource_usage.psutil, "Process", side_effect=gone)):
            for pid in ("", "x", None, "12"):
                resource_usage.exe_reported(pid, "D:/apps")
                self.assertIsNone(resource_usage._exe)

    def test_disappearing_or_inaccessible_process_does_not_end_sampling(self):
        worker = process(1, 0, 'pythonw.exe')
        vanished = process(2, 1, 'ffmpeg.exe')
        vanished.as_dict = lambda **kwargs: (_ for _ in ()).throw(resource_usage.psutil.NoSuchProcess(2))
        denied = process(3, 1, 'ffmpeg.exe')
        denied.as_dict = lambda **kwargs: dict(name='ffmpeg.exe', ppid=1, create_time=None)
        with patch.object(resource_usage.psutil, 'process_iter', return_value=[worker, vanished, denied]):
            sampler = resource_usage.Sampler('D:/fixture/adhd-player', 1)
            self.assertEqual(sampler.sample(10)['processes'], 1)
            self.assertEqual(sampler.sample(12)['cpu_percent'], 0)

    def test_reused_pid_does_not_inherit_the_previous_process_cpu(self):
        worker = process(1, 0, 'pythonw.exe')
        with patch.object(resource_usage.psutil, 'process_iter', return_value=[worker]), \
             patch.object(resource_usage.os, 'cpu_count', return_value=1):
            sampler = resource_usage.Sampler('D:/fixture/adhd-player', 1)
            sampler.sample(10)
            worker.as_dict = lambda **kwargs: dict(name='pythonw.exe', ppid=0, create_time=999)
            worker.used = 50
            self.assertEqual(sampler.sample(12)['cpu_percent'], 0)


if __name__ == "__main__":
    unittest.main()
