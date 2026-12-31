"""The remembered first answer reads only the rows of the tracks it offers (#428): on a busy worker every row fetched waits for
the interpreter, and reading every Drive recording took 11 s right after a start."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import music
import player
from tests.paths import CACHE
from tests.queue.test_first_ask_remembered import FirstAskRememberedTests, ids


class BlockedByKey(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='keyed-', dir=CACHE)))
        self.enterContext(patch.object(music, 'DB', str(self.root / 'music.sqlite')))
        self.con = music.db()
        self.addCleanup(self.con.close)
        player._tables(self.con)
        rows = {'served': [('s-new', "datetime('now')"), ('s-old', "datetime('now','-4 day')")],
                'unplayable': [('u', "datetime('now')")]}
        for table, values in rows.items():
            for vid, at in values:
                self.con.execute(f'insert into {table}(videoId,at) values(?,{at})', (vid,))
        for vid, outcome, at in (('done', 'done', "datetime('now','-9 day')"), ('unheard-new', 'unheard', "datetime('now')"),
                                 ('unheard-old', 'unheard', "datetime('now','-2 hour')"), ('skipped', 'skip', "datetime('now')")):
            self.con.execute(f"insert into plays(videoId,outcome,at) values(?,?,{at})", (vid, outcome))
        self.con.commit()

    def test_by_key_is_the_whole_set_cut_to_the_ids(self):
        every = player._blocked(self.con)
        self.assertEqual(every, {'s-new', 'u', 'done', 'unheard-new'})
        asked = ['s-new', 's-old', 'u', 'done', 'unheard-new', 'unheard-old', 'skipped', 'never']
        self.assertEqual(player._blocked(self.con, asked), every)
        self.assertEqual(player._blocked(self.con, ['u', 'skipped']), {'u'})
        self.assertEqual(player._blocked(self.con, []), set())


class RememberedByKey(FirstAskRememberedTests):
    """The #396 tests again, with the Drive and the local reads checked to be keyed."""

    def setUp(self):
        super().setUp()
        recordings, asked = player.drive_audio.recordings, []
        self.asked = asked

        def keyed(con, ids=None):
            asked.append(ids)
            return recordings(con, ids)
        self.enterContext(patch.object(player.drive_audio, 'recordings', keyed))

    def test_the_first_ask_reads_only_its_own_tracks(self):
        offered = self.offered()
        self.asked.clear()
        self.assertEqual(ids(self.first_ask()), offered)
        self.assertTrue(self.asked, 'the Drive recordings were read')
        self.assertNotIn(None, self.asked, 'every recording was read, not only the offered ones')
        self.assertEqual(sorted(self.asked[-1]), sorted(offered))


if __name__ == '__main__':
    unittest.main()
