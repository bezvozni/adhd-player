"""A worker answer slower than a second, or one that fails, leaves one line in worker.log with its method, path and
time (issue #288). A client that saw a 2 s answer can then tell whether the worker spent those seconds.

At most one line per method, path and outcome every 10 s, so a worker stalled for minutes does not flood the log; the
next line counts the answers left out. The long polls and the audio bodies take as long as the client keeps them open,
so they write nothing. The line names the path without its query string, and a fixed label for a path outside the
routes: never a track id or a title.
"""
import http.client
import json
import threading
import time
import unittest
from unittest.mock import patch

import music
import server

QUICK = .2     # the slow limit in the Handler tests, so a test answer is slow after a short sleep
PATIENCE = 60  # for the requests themselves on a loaded machine


class NoteSlowTests(unittest.TestCase):
    """note_slow with synthetic times: started and now are time.monotonic() values."""

    def setUp(self):
        self.log = self.enterContext(patch.object(music, 'log'))
        self.enterContext(patch.object(server, '_slow', {}))

    def lines(self):
        return [call.args[0] for call in self.log.call_args_list]

    def test_one_line_per_path_every_ten_seconds_and_the_next_one_counts_the_rest(self):
        server.note_slow('GET', '/api/ping', 0, 2.37)
        self.assertEqual(self.lines(), ['server: slow GET /api/ping 2370 ms'])
        server.note_slow('GET', '/api/ping', 5, 7.5)       # slow too, 5 s after the line above
        self.assertEqual(len(self.lines()), 1)
        server.note_slow('GET', '/api/ping', 20, 21.5)
        self.assertEqual(self.lines()[1:], ['server: slow GET /api/ping 1500 ms (+1 more)'])

    def test_long_polls_audio_and_answers_within_a_second_write_nothing(self):
        server.note_slow('GET', '/api/cmd', 0, 25)
        server.note_slow('GET', '/api/volume-wait', 0, 25)
        server.note_slow('GET', '/api/volume/state', 0, 10)   # the volume owner's long poll (#285)
        server.note_slow('GET', '/api/audio', 0, 25)
        server.note_slow('GET', '/api/volume', 30, 30.2)
        server.note_slow('GET', '/api/volume', 40, 41)
        self.assertEqual(self.lines(), [])

    def test_each_method_and_path_has_its_own_limit(self):
        server.note_slow('GET', '/api/ping', 0, 2.37)
        server.note_slow('GET', '/api/volume', 1, 3.03)
        server.note_slow('POST', '/api/volume', 2, 3.5)
        server.note_slow('POST', '/api/cmd', 3, 4.25)      # a key sending a command is not the page's long poll
        self.assertEqual(self.lines(), ['server: slow GET /api/ping 2370 ms', 'server: slow GET /api/volume 2030 ms',
                                        'server: slow POST /api/volume 1500 ms', 'server: slow POST /api/cmd 1250 ms'])

    def test_a_failure_is_written_even_when_quick(self):
        server.note_slow('POST', '/api/event', 0, .01, failed='OperationalError')
        server.note_slow('POST', '/api/event', 1, 1.01, failed='OperationalError')
        server.note_slow('POST', '/api/event', 11, 11.02, failed='OperationalError')
        self.assertEqual(self.lines(), ['server: failed POST /api/event 10 ms, OperationalError',
                                        'server: failed POST /api/event 20 ms, OperationalError (+1 more)'])

    def test_a_failure_right_after_a_slow_line_on_the_same_path_is_still_written(self):
        server.note_slow('GET', '/api/ping', 0, 2.0)
        server.note_slow('GET', '/api/ping', 3, 3.1, failed='OperationalError')
        server.note_slow('GET', '/api/ping', 4, 6.0)       # slow again within 10 s of the slow line
        server.note_slow('GET', '/api/ping', 5, 5.1, failed='OperationalError')   # and failed again
        self.assertEqual(self.lines(), ['server: slow GET /api/ping 2000 ms',
                                        'server: failed GET /api/ping 100 ms, OperationalError'])
        server.note_slow('GET', '/api/ping', 15, 15.1, failed='OperationalError')
        self.assertEqual(self.lines()[2:], ['server: failed GET /api/ping 100 ms, OperationalError (+1 more)'])

    def test_paths_outside_the_routes_are_named_by_a_fixed_label(self):
        self.assertEqual(server.answer_path('/api/ping', server.GET_ROUTES), '/api/ping')
        self.assertEqual(server.answer_path('/ui/queue-view.js', server.GET_ROUTES), '/ui/*')
        self.assertEqual(server.answer_path('/app/icon.svg', server.GET_ROUTES), '/app/*')
        self.assertEqual(server.answer_path('/video', server.GET_ROUTES), '/video')
        self.assertEqual(server.answer_path('/trackid0001', server.GET_ROUTES), '(no route)')
        self.assertEqual(server.answer_path('/api/ping', server.POST_ROUTES), '(no route)')


