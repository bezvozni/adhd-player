"""A worker start: "worker up" in the first-sound log line counts from the process start (issue #89)."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import desktop
import music
import server
import updates
import worker


class Stop(Exception):
    pass


class WorkerStartTests(unittest.TestCase):
    def test_worker_up_counts_from_the_process_start_not_from_the_server_start(self):
        # The process starts at 1000 s, the database preparation runs from 1005 s to 1025 s and only then does the
        # server open; the first sound comes at 1060 s. Counted from the server's import it would say 35 s.
        logged, threads = [], []
        clock = SimpleNamespace(monotonic=iter([1000.0, 1005.0, 1025.0]).__next__)

        def thread(target, name=None, args=()):
            threads.append((target, server.WORKER_STARTED))
        with patch.object(worker, 'time', clock), \
                patch.object(worker, '_prepare_process'), patch.object(worker, '_prepare_database'), \
                patch.object(worker, '_thread', side_effect=thread), \
                patch.object(worker, '_start_volume_owner', side_effect=lambda: threads.append(('volume owner',))), \
                patch.object(worker, '_keys_watch', side_effect=Stop), \
                patch.object(updates, 'watch'), patch.object(updates, 'serving'), \
                patch.object(desktop, 'single_instance', return_value=object()), \
                patch.object(server, 'open_server', return_value='fixture server'), \
                patch.object(server, 'WORKER_STARTED', server.WORKER_STARTED), \
                patch.object(music, 'log', side_effect=logged.append):
            with self.assertRaises(Stop):
                worker.run()
            # The volume owner starts before the server, so the volume routes find it from the first request
            # (ADR-0009, #285), and the server learns the process start before its thread starts, so no first
            # request can miss either.
            self.assertEqual(threads[:2], [('volume owner',), (server.serve, 1000.0)])
            with patch.object(server, 'time', SimpleNamespace(monotonic=lambda: 1060.0)):
                server.post_startup(None, {'ms': 4321, 'videoId': 'sp:fixture'})
        self.assertEqual(logged, ['worker: database prepared in 20.0 s before the server started',
                                  'player: first sound 4321 ms after the page opened, worker up 60 s (sp:fixture)'])


if __name__ == "__main__":
    unittest.main()
