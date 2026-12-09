"""Read the approved cloud manifest through the real audio handler, without sound.

Own loopback server and temporary SQLite only. No personal browser, playback
events, queue changes, history, ratings or persistent audio writes.
"""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import drive_audio
import local_audio
import music
import player
import server


def check(manifest):
    facts = json.loads(manifest.read_text(encoding='utf-8'))
    facts.setdefault('duration', 234.446)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='drive-http-', dir=ROOT / 'cache') as directory:
        db = Path(directory) / 'registry.sqlite'
        with closing(sqlite3.connect(db)) as con:
            drive_audio.register(con, 'approved-pilot', facts)
        cold = time.monotonic() - started
        expected = drive_audio.RAM.get(facts['name'], facts['file_id'], facts['size'], facts['sha256'])
        httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        timings = []
        try:
            with patch.object(music, 'DB', str(db)), patch.object(
                local_audio, 'audio_path', side_effect=AssertionError('local audio fallback')
            ):
                url = f'http://127.0.0.1:{httpd.server_port}/api/audio?v=approved-pilot'
                for start, end in ((0, 65535), (facts['size'] // 2, facts['size'] // 2 + 65535),
                                   (facts['size'] - 32768, facts['size'] - 1)):
                    began = time.monotonic()
                    with urlopen(Request(url, headers={'Range': f'bytes={start}-{end}'}), timeout=10) as response:
                        assert response.status == 206
                        assert response.headers['Content-Range'] == f"bytes {start}-{end}/{facts['size']}"
                        assert response.headers['Cache-Control'] == 'no-store'
                        assert response.read() == expected[start:end + 1]
                    timings.append(round((time.monotonic() - began) * 1000, 3))
                with urlopen(url, timeout=10) as response:
                    assert hashlib.sha256(response.read()).hexdigest() == facts['sha256']
                try:
                    urlopen(Request(url, headers={'Range': f"bytes={facts['size']}-"}), timeout=10)
                except HTTPError as error:
                    assert error.code == 416
                    error.close()
                else:
                    raise AssertionError('invalid Range accepted')
                # Emulate a fresh worker's empty RAM using the persisted registry.
                began = time.monotonic()
                with patch.object(drive_audio, 'RAM', drive_audio.AudioRAM()):
                    with urlopen(Request(url, headers={'Range': 'bytes=0-1023'}), timeout=170) as response:
                        assert response.status == 206
                        assert response.read() == expected[:1024]
                recovered = time.monotonic() - began
            assert {p.name for p in Path(directory).iterdir()} == {'registry.sqlite'}
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(3)
    result = dict(verified=True, size=facts['size'], sha256=facts['sha256'],
                  initial_load_seconds=round(cold, 3), range_milliseconds=timings,
                  empty_ram_recovery_seconds=round(recovered, 3),
                  persistent_audio_written=False, physical_sound_tested=False)
    receipt = ROOT / 'cache/drive-pilot/http-result.json'
    receipt.write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    check(parser.parse_args().manifest)
