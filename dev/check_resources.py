"""Check sampler races and player HTTP latency using owned synthetic load only."""
from contextlib import closing, ExitStack
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from urllib.request import Request, urlopen
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import music
import player
import server
import resource_usage


def check():
    with tempfile.TemporaryDirectory(prefix='resource-check-', dir=ROOT / 'cache') as temporary, ExitStack() as stack:
        home = Path(temporary).resolve()
        assert home.is_relative_to((ROOT / 'cache').resolve())
        audio = home / 'cache/audio/synthetic/audio.m4a'
        audio.parent.mkdir(parents=True)
        data = bytes(range(256)) * 16
        audio.write_bytes(data)
        database = home / 'fixture.sqlite'
        with closing(sqlite3.connect(database)) as con:
            con.execute('create table local_audio(videoId text,state text,path text)')
            con.execute("insert into local_audio values('synthetic','ready',?)", (str(audio),))
            con.execute('create table queue_transitions(token text,kind text,at real)')
            con.executemany("insert into queue_transitions values(?,'early',?)",
                            [(str(i), time.time()) for i in range(4)])
            con.commit()
        stack.enter_context(patch.object(music, 'HERE', str(home)))
        stack.enter_context(patch.object(music, 'DB', str(database)))
        stack.enter_context(patch.object(resource_usage, '_latest', None))
        child = subprocess.Popen([sys.executable, '-B', '-c',
            'import time; end=time.monotonic()+2;\nwhile time.monotonic()<end: sum(range(2000))\ntime.sleep(10)'],
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        stop = threading.Event()
        samples, errors = [], []

        def collide():
            while not stop.is_set():
                # This independent caller replaces shared Process.info with just name.
                list(resource_usage.psutil.process_iter(['name']))
                stop.wait(.02)

        def sample():
            sampler = resource_usage.Sampler(home, os.getpid())
            try:
                with closing(sqlite3.connect(database)) as con:
                    while not stop.is_set():
                        result = {**sampler.sample(), **resource_usage.play_queue.discovery_workload(con)}
                        samples.append(result)
                        resource_usage._latest = result
                        stop.wait(.05)
            except Exception as error:
                errors.append(type(error).__name__)

        httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threads = [threading.Thread(target=target, daemon=True) for target in
                   (collide, sample, httpd.serve_forever)]
        for thread in threads:
            thread.start()
        timings = []
        try:
            deadline = time.monotonic() + 5
            while resource_usage.snapshot() is None and time.monotonic() < deadline:
                stop.wait(.02)
            assert resource_usage.snapshot() is not None, errors
            base = f'http://127.0.0.1:{httpd.server_port}'
            for _ in range(12):
                for route in ('/api/resources', '/api/ping', '/api/audio?v=synthetic'):
                    began = time.monotonic()
                    with urlopen(Request(base + route, headers={'Range': 'bytes=10-19'}), timeout=3) as response:
                        body = response.read()
                        if route.startswith('/api/audio'):
                            assert response.status == 206 and body == data[10:20]
                        elif route == '/api/resources':
                            facts = json.loads(body)
                            assert facts['manual_switches_per_minute'] == 4
                            assert facts['local_fingerprints'] == 96
                    timings.append((time.monotonic() - began) * 1000)
                stop.wait(.1)
            child.terminate()
            child.wait(timeout=3)
            assert not errors, errors
            assert len(samples) >= 3
            assert max(s['processes'] for s in samples) >= 2, 'owned child was not sampled'
            assert any(s['cpu_percent'] is not None and s['cpu_percent'] > 0 for s in samples)
            assert max(timings) < 1000, timings
        finally:
            stop.set()
            httpd.shutdown()
            httpd.server_close()
            for thread in threads:
                thread.join(3)
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=3)
        result = dict(verified=True, samples=len(samples), http_requests=len(timings),
                      max_http_ms=round(max(timings), 3),
                      peak_cpu_percent=max(s['cpu_percent'] or 0 for s in samples),
                      max_processes=max(s['processes'] for s in samples),
                      synthetic_switches_per_minute=4, local_fingerprints=96,
                      personal_accounts_used=False, listener_restarted=False, physical_sound_tested=False)
    (ROOT / 'cache/resource-check.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result))


if __name__ == '__main__':
    check()
