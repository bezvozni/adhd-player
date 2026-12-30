"""music._lock counts how long a thread waited for it, while that thread asks (issue #288).

player.next_tracks opens a tally (music.lock_waits.seconds = 0.0), so a slow /api/next says how long it waited for the
database lock, whichever module took it. Every other thread gets a plain lock.
"""
import threading
import time
import unittest

import music

HOLD = .3        # seconds another thread keeps the lock
PATIENCE = 60    # for the steps the tests do not time, on a loaded machine


class LockWaitTests(unittest.TestCase):
    def setUp(self):
        self.lock = music._Lock()
        music.lock_waits.seconds = None
        self.addCleanup(setattr, music.lock_waits, 'seconds', None)

    def held_elsewhere(self):
        """Another thread takes the lock and lets it go HOLD seconds later."""
        taken = threading.Event()

        def hold():
            with self.lock:
                taken.set()
                time.sleep(HOLD)

        holder = threading.Thread(target=hold)
        holder.start()
        self.addCleanup(holder.join, PATIENCE)
        self.assertTrue(taken.wait(PATIENCE))

    def test_a_counting_thread_adds_its_wait(self):
        music.lock_waits.seconds = 0.0
        self.held_elsewhere()
        with self.lock:
            pass
        # The hold began a moment before this thread asked; half of it is far above an uncontended acquire.
        self.assertGreaterEqual(music.lock_waits.seconds, HOLD / 2)

    def test_a_thread_that_does_not_count_gets_a_plain_lock(self):
        self.held_elsewhere()
        with self.lock:
            pass
        self.assertIsNone(getattr(music.lock_waits, 'seconds', None))

    def test_the_tally_belongs_to_its_thread(self):
        music.lock_waits.seconds = 0.0
        waited = []

        def wait():   # another thread that counts too waits for the lock this thread holds
            music.lock_waits.seconds = 0.0
            with self.lock:
                waited.append(music.lock_waits.seconds)

        with self.lock:
            waiter = threading.Thread(target=wait)
            waiter.start()
            time.sleep(HOLD)
        waiter.join(PATIENCE)
        self.assertGreater(waited[0], 0)
        self.assertLess(music.lock_waits.seconds, HOLD / 2)   # this thread took the lock at once

    def test_it_behaves_as_a_lock(self):
        self.assertFalse(self.lock.locked())
        with self.lock:
            self.assertTrue(self.lock.locked())
            got = []
            other = threading.Thread(target=lambda: got.append(self.lock.acquire(blocking=False)))
            other.start()
            other.join(PATIENCE)
            self.assertEqual(got, [False])
        self.assertFalse(self.lock.locked())
        self.assertTrue(self.lock.acquire(timeout=1))
        self.lock.release()

    def test_the_music_database_lock_is_one(self):
        self.assertIsInstance(music._lock, music._Lock)


if __name__ == '__main__':
    unittest.main()
