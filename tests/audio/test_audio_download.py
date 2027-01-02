"""audio_download (#624): which path brings the audio, and how the direct path is paced. No network: yt-dlp is
replaced by a fake download_bytes, and the clock is a list the tests move."""
import threading
import unittest
from unittest.mock import patch

import audio_download
import route_gateway


def gate(**kwargs):
    t = [1000.0]
    g = audio_download.DirectGate(clock=lambda: t[0], **kwargs)
    return g, t


class PathsTests(unittest.TestCase):
    def test_direct_is_the_default_and_the_route_only_when_named(self):
        self.assertEqual(audio_download.paths({}), ('direct',))
        self.assertEqual(audio_download.paths({'route_api_url': 'http://127.0.0.1:18889'}), ('direct',),
                         'an address alone does not bring the route service back')
        self.assertEqual(audio_download.paths({'download_paths': ['route', 'direct']}), ('route', 'direct'))
        self.assertEqual(audio_download.paths({'download_paths': 'Route'}), ('route',))
        self.assertEqual(audio_download.paths({'download_paths': ['vpn', 'direct', 'direct']}), ('direct',))
        self.assertEqual(audio_download.paths({'download_paths': ['vpn']}), ('direct',))
        self.assertEqual(audio_download.paths(None), ('direct',))

    def test_bot_checks_and_rate_limits_are_told_apart_from_dead_videos(self):
        kind = audio_download.classify
        self.assertEqual(kind(RuntimeError("Sign in to confirm you're not a bot")), 'bot')
        self.assertEqual(kind(RuntimeError('The current session has been rate-limited by YouTube for up to an hour')),
                         'bot')
        self.assertEqual(kind(RuntimeError('HTTP Error 429: Too Many Requests')), 'bot')
        self.assertEqual(kind(RuntimeError('Sign in to confirm your age')), 'video_unavailable')
        self.assertEqual(kind(RuntimeError('Tunnel connection failed: 502 Proxy Error')), 'proxy')
        self.assertEqual(kind(RuntimeError('ERROR: [youtube] x: Video unavailable')), 'video_unavailable')
        self.assertEqual(kind(RuntimeError('something else')), 'other')


class DirectGateTests(unittest.TestCase):
    def test_at_most_so_many_at_once_and_a_gap_between_starts(self):
        g, t = gate(at_once=2, gap=10.0)
        waits = []
        def wait(timeout):            # a wait moves the fake clock instead of sleeping
            waits.append(timeout)
            t[0] += timeout
        g._cond.wait = wait
        self.assertTrue(g.acquire())
        self.assertEqual(waits, [])
        self.assertTrue(g.acquire())
        self.assertGreaterEqual(t[0], 1010.0, 'the second start waits out the gap')
        # Both slots busy: a third waits in whole seconds (only a release wakes it sooner), never in short polls.
        waits.clear()
        def release_after_a_while(timeout):
            waits.append(timeout)
            t[0] += timeout
            if len(waits) == 5:
                g._active -= 1
        g._cond.wait = release_after_a_while
        self.assertTrue(g.acquire())
        self.assertEqual(waits[:5], [1.0] * 5, 'the archive threads must not wake twenty times a second')
        self.assertGreaterEqual(t[0], 1020.0, 'and the gap after the previous start still holds')

    def test_a_paused_wait_still_sees_the_worker_stop(self):
        g, t = gate(pause=600.0)
        stop = threading.Event()
        waits = []
        def wait(timeout):
            waits.append(timeout)
            t[0] += timeout
            if len(waits) == 3:
                stop.set()
        g._cond.wait = wait
        with patch.object(audio_download.music, 'log'):
            g.note_bot()
        self.assertFalse(g.acquire(stop))
        self.assertEqual(waits, [1.0, 1.0, 1.0])
        waits.clear()
        self.assertFalse(g.acquire(wait_paused=4.0))
        self.assertEqual(sum(waits), 4.0, 'a paused acquire gives up after wait_paused seconds')

    def test_a_bot_check_pauses_every_direct_download_and_the_pause_doubles_until_a_success(self):
        g, t = gate(at_once=4, gap=0.0, pause=1800.0, pause_max=4 * 3600.0)
        with patch.object(audio_download.music, 'log') as log:
            self.assertEqual(g.note_bot(), 1800.0)
            self.assertEqual(g.note_bot(), 0.0, 'downloads already under way when the pause began change nothing')
            self.assertFalse(g.acquire(wait_paused=0))
            self.assertEqual(g.paused(), 1800.0)
            t[0] += 1800.0
            self.assertTrue(g.acquire())
            g.release()
            self.assertEqual(g.note_bot(), 3600.0)
            t[0] += 3600.0
            self.assertEqual(g.note_bot(), 7200.0)
            t[0] += 7200.0
            self.assertEqual(g.note_bot(), 4 * 3600.0)
            t[0] += 4 * 3600.0
            self.assertEqual(g.note_bot(), 4 * 3600.0, 'never longer than the longest pause')
            g.note_ok()
            t[0] += 4 * 3600.0
            self.assertEqual(g.note_bot(), 4 * 3600.0, 'a success of a download begun before the pause counts not')
            t[0] += 4 * 3600.0
            g.note_ok()
            self.assertEqual(g.note_bot(), 1800.0, 'a success brings the short pause back')
        self.assertIn('direct downloads pause 30 min', log.call_args_list[0].args[0])

    def test_a_stopped_worker_gets_no_turn(self):
        g, t = gate()
        stop = threading.Event()
        stop.set()
        self.assertFalse(g.acquire(stop))