class Quiet(server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass   # the worker prints the traceback to worker.err; these tests read worker.log


class HandlerTests(unittest.TestCase):
    """The real Handler on a free port, its routes replaced by stand-ins that take as long as a test needs."""

    def setUp(self):
        self.log = self.enterContext(patch.object(music, 'log'))
        self.enterContext(patch.object(server, '_slow', {}))
        self.limit = server.SLOW_S
        self.enterContext(patch.object(server, 'SLOW_S', QUICK))
        httpd = Quiet(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.port = httpd.server_address[1]

    def route(self, table, path, seconds=0.0, failure=None):
        def answer(h, arg):
            time.sleep(seconds)
            if failure:
                raise failure
            return h._json({'ok': True})
        self.enterContext(patch.dict(table, {path: answer}))

    def send(self, method, target, body=None):
        """The answer's status, or None when the worker dropped the connection."""
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=PATIENCE)
        try:
            conn.request(method, target, body=json.dumps(body) if body is not None else None)
            response = conn.getresponse()
            response.read()
            return response.status
        except (http.client.RemoteDisconnected, ConnectionResetError):
            return None
        finally:
            conn.close()

    def lines(self):
        return [call.args[0] for call in self.log.call_args_list]

    def took(self, line, start):
        """The milliseconds in a line that begins with start."""
        self.assertTrue(line.startswith(start), line)
        return int(line[len(start):].split(' ms')[0])

    def test_a_slow_get_names_its_path_without_the_query(self):
        self.route(server.GET_ROUTES, '/api/track', QUICK * 2)
        self.assertEqual(self.send('GET', '/api/track?v=trackid0001'), 200)
        [line] = self.lines()
        self.assertGreaterEqual(self.took(line, 'server: slow GET /api/track '), QUICK * 2 * 1000)
        self.assertNotIn('trackid0001', line)
        self.assertNotIn('?', line)

    def test_a_slow_post_still_gets_its_answer_and_names_its_path(self):
        self.route(server.POST_ROUTES, '/api/event', QUICK * 2)
        self.assertEqual(self.send('POST', '/api/event', {'kind': 'start', 'videoId': 'trackid0001'}), 200)
        [line] = self.lines()
        self.assertGreaterEqual(self.took(line, 'server: slow POST /api/event '), QUICK * 2 * 1000)
        self.assertNotIn('trackid0001', line)

    def test_the_page_long_poll_writes_nothing(self):
        self.route(server.GET_ROUTES, '/api/cmd', QUICK * 2)
        self.assertEqual(self.send('GET', '/api/cmd?pid=page1'), 200)
        self.assertEqual(self.lines(), [])

    def test_a_quick_answer_writes_nothing(self):
        self.route(server.GET_ROUTES, '/api/ping')
        with patch.object(server, 'SLOW_S', self.limit):   # the worker's own limit, not the tests' short one
            self.assertEqual(self.send('GET', '/api/ping'), 200)
        self.assertEqual(self.lines(), [])

    def test_slow_page_files_and_unknown_paths_write_a_line_too(self):
        # The ui blocks load with the page, before its first sound; an unknown path is named '(no route)'.
        real = server.UI_BLOCK

        class Slow:
            def match(self, path):
                time.sleep(QUICK * 2)
                return real.match(path)

        self.enterContext(patch.object(server, 'UI_BLOCK', Slow()))
        self.assertEqual(self.send('GET', '/ui/queue-view.js'), 200)
        self.assertEqual(self.send('GET', '/trackid0001/elsewhere'), 404)
        block, unknown = self.lines()
        self.assertGreaterEqual(self.took(block, 'server: slow GET /ui/* '), QUICK * 2 * 1000)
        self.assertGreaterEqual(self.took(unknown, 'server: slow GET (no route) '), QUICK * 2 * 1000)
        self.assertNotIn('trackid0001', unknown)

    def test_a_route_that_fails_writes_its_error_type_and_not_its_message(self):
        self.route(server.GET_ROUTES, '/api/ping', failure=RuntimeError('trackid0001 Some Title'))
        self.assertIsNone(self.send('GET', '/api/ping'))
        [line] = self.lines()
        self.took(line, 'server: failed GET /api/ping ')
        self.assertTrue(line.endswith(' ms, RuntimeError'), line)


if __name__ == '__main__':
    unittest.main()
