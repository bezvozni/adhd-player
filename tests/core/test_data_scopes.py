"""M37/M38: catalog facts vs one listener's private data in the shared SQLite file."""
import json
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import audio_features
import catalog
import data_scopes
import drive_audio
import intro
import local_audio
import music
import player
import recommendation_archive
from tests.paths import ROOT

CREATE_TABLE = re.compile(r'\bcreate\s+(?:virtual\s+)?table\s+(?:if\s+not\s+exists\s+)?["`\[]?([A-Za-z_]\w*)', re.I)


def created_tables():
    """{table: files} for every `create table` in the player's Python sources; tests build their own scratch tables."""
    listed = subprocess.run(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard', '--', '*.py'],
                            cwd=ROOT, capture_output=True, check=True).stdout.decode('utf-8').split('\0')
    found = {}
    for name in listed:
        if not name or name.startswith('tests/') or not (ROOT / name).is_file():
            continue
        for match in CREATE_TABLE.finditer((ROOT / name).read_text(encoding='utf-8')):
            found.setdefault(match.group(1), set()).add(name)
    return found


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
        created = created_tables()
        unscoped = {table: sorted(files) for table, files in created.items()
                    if data_scopes.scope(table) == 'unclassified'}
        self.assertEqual(unscoped, {}, 'a new table needs a scope in data_scopes.py')
        scoped = data_scopes.CATALOG | data_scopes.PRIVATE | data_scopes.LOCAL
        self.assertEqual(scoped - set(created), data_scopes.LEGACY,
                         'the sources create every scoped table except the legacy names (the scan sees them all)')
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

    def test_forget_private_drops_recommendation_history_and_keeps_the_audio_archive(self):
        local_audio.table(self.con)
        audio_features.ensure(self.con)
        recommendation_archive.ensure(self.con)
        music.emb_table(self.con)
        drive_audio.register_verified(self.con, 'v1', dict(name='Artist - Momentum.m4a', file_id='f1', size=1000,
                                                           sha256='0' * 64, duration=180.0))
        drive_audio.enable(self.con)
        self.con.execute("insert into recommendation_seen values('home','v1',1,0)")
        self.con.execute("insert into recommendation_source_edges values('home','mix',1,1)")
        self.con.execute("insert into recommendation_audio(videoId,updated) values('v1',1)")
        self.con.execute("insert into audio_retention values('v1','cache/audio/v1.m4a','library/v1/audio.m4a')")
        self.con.execute("insert into audio_features(videoId,recipe,created) values('v1','synthetic',1)")
        self.con.execute("insert into emb values('v1',x'00',datetime('now'))")
        self.con.commit()
        removed = data_scopes.forget_private(self.con, self.home / 'backup.sqlite')
        count = lambda table: self.con.execute(f'select count(*) from {table}').fetchone()[0]
        for table in ('recommendation_frontier', 'recommendation_seen', 'recommendation_source_edges',
                      'recommendation_audio'):
            self.assertIn(table, removed)
            self.assertEqual(count(table), 0, f"{table} is the listener's recommendation history")
        for table in ('drive_audio', 'audio_storage', 'audio_retention', 'audio_features', 'emb'):
            self.assertNotIn(table, removed)
            self.assertEqual(count(table), 1, f'forget-private keeps {table}')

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
