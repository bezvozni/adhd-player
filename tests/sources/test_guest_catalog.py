import io
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import guest_catalog
import jev_mood
import local_audio
import music
import page_bus
import server
from tests.paths import ROOT


class GuestCatalogTests(unittest.TestCase):
    def test_provider_catalogue_works_without_listener_tables_or_source_urls(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'cache') as folder:
            root = Path(folder)
            db = root / 'index.sqlite'
            audio = root / 'cache/audio/ready.m4a'
            audio.parent.mkdir(parents=True)
            audio.write_bytes(b'x' * local_audio.MIN_AUDIO_BYTES)
            with closing(sqlite3.connect(db)) as con:
                local_audio.table(con)
                jev_mood.ensure(con)
                rows = [
                    ('sc:13', 'ready', str(audio), 'https://soundcloud.com/artist/track'),
                    ('sc:14', 'ready', str(audio), 'https://soundcloud.com/artist/track/s-secret'),
                    ('sc:15', 'ready', str(audio), 'https://soundcloud.com/artist/track?secret_token=private'),
                    ('sc:16', 'ready', str(root/'missing'), 'https://soundcloud.com/artist/missing'),
                    ('sc:17', 'downloading', str(audio), 'https://soundcloud.com/artist/unfinished'),
                    ('owner:id', 'ready', str(audio), 'https://soundcloud.com/artist/track'),
                    ('AAAAAAAAAAA', 'ready', str(audio), 'https://music.youtube.com/watch?v=AAAAAAAAAAA'),
                ]
                con.executemany("insert into local_audio(videoId,state,path,source_url,title,artists) values(?,?,?,?,'Title','Artist')", rows)
                con.execute("insert into jev_mood(videoId,recipe,status,mood,confidence,energy,energy_confidence,updated) "
                            "values('sc:13',?,'ready','bright',.9,'high',.8,1)", (jev_mood.RECIPE,))
                con.commit()
            with patch.object(music, 'HERE', str(root)), patch.object(music, 'DB', str(db)):
                handler = server.Handler.__new__(server.Handler)
                handler.path = '/api/guest'
                handler._send = lambda status, data: (status, json.loads(data))
                status, result = handler.do_GET()
            self.assertEqual(status, 200)
            tracks = {t['videoId']: t for t in result['tracks']}
            self.assertEqual(set(tracks), {'sc:13','AAAAAAAAAAA'})
            self.assertEqual((tracks['sc:13']['mood'], tracks['sc:13']['energy']), ('bright','high'))
            self.assertEqual(tracks['sc:13']['audio_url'], '/api/audio?v=sc%3A13')
            self.assertNotIn('https://', json.dumps(result))
            for track in tracks.values():
                self.assertTrue(set(track) <= {'videoId','title','artists','platform','audio_url','audio_platform','mood','energy'})

    def test_genre_comes_from_any_discovery_page_but_not_from_the_account_library(self):
        # #166: capture_page writes 'discovery:<kind>'; SoundCloud related tracks and playlists carry a genre too.
        import catalog
        with tempfile.TemporaryDirectory(dir=ROOT / 'cache') as folder:
            root = Path(folder)
            db = root / 'index.sqlite'
            audio = root / 'cache/audio/ready.m4a'
            audio.parent.mkdir(parents=True)
            audio.write_bytes(b'x' * local_audio.MIN_AUDIO_BYTES)
            observed = {'21': ('discovery:related', 'Drum & Bass'), '22': ('discovery:playlist', 'Techno'),
                        '23': ('discovery:search', 'House'), '24': ('api:liked:track', 'Ambient')}
            with closing(sqlite3.connect(db)) as con:
                local_audio.table(con)
                catalog.ensure(con)
                for identifier, (source, genre) in observed.items():
                    con.execute("insert into local_audio(videoId,state,path,source_url,title,artists) "
                                "values(?,'ready',?,?,'Title','Artist')",
                                ('sc:' + identifier, str(audio), f'https://soundcloud.com/artist/track-{identifier}'))
                    catalog.capture_track(con, 'soundcloud', {'id': int(identifier), 'title': 'Title', 'genre': genre}, source)
                con.commit()
            with patch.object(music, 'HERE', str(root)), patch.object(music, 'DB', str(db)):
                result = guest_catalog.tracks()
        genres = {t['videoId']: t.get('genre') for t in result}
        self.assertEqual(genres, {'sc:21': 'Drum & Bass', 'sc:22': 'Techno', 'sc:23': 'House', 'sc:24': None})

    def test_drive_archived_recordings_reach_the_guest_without_disk_paths(self):
        # M03: with the Drive backend every ready row has path=null; the guest still gets playable choices.
        import drive_audio
        with tempfile.TemporaryDirectory(dir=ROOT / 'cache') as folder:
            root = Path(folder)
            db = root / 'index.sqlite'
            with closing(sqlite3.connect(db)) as con:
                local_audio.table(con)
                drive_audio.table(con)
                con.executemany("insert into local_audio(videoId,state,path,source_url,title,artists) values(?,?,null,?,'Title','Artist')", [
                    ('BBBBBBBBBBB', 'ready', 'https://music.youtube.com/watch?v=BBBBBBBBBBB'),
                    ('CCCCCCCCCCC', 'ready', 'https://music.youtube.com/watch?v=CCCCCCCCCCC'),
                ])
                con.execute("insert into drive_audio values('BBBBBBBBBBB','private-drive-id','b.m4a',10,?,200,1)", ('0' * 64,))
                con.commit()
            with patch.object(music, 'HERE', str(root)), patch.object(music, 'DB', str(db)):
                result = guest_catalog.tracks()
        self.assertEqual([t['videoId'] for t in result], ['BBBBBBBBBBB'])  # CCC has neither a file nor a Drive copy
        self.assertEqual(result[0]['audio_url'], '/api/audio?v=BBBBBBBBBBB')
        self.assertEqual(result[0]['duration_s'], 200)
        self.assertNotIn('private-drive-id', json.dumps(result))
        self.assertNotIn('https://', json.dumps(result))

    def test_guest_activation_is_memory_only_and_same_origin(self):
        def activate(origin):
            handler = server.Handler.__new__(server.Handler)
            handler.path = '/api/guest-active'
            body = b'{"pid":"guest-unit"}'
            handler.rfile = io.BytesIO(body)
            handler.headers = {'Content-Length': str(len(body)), 'Origin': origin}
            handler._send = lambda status, *args: status
            return handler.do_POST()

        with patch.object(sqlite3, 'connect', side_effect=AssertionError('guest activation accessed the DB')), \
                patch.object(page_bus, '_active', ['previous']), patch.object(page_bus, '_queues', {}):
            self.assertEqual(activate('https://example.org'), 403)
            self.assertEqual(page_bus._active[0], 'previous')
            self.assertEqual(activate(f'http://127.0.0.1:{server.PORT}'), 200)
            self.assertEqual(page_bus._active[0], 'guest-unit')
