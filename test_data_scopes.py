"""M37/M38: catalog facts vs one listener's private data in the shared SQLite file."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import catalog
import data_scopes
import intro
import music
import player

ROOT = Path(__file__).resolve().parent


class DataScopeTests(unittest.TestCase):
    def setUp(self):
        (ROOT / 'cache').mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(prefix='test-', dir=ROOT / 'cache')
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / 'cache').mkdir()
        for name, value in {'DB': str(self.home / 'cache' / 'music.sqlite'), 'HERE': str(self.home)}.items():
            p = patch.object(music, name, value)
            p.start(); self.addCleanup(p.stop)
        self.con = music.db()
        self.addCleanup(self.con.close)
        player._tables(self.con)
        music.pool_table(self.con)
        intro.ensure(self.con)
        catalog.ensure(self.con)
        self.con.execute("insert into tracks(videoId,title,artists,verdict,reason) values('v1','Momentum','Artist','ok','the owner in dev mode: fire')")
        self.con.execute("insert into liked values('v1','Momentum','Artist','2026-12-01')")
        self.con.execute("insert into plays(videoId,title,outcome,at) values('v1','Momentum','done',datetime('now'))")
        a = self.con.execute("insert into catalog_entity(platform,kind,external_id,title) values('youtube','track','v1','Momentum')").lastrowid
        b = self.con.execute("insert into catalog_entity(platform,kind,external_id,title) values('youtube','artist','UC1','Artist')").lastrowid
        public = self.con.execute("insert into catalog_observation(entity_id,source,digest,metadata_json,first_seen,last_seen) values(?,?,?,?,1,1)",
                                  (a, 'youtube:get_song', 'd1', '{}')).lastrowid
        mine = self.con.execute("insert into catalog_observation(entity_id,source,digest,metadata_json,first_seen,last_seen) values(?,?,?,?,1,1)",
                                (a, 'spotify:me/tracks', 'd2', '{}')).lastrowid
        self.con.executemany("insert into catalog_relation(observation_id,relation,target_id,metadata_json) values(?,?,?,'{}')",
                             [(public, 'artist', b), (mine, 'saved_by_listener', b)])
        self.con.commit()

    def test_every_table_the_code_creates_has_a_scope(self):
        report = data_scopes.report(self.con)
        self.assertEqual(report['unclassified'], {}, 'a new table needs a scope in data_scopes.py')
        self.assertIn('tracks', report['catalog'])
        self.assertIn('plays', report['private'])

    def test_export_private_has_listener_data_and_no_catalog(self):
        out = self.home / 'private.json'
        counts = data_scopes.export_private(self.con, out)
        data = json.loads(out.read_text(encoding='utf-8'))['tables']
        self.assertEqual(counts['liked'], 1)
        self.assertEqual(data['plays'][0]['videoId'], 'v1')
        self.assertNotIn('tracks', data)
        self.assertNotIn('catalog_entity', data)

    def test_forget_private_keeps_catalog_and_writes_a_backup_first(self):
        backup = self.home / 'backup.sqlite'
        removed = data_scopes.forget_private(self.con, backup)
        self.assertEqual(removed['liked'], 1)
        self.assertEqual(self.con.execute('select count(*) from liked').fetchone()[0], 0)
        self.assertEqual(self.con.execute('select count(*) from plays').fetchone()[0], 0)
        self.assertEqual(self.con.execute('select count(*) from tracks').fetchone()[0], 1)
        self.assertEqual(self.con.execute('select count(*) from catalog_entity').fetchone()[0], 2)
        with closing(sqlite3.connect(backup)) as old:
            self.assertEqual(old.execute('select count(*) from liked').fetchone()[0], 1, 'the backup can restore it')

    def test_catalog_copy_is_depersonalized(self):
        out = self.home / 'catalog.sqlite'
        data_scopes.export_catalog(self.con, out)
        with closing(sqlite3.connect(out)) as copy:
            names = {r[0] for r in copy.execute("select name from sqlite_master where type='table'")}
            self.assertTrue({'tracks', 'catalog_entity', 'catalog_observation'} <= names)
            self.assertFalse(names & (data_scopes.PRIVATE | {'liked', 'plays'}))
            columns = {r[1] for r in copy.execute('pragma table_info(tracks)')}
            self.assertNotIn('verdict', columns)
            self.assertNotIn('reason', columns)
            self.assertEqual(copy.execute('select title from tracks').fetchall(), [('Momentum',)])
            self.assertEqual([r[0] for r in copy.execute('select source from catalog_observation')], ['youtube:get_song'])
            self.assertEqual([r[0] for r in copy.execute('select relation from catalog_relation')], ['artist'])
        with self.assertRaises(FileExistsError):
            data_scopes.export_catalog(self.con, out)

    def test_cli_report_and_forget_needs_yes(self):
        with patch('sys.stdout') as stdout:
            data_scopes.main(['report', '--db', music.DB])
        with self.assertRaises(SystemExit), patch('sys.stderr'):
            data_scopes.main(['forget-private', '--db', music.DB])
        self.assertEqual(self.con.execute('select count(*) from liked').fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main()
