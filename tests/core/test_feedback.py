"""Actual listening, exact audio identity and truthful provider receipts."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import feedback
import catalog
import local_audio
import music
import player
import sc
from tests.paths import ROOT


class PlatformFeedbackTests(unittest.TestCase):
    def setUp(self):
        # TikTok is opt-in (M66); every platform is turned on so these tests see all four.
        scope = patch.dict('os.environ', {'MUSIC_PLATFORMS': 'youtube,spotify,soundcloud,tiktok'})
        scope.start(); self.addCleanup(scope.stop)
        self.tmp = tempfile.TemporaryDirectory(prefix='feedback-', dir=ROOT/'cache')
        self.addCleanup(self.tmp.cleanup)
        for key, value in {'HERE':self.tmp.name,'DB':str(Path(self.tmp.name)/'cache/music.sqlite')}.items():
            p=patch.object(music,key,value);p.start();self.addCleanup(p.stop)
        self.con=music.db();self.addCleanup(self.con.close)
        player._tables(self.con);local_audio.table(self.con)

    def status(self, vid):
        return {r['platform']:r['status'] for r in feedback.for_track(self.con,vid)}

    def identity_facts(self, durations=None):
        catalog.ensure(self.con)
        for vid, title, artists in self.con.execute('select videoId,title,artists from tracks').fetchall():
            platform, external = catalog.player_identity(vid)
            catalog.capture_track(self.con, platform, dict(id=external, videoId=external, title=title,
                artists=artists, duration_seconds=(durations or {}).get(vid, 100)), 'synthetic:identity')
        self.con.commit()

    def test_spotify_catalog_can_send_actual_youtube_audio_history(self):
        self.con.execute("insert into local_audio(videoId,source_url) values('sp:123','https://music.youtube.com/watch?v=abcdefghijk')")
        self.con.commit()
        with patch.object(music,'report_play',return_value=True) as send, patch.object(music,'api') as api:
            api.return_value.get_history.return_value=[{'videoId':'abcdefghijk'}]
            feedback.listen('sp:123',10)
            feedback.listen('sp:123',10)
        send.assert_called_once_with('abcdefghijk')
        self.assertEqual(self.status('sp:123'),{'spotify':'unsupported','youtube':'confirmed'})

    def test_soundcloud_write_without_history_receipt_is_not_confirmation(self):
        with patch.object(sc,'report_play') as send,patch.object(sc,'history',return_value=[]):
            feedback.listen('sc:123',11)
        send.assert_called_once_with('123')
        self.assertEqual(self.status('sc:123'),{'soundcloud':'sent_unconfirmed'})

    def test_provider_failure_records_only_type_and_code(self):
        from urllib.error import HTTPError
        with patch.object(sc,'report_play',side_effect=HTTPError('https://secret.example/token',403,'private detail',{},None)):
            feedback.listen('sc:123',12)
        row=feedback.for_track(self.con,'sc:123')[0]
        self.assertEqual(row['status'],'failed')
        self.assertEqual(row['error'],'HTTPError:403')

    def test_failed_readback_does_not_claim_the_write_failed(self):
        with patch.object(sc,'report_play'),patch.object(sc,'history',side_effect=RuntimeError('read unavailable')):
            feedback.listen('sc:123',13)
        self.assertEqual(self.status('sc:123'),{'soundcloud':'sent_unconfirmed'})

    def test_started_or_subsecond_track_does_not_report_a_listen(self):
        with patch.object(feedback,'submit') as submit:
            player.on_event(dict(kind='early',videoId='sc:123',queue_id=14,dur=100,dwell=.5))
            submit.assert_not_called()
            player.on_event(dict(kind='early',videoId='sc:123',queue_id=15,dur=100,dwell=1))
        submit.assert_called_once_with('sc:123',15)

    def test_only_verified_same_version_is_shared_with_youtube(self):
        columns={r[1] for r in self.con.execute('pragma table_info(tracks)')}
        if 'yt_twin' not in columns:
            self.con.execute('alter table tracks add column yt_twin text')
        self.con.execute("insert into tracks(videoId,title,artists,yt_twin) values('sc:123','Pulse (Remix)','Artist','abcdefghijk')")
        self.con.execute("insert into tracks(videoId,title,artists,vtype) values('abcdefghijk','Pulse (Remix)','Artist','MUSIC_VIDEO_TYPE_ATV')")
        self.assertEqual(feedback.targets(self.con,'sc:123'),{'soundcloud':'123'})
        self.identity_facts()
        self.assertEqual(feedback.targets(self.con,'sc:123'),{'soundcloud':'123','youtube':'abcdefghijk'})
        self.con.execute("update tracks set title='Pulse' where videoId='abcdefghijk'")
        self.assertEqual(feedback.targets(self.con,'sc:123'),{'soundcloud':'123'})

    def test_explicit_like_reaches_only_exact_known_platform_copies(self):
        import spotify
        columns={r[1] for r in self.con.execute('pragma table_info(tracks)')}
        if 'yt_twin' not in columns:
            self.con.execute('alter table tracks add column yt_twin text')
        self.con.executemany('insert into tracks(videoId,title,artists,yt_twin) values(?,?,?,?)',[
            ('sc:123','Pulse (Remix)','Artist','abcdefghijk'),
            ('sp:456','Pulse (Remix)','Artist','abcdefghijk'),
            ('sp:wrong','Pulse','Artist','abcdefghijk')])
        self.con.execute("insert into tracks(videoId,title,artists,vtype) values('abcdefghijk','Pulse (Remix)','Artist','MUSIC_VIDEO_TYPE_ATV')")
        self.identity_facts()
        self.con.commit()
        with patch.object(sc,'like') as sc_like,patch.object(spotify,'call') as sp_like,patch.object(music,'api') as yt:
            player.on_rate(dict(videoId='sc:123',title='Pulse (Remix)',artists='Artist',rating='LIKE'))
        sc_like.assert_called_once_with('123')
        sp_like.assert_called_once_with('PUT','me/library',params={'uris':'spotify:track:456'})
        yt.return_value.rate_song.assert_called_once_with('abcdefghijk','LIKE')

    def test_missing_or_unknown_rating_changes_nothing(self):
        # Only LIKE and DISLIKE are ratings: anything else must not dislike the track or unlike it anywhere.
        import spotify
        vids=('sc:123','sp:456','abcdefghijk')
        self.assertEqual([list(feedback.targets(self.con,v)) for v in vids],[['soundcloud'],['spotify'],['youtube']])
        for rating in ({},{'rating':None},{'rating':'like'},{'rating':'DISLKE'},{'rating':'INDIFFERENT'}):
            for vid in vids:
                with self.subTest(rating=rating,vid=vid),patch.object(sc,'like') as like,patch.object(sc,'unlike') as unlike,\
                        patch.object(spotify,'call') as sp,patch.object(music,'api') as yt,patch.object(music,'log') as log:
                    player.on_rate(dict(videoId=vid,title='Pulse',artists='Artist',**rating))
                    like.assert_not_called();unlike.assert_not_called();sp.assert_not_called()
                    yt.return_value.rate_song.assert_not_called()
                    log.assert_called_once()
                    self.assertIn('ignored',log.call_args.args[0])
        self.assertEqual(self.con.execute('select count(*) from disliked').fetchone()[0],0)
        self.assertEqual(self.con.execute('select count(*) from liked').fetchone()[0],0)

    def test_a_soak_copy_reports_no_listen_and_no_rating_anywhere(self):
        # #617: a robot drives a soak copy, and its plays and ratings must never reach the listener's accounts.
        import player_paths
        import spotify
        self.con.execute("insert into local_audio(videoId,source_url) values('sp:123','https://music.youtube.com/watch?v=abcdefghijk')")
        self.con.commit()
        self.assertTrue(feedback.targets(self.con, 'sc:123'))
        with patch.object(player_paths, 'SOAK', True), patch.object(music, 'report_play') as yt_play, \
                patch.object(sc, 'report_play') as sc_play, patch.object(sc, 'like') as sc_like, \
                patch.object(spotify, 'call') as sp, patch.object(music, 'api') as yt:
            self.assertEqual([feedback.targets(self.con, v) for v in ('sc:123', 'sp:123', 'abcdefghijk')], [{}, {}, {}])
            feedback.listen('sc:123', 20)
            feedback.listen('sp:123', 21)
            feedback.listen('abcdefghijk', 22)
            player.on_rate(dict(videoId='sc:123', title='Pulse', artists='Artist', rating='LIKE'))
            player.on_rate(dict(videoId='abcdefghijk', title='Pulse', artists='Artist', rating='DISLIKE'))
        for sent in (yt_play, sc_play, sc_like, sp, yt.return_value.rate_song):
            sent.assert_not_called()
        self.assertEqual(self.con.execute('select count(*) from platform_feedback').fetchone()[0], 0)

    def test_catalog_duration_mismatch_cannot_mirror_feedback_on_equal_names(self):
        if 'yt_twin' not in {r[1] for r in self.con.execute('pragma table_info(tracks)')}:
            self.con.execute("alter table tracks add column yt_twin text")
        self.con.execute("insert into tracks(videoId,title,artists,yt_twin) "
                         "values('sc:123','Pulse','Artist','abcdefghijk')")
        self.con.execute("insert into tracks(videoId,title,artists,vtype) "
                         "values('abcdefghijk','Pulse','Artist','MUSIC_VIDEO_TYPE_ATV')")
        self.identity_facts({'abcdefghijk': 140})
        self.assertEqual(feedback.targets(self.con, 'sc:123'), {'soundcloud': '123'})


if __name__=='__main__':
    unittest.main()
