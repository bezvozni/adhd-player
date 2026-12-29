"""Local resource measurements scoped to the player and its process trees."""

from collections import deque
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import time

import psutil

import play_queue


INTERVAL = 2
_latest = None


def _path(value):
    return value.replace("\\", "/").strip('"').casefold()


class Sampler:
    def __init__(self, root, worker_pid, extra_pids=()):
        self.root = _path(str(root))
        self.root_pids = {worker_pid, *extra_pids}
        self.last_time = None
        self.last_cpu = {}
        self.peaks = deque()

    def _owns_window(self, process, info):
        name = (info["name"] or "").casefold()
        if name not in ("chrome.exe", "firefox.exe", "msedgewebview2.exe"):
            return False
        try:
            args = [_path(arg) for arg in process.cmdline()]
        except psutil.Error:
            return False
        if name == "msedgewebview2.exe":
            # The exe's window (Shell.cs) and its YouTube sign-in (Accounts.cs) are WebView2 with the profiles
            # <exe folder>/player/webview and webview-signin, which WebView2 extends with a folder (EBWebView).
            # <exe folder>/player is this root unless the exe runs the worker from another folder (--root or
            # ADHD_PLAYER_ROOT); the window's processes are then not counted.
            folders = (f"{self.root}/webview", f"{self.root}/webview-signin")
            data = [arg.removeprefix("--user-data-dir=") for arg in args if arg.startswith("--user-data-dir=")]
            return any(value == folder or value.startswith(folder + "/") for value in data for folder in folders)
        return (f"--user-data-dir={self.root}/browser/chrome-player" in args
                or f"{self.root}/browser/firefox-profile" in args)

    def sample(self, now=None):
        now = time.monotonic() if now is None else now
        processes = {}
        for process in psutil.process_iter():
            try:
                # process_iter caches Process objects. Another caller can replace
                # their info attribute at any time; keep our own snapshot instead.
                info = process.as_dict(attrs=["name", "ppid", "create_time"])
                if info["create_time"] is not None:
                    processes[process.pid] = (process, info)
            except psutil.Error:
                continue
        owned = self.root_pids | {pid for pid, (p, info) in processes.items() if self._owns_window(p, info)}
        children = {}
        for pid, (_, info) in processes.items():
            children.setdefault(info["ppid"], []).append(pid)
        additions = list(owned)
        while additions:
            for child in children.get(additions.pop(), ()):
                if child not in owned:
                    owned.add(child)
                    additions.append(child)
        current, ram = {}, 0
        for pid in owned & processes.keys():
            process, info = processes[pid]
            try:
                with process.oneshot():
                    cpu, memory = process.cpu_times(), process.memory_info()
                current[(pid, info["create_time"])] = cpu.user + cpu.system
                ram += memory.rss
            except psutil.Error:
                continue
        cpu_percent = None
        if self.last_time is not None and now > self.last_time:
            used = sum(max(0, cpu - self.last_cpu[key]) for key, cpu in current.items() if key in self.last_cpu)
            cpu_percent = min(100., 100 * used / ((now - self.last_time) * (os.cpu_count() or 1)))
            self.peaks.append((now, cpu_percent))
        self.last_time, self.last_cpu = now, current
        while self.peaks and self.peaks[0][0] < now - 60:
            self.peaks.popleft()
        peak = max((value for _, value in self.peaks), default=None)
        return {"cpu_percent": None if cpu_percent is None else round(cpu_percent, 2),
                "cpu_peak": None if peak is None else round(peak, 2),
                "ram_mib": round(ram / (1024 ** 2)), "processes": len(current)}


def snapshot():
    return _latest


def monitor(database, root):
    global _latest
    sampler = Sampler(root, os.getpid())
    uri = Path(database).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as con:
        while True:
            try:
                _latest = {**sampler.sample(), **play_queue.discovery_workload(con)}
            except sqlite3.Error:
                pass
            time.sleep(INTERVAL)