class TurnTests(unittest.TestCase):
    def test_the_direct_path_downloads_without_a_proxy_and_frees_its_turn(self):
        g, t = gate(at_once=1, gap=0.0)
        with patch.object(audio_download.local_audio, 'download_bytes',
                          return_value=(b'x', '.webm', {})) as download:
            turn = audio_download.turn({}, gate=g)
            data, ext, facts = turn.fetch('https://music.youtube.com/watch?v=x', (), max_bytes=100)
        self.assertNotIn('proxy', download.call_args.kwargs)
        self.assertEqual((turn.path, facts['download_path']), ('direct', 'direct'))
        self.assertEqual(g._active, 0)
        turn.close()
        self.assertEqual(g._active, 0, 'closing twice frees one turn once')

    def test_a_bot_answer_on_the_direct_path_pauses_the_gate(self):
        g, t = gate(at_once=1, gap=0.0, pause=600.0)
        with patch.object(audio_download.local_audio, 'download_bytes',
                          side_effect=RuntimeError("Sign in to confirm you're not a bot")), \
             patch.object(audio_download.music, 'log'):
            turn = audio_download.turn({}, gate=g)
            with self.assertRaises(RuntimeError):
                turn.fetch('https://music.youtube.com/watch?v=x', (), max_bytes=100)
        self.assertEqual(g.paused(), 600.0)
        self.assertEqual(g._active, 0)

    def test_no_turn_while_paused_unless_the_route_is_named(self):
        g, t = gate(pause=600.0)
        g._cond.wait = lambda timeout: t.__setitem__(0, t[0] + timeout)
        with patch.object(audio_download.music, 'log'):
            g.note_bot()
        self.assertIsNone(audio_download.turn({}, gate=g))
        for named in (['route', 'direct'], ['direct', 'route']):
            self.assertIsNotNone(audio_download.turn({'download_paths': named}, gate=g))
        self.assertEqual(g._active, 0)

    def test_a_direct_first_turn_hands_over_to_the_route_at_once_during_a_pause(self):
        g, t = gate(pause=600.0)
        with patch.object(audio_download.music, 'log'):
            g.note_bot()
        g._cond.wait = lambda timeout: self.fail('with a route named, a pause must not hold the attempt')
        turn = audio_download.turn({'download_paths': ['direct', 'route']}, gate=g)
        self.assertIsNotNone(turn)
        self.assertEqual(g._active, 0)

    def test_a_silent_route_falls_through_to_a_direct_slot_that_is_freed(self):
        g, t = gate(at_once=1, gap=0.0)
        rid = '1' * 13 + '-' + 'a' * 32
        with patch.object(audio_download, '_via_route', side_effect=route_gateway.RouteUnavailable('x')), \
             patch.object(audio_download.local_audio, 'download_bytes', return_value=(b'x', '.webm', {})):
            turn = audio_download.turn({'download_paths': ['route', 'direct']}, gate=g)
            self.assertEqual(g._active, 0, 'no direct slot before the route has failed')
            turn.fetch('u', (), max_bytes=1, hub=object(), request_id=rid)
        self.assertEqual((turn.path, g._active), ('direct', 0))
        turn.close()
        self.assertEqual(g._active, 0)

    def test_the_route_never_queues_behind_the_direct_pacing(self):
        g, t = gate(at_once=1, gap=10.0)
        self.assertTrue(g.acquire())          # the one direct slot is busy, and the gap has not passed
        g._cond.wait = lambda timeout: self.fail('a route-first turn must not wait for the direct path')
        with patch.object(audio_download, '_via_route', return_value=(b'x', '.webm', {})):
            turn = audio_download.turn({'download_paths': ['route', 'direct']}, gate=g)
            turn.fetch('u', (), max_bytes=1, hub=object(), request_id='1' * 13 + '-' + 'a' * 32)
            turn.close()
        self.assertEqual((turn.path, g._active, g._next_start), ('route', 1, 1010.0))

    def test_the_route_path_is_used_first_when_named_and_keeps_an_uncertain_request(self):
        g, t = gate(at_once=1, gap=0.0)
        rid = '1' * 13 + '-' + 'a' * 32
        with patch.object(audio_download, '_via_route', side_effect=route_gateway.RouteAcquisitionUnknown(rid)):
            turn = audio_download.turn({'download_paths': ['route']}, gate=g)
            with self.assertRaises(route_gateway.RouteAcquisitionUnknown):
                turn.fetch('u', (), max_bytes=1, hub=object(), request_id=rid)
        self.assertTrue(turn.route_unknown)

    def test_a_route_lease_carries_its_proxy_to_the_download(self):
        from contextlib import contextmanager
        @contextmanager
        def session(**kwargs):
            yield {'local_proxy_url': 'http://127.0.0.1:18888', 'lease_id': 'l'}
        class Hub:
            pass
        hub = Hub()
        hub.session = session
        g, t = gate()
        with patch.object(audio_download.local_audio, 'download_bytes',
                          return_value=(b'x', '.webm', {})) as download:
            turn = audio_download.turn({'download_paths': ['route', 'direct']}, gate=g)
            turn.fetch('u', (), max_bytes=1, hub=hub, request_id='1' * 13 + '-' + 'a' * 32)
            turn.close()
        self.assertEqual(download.call_args.kwargs['proxy'], 'http://127.0.0.1:18888')
        self.assertEqual(turn.path, 'route')
        self.assertEqual(g._active, 0)


if __name__ == '__main__':
    unittest.main()
