"""M54: suspected misskips — skips before the listener could hear the track."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import intro
import misskip
import music
import player

ROOT = Path(__file__).resolve().parent


def tone(seconds, silent_lead=0.0):
    t = np.arange(int(seconds * intro.RATE)) / intro.RATE
    samples = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    samples[:int(silent_lead * intro.RATE)] = 0.0005 * np.random.default_rng(1).standard_normal(int(silent_lead * intro.RATE))
    return samples


class OnsetAndScoreTests(unittest.TestCase):
    def test_audible_onset_finds_silent_intro(self):
        self.assertEqual(intro.audible_onset_ms(tone(30)), 0)
        self.assertEqual(intro.audible_onset_ms(tone(30, silent_lead=4)), 4000)
        self.assertIsNone(intro.audible_onset_ms(np.zeros(intro.RATE * 10, dtype=np.float32)))

    def test_silent_intro_skip_is_suspected_but_loud_intro_skip_is_judged(self):
        silent, why = misskip.suspicion(0, 3000, onset_ms=intro.audible_onset_ms(tone(30, silent_lead=4)))
        self.assertGreaterEqual(silent, .9)
        self.assertIn('silent intro', why)
        loud, _ = misskip.suspicion(0, 3000, onset_ms=intro.audible_onset_ms(tone(30)))
        self.assertEqual(loud, 0)

    def test_sub_recognition_sound_is_suspected_and_grows_less_with_time(self):
        scores = [misskip.suspicion(0, 4000 + ms, onset_ms=4000)[0] for ms in (100, 400, 700, 1000, 3000)]
        self.assertEqual(scores[0], .9)
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual(scores[-2:], [0, 0])

    def test_no_audio_is_suspected_but_fast_skips_of_unanalysed_tracks_still_count(self):
        self.assertEqual(misskip.suspicion(0, 0, no_audio=True)[0], 1.0)
        self.assertEqual(misskip.for_event(None, dict(kind='alt_x', played=[]), lambda con, vid: None)[0], 1.0)
        for heard in (0, 150, 1500, None):
            self.assertEqual(misskip.suspicion(0, heard)[0], 0)  # rapid deliberate skipping keeps teaching

    def test_highlight_start_after_silence_counts_sound_from_the_start(self):
        self.assertEqual(misskip.suspicion(60000, 2000, onset_ms=4000)[0], 0)

    def test_only_manual_skips_are_candidates(self):
        lookup = lambda con, vid: 4000
        self.assertEqual(misskip.for_event(None, dict(kind='end', dwell=1), lookup)[0], 0)
        self.assertEqual(misskip.for_event(None, dict(kind='early', dwell=1), lookup)[0], 0)
        self.assertGreater(misskip.for_event(None, dict(kind='early', manual_switch=True, dwell=1), lookup)[0], .9)
        self.assertGreater(misskip.for_event(None, dict(kind='alt_x', played=[[0, 2.0]]), lookup)[0], .9)

    def test_soften_only_touches_suspected_negative_scores(self):
        self.assertAlmostEqual(misskip.soften(-.8, .95), -.04)
        self.assertEqual(misskip.soften(-.8, .3), -.8)
        self.assertEqual(misskip.soften(.5, 1.0), .5)


class PlayerIntegrationTests(unittest.TestCase):
    def setUp(self):
        (ROOT / 'cache').mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(prefix='test-', dir=ROOT / 'cache')
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / 'cache').mkdir()
        for name, value in {'DB': str(home / 'cache' / 'music.sqlite'), 'HERE': str(home)}.items():
            p = patch.object(music, name, value)
            p.start(); self.addCleanup(p.stop)
        real_db = music.db
        def tracked_db():
            con = real_db()
            self.addCleanup(con.close)
            return con
        p = patch.object(music, 'db', side_effect=tracked_db)
        p.start(); self.addCleanup(p.stop)
        self.addCleanup(patch.stopall)
        self.api = patch.object(music, 'api').start()
        patch.object(music, 'log').start()
        patch.object(player.feedback, 'submit').start()
        patch.object(player.local_audio, 'prepare').start()
        con = music.db()
        music.pool_table(con)
        intro.ensure(con)
        opening = np.zeros((len(intro.PREFIXES), len(intro.TRAITS), 4), dtype=np.float32)
        intro.cache(con, 'silentintro', 'quiet-audio', opening, onset_ms=4000)
        intro.cache(con, 'loudintro00', 'loud-audio', opening, onset_ms=0)
        con.commit()

    def skip(self, vid):
        player.on_event(dict(kind='alt_x', videoId=vid, title='T', artists='A', pos=2, dur=200, dwell=2,
                             manual_switch=True, played=[[0, 2]]))
        return music.db().execute('select reward, misskip from plays where videoId=?', (vid,)).fetchone()

    def test_silent_intro_skip_is_recorded_as_suspected_with_soft_penalty(self):
        silent, loud = self.skip('silentintro'), self.skip('loudintro00')
        self.assertGreaterEqual(silent[1], .9)
        self.assertGreater(silent[0], -.1)
        self.assertIsNone(loud[1])
        self.assertLessEqual(loud[0], -.6)

    def test_suspected_dislike_is_neither_sent_nor_remembered(self):
        player.on_rate(dict(videoId='silentintro', title='T', artists='A', rating='DISLIKE', dwell=2, dur=200))
        self.api.return_value.rate_song.assert_not_called()
        self.assertEqual(music.db().execute('select count(*) from disliked').fetchone()[0], 0)

    def test_judged_early_dislike_still_counts(self):
        player.on_rate(dict(videoId='loudintro00', title='T', artists='A', rating='DISLIKE', dwell=2, dur=200))
        self.api.return_value.rate_song.assert_called_once_with('loudintro00', 'DISLIKE')
        self.assertEqual(music.db().execute('select videoId from disliked').fetchall(), [('loudintro00',)])


if __name__ == '__main__':
    unittest.main()
