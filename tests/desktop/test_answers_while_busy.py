"""The worker answers a short request quickly while its other threads compute (#429).

The real Handler serves one cheap route on a free port while busy pure-Python threads stand in for a selection and
the background jobs. With Python's default 5 ms switch interval the answer waited about 0.3 s at the median here,
and a key press on the live player waited 1-3 s; the worker's 1 ms interval gives the server thread its turn sooner.
The test compares the two in one run: a fixed limit failed on a slower CI runner (#458).
"""
import http.client
import os
import tempfile
import statistics
import sys
import threading
import time
import unittest
from unittest.mock import patch

import music
import server
import worker

BUSY_THREADS = 8
REQUESTS = 30
FASTER = 0.6       # short turns answer in under this share of the default's time
CEILING_S = 0.5    # and never slower than this, however slow the runner


def _busy(stop):
    table = {}
    while not stop.is_set():
        for i in range(20000):   # pure Python: it holds the GIL between switches
            table[i % 997] = str(i) * 3


class AnswersWhileBusy(unittest.TestCase):
    def setUp(self):
        before = sys.getswitchinterval()
        self.addCleanup(sys.setswitchinterval, before)
        self.enterContext(patch.object(music, 'log'))   # a slow answer is not written to the checkout's log
        self.enterContext(patch.dict(server.GET_ROUTES, {'/api/ping': lambda h, *_: h._send(200, '{"ok": true}')}))
        self.httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def ask(self):
        started = time.perf_counter()
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        try:
            conn.request('GET', '/api/ping')
            self.assertEqual(conn.getresponse().status, 200)
        finally:
            conn.close()
        return time.perf_counter() - started

    def median_answer(self):
        """The median time of a short request while BUSY_THREADS pure-Python threads compute."""
        stop = threading.Event()
        busy = [threading.Thread(target=_busy, args=(stop,), daemon=True) for _ in range(BUSY_THREADS)]
        for thread in busy:
            thread.start()
        try:
            time.sleep(.2)
            return statistics.median(self.ask() for _ in range(REQUESTS))
        finally:
            stop.set()
            for thread in busy:
                thread.join()

    def test_the_worker_shares_the_interpreter_in_short_turns(self):
        # Judged against Python's default in the same run, so a slow or busy runner cannot fail it alone (#458).
        sys.setswitchinterval(0.005)
        default = self.median_answer()
        worker.share_the_interpreter()
        self.assertLessEqual(sys.getswitchinterval(), 0.001)
        short = self.median_answer()
        self.assertLess(short, default * FASTER, f'median answer {short * 1000:.0f} ms with short turns, '
                        f'{default * 1000:.0f} ms with the default, while {BUSY_THREADS} threads compute')
        self.assertLess(short, CEILING_S, f'median answer {short * 1000:.0f} ms while {BUSY_THREADS} threads compute')

    def test_the_worker_process_sets_it_before_anything_runs(self):
        sys.setswitchinterval(0.005)
        root = self.enterContext(tempfile.TemporaryDirectory(prefix='switch-'))
        self.enterContext(patch.object(music, 'HERE', root))
        self.enterContext(patch.dict(os.environ))
        with patch.object(worker.desktop, 'fine_timer') as fine_timer:
            worker._prepare_process()
        self.assertEqual(sys.getswitchinterval(), worker.SWITCH_INTERVAL_S)
        fine_timer.assert_called_once_with()   # on Windows a 1 ms interval would round up to the 15.6 ms tick


if __name__ == '__main__':
    unittest.main()
