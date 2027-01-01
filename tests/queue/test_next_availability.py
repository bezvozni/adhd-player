"""One request for the next tracks reads what is playable once (issue 72).

Before, every chunk of 96 candidates reloaded every ready recording and every Drive registration, and the
status numbers cost one stat() per ready recording. The readiness logic of that time is kept below under
test-only names. The player must give the same playable tracks in the same order, the same status numbers and
the same Drive prefetch requests as that logic, with a number of SQL statements and stat() calls that follows
the options it considers and not the size of the tables.
"""
import hashlib
import itertools
import os
import random
import re
import secrets
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

import catalog
import diversity
import drive_audio
import local_audio
import music
import play_queue
import player
import retention
import source_graph
from tests.paths import ROOT

NOW = 1800000000
SIZE = 16          # bytes of one synthetic Drive recording
BAD_TITLE = ' (Cover)'


# ---- the readiness logic before issue 72, copied as it was; only here, never in the player ----

def _old_recordings(con):
    if not con.execute("select 1 from sqlite_master where name='drive_audio'").fetchone():
        return {}
    return {row[0]: dict(zip(('name', 'file_id', 'size', 'sha256', 'duration'), row[1:]))
            for row in con.execute('select videoId,name,file_id,size,sha256,duration from drive_audio')}


def _old_ready_tracks(con, tracks):
    with music._lock:
        local_audio.table(con)
        rows = {v: (p, u) for v, p, u in con.execute("select videoId,path,source_url from local_audio where state='ready'")}
        cloud = _old_recordings(con)
        cloud_primary = drive_audio.primary(con)
    ready = []
    prefetched = 0
    for track in tracks:
        vid = track['videoId']
        if vid in cloud:
            if vid not in rows:
                continue
            facts = cloud[vid]
            if drive_audio.available(facts):
                ready.append(dict(track, audio_url='/api/audio?v=' + quote(vid, safe=''),
                                  audio_storage='google_drive', duration_s=facts['duration']))
            elif prefetched < 2:
                drive_audio.prefetch(facts)
                prefetched += 1
            continue
        if cloud_primary:
            continue
        if vid not in rows:
            continue
        path, url = rows[vid]
        path = local_audio.complete_path(path)
        if not path:
            continue
        ready.append(local_audio.with_audio(track, path, url))
    return ready


def _old_status(con, exclude=(), *_added_later):
    with music._lock:
        local_audio.table(con)
        files = con.execute("select videoId,path,retained from local_audio where state='ready'").fetchall()
        cloud = _old_recordings(con)
        cloud_primary = drive_audio.primary(con)
    complete = [(vid, keep) for vid, p, keep in files
                if (drive_audio.available(cloud[vid]) if vid in cloud else
                    not cloud_primary and p and local_audio._safe_path(p).is_file())]
    available = [vid for vid, _ in complete if vid not in exclude]
    return {'prepared': sum(not keep for _, keep in complete), 'library': sum(bool(keep) for _, keep in complete),
            'available': len(available),
            'primary_available': sum(not vid.startswith('sc:') for vid in available),
            'draft_available': sum(not keep and vid not in exclude for vid, keep in complete),
            'primary_draft_available': sum(not keep and vid not in exclude and not vid.startswith('sc:')
                                           for vid, keep in complete),
            **local_audio.download_progress(),
            'reserve_target': local_audio.READY_RESERVE}


def _old_exploration_options(con, current, blocked, parked, plan, profile, *_added_later):
    mode = player.selection_mode()
    with music._lock:
        source_by_id = dict(con.execute('select videoId,source from pool'))   # read by the caller before issue #292
        top_rows = player._top_source_candidates(con, blocked) if mode == 'source_only' else []
        rows = con.execute('''select a.videoId,a.title,a.artists from local_audio a
            left join disliked d on d.videoId=a.videoId where a.state='ready' and a.retained=0 and d.videoId is null
            order by a.updated desc''').fetchall()
        anchor = con.execute('select title,artists from tracks where videoId=? union all '
                             'select title,artists from local_audio where videoId=? limit 1', (current, current)).fetchone()
    top_ids = {r[0] for r in top_rows}
    rows = [row for row in rows if row[0] not in blocked and row[0] not in top_ids]
    reserve = plan['discovery_reserve']
    pool_target = max(reserve * 12, player._EXPLORATION_POOL)
    if plan['skip_burst'] or len(rows) + len(top_rows) > reserve:
        random.Random(current).shuffle(rows)
    combined_rows = top_rows + rows
    options = []
    for start in range(0, len(combined_rows), pool_target):
        chunk = [dict(videoId=vid, title=title, artists=artists, source=source_by_id.get(vid) or '',
                      platform=catalog.player_identity(vid)[0])
                 for vid, title, artists in combined_rows[start:start + pool_target]
                 if not music.title_rules_fail(title, artists or '')]
        if chunk:
            options.extend(_old_ready_tracks(con, chunk))
        if len(options) >= pool_target:
            break
    with music._lock:
        real_src = player._real_sources(con, [t['videoId'] for t in options])
    cluster_by_id = {
        t['videoId']: real_src.get(t['videoId']) or (t['source'] if t['source'] not in player._GENERIC_SOURCES else '')
        for t in options
    }
    options = player._discovery_order(options, source_key=lambda t: cluster_by_id.get(t['videoId']) or t['source'])[:pool_target]
    if len(options) < reserve:
        options.extend(local_audio.library_tracks(con, n=reserve - len(options),
                                                  exclude=parked | {current} | {t['videoId'] for t in options}))
    bets = retention.pick(con, [dict(t) for t in options], len(options), lock=music._lock, sampling=False,
                          trust=profile['selection_trust']/100, probe_moments=plan['rapid_skipping'], mode=mode)
    chosen = player._diverse_pick(bets, reserve, cluster_by_id, reserve_explore=(mode == 'source_only'))
    reference = (dict(videoId=current, title=anchor[0], artists=anchor[1], source=source_by_id.get(current) or '')
                 if anchor else None)
    distances = diversity.probe_distances(con, chosen, reference, music._lock) if chosen else {}
    by_id = {t['videoId']: t for t in chosen}
    with music._lock:
        artwork = catalog.artwork_urls(con, by_id)
        return [dict(t, queue_id=-(secrets.randbits(52) or 1),
                     exploratory=bool(plan['skip_burst']) or profile['selection_trust']<=50,
                     distances=distances[t['videoId']], sources=source_graph.sources_for(con, t['videoId']),
                     start_fraction=player._start_fraction(t, plan['rapid_skipping']),
                     excerpt=t['videoId'].startswith('tt:'), artwork_urls=artwork.get(t['videoId'], [])) for t in chosen]


OLD_LOGIC = ((local_audio, 'ready_tracks', _old_ready_tracks), (local_audio, 'status', _old_status),
             (player, '_exploration_options', _old_exploration_options))


# ---- synthetic libraries ----

def video_id(i):
    return 'sc:%d' % i if i % 9 == 4 else 'v%010d' % i


def drive_facts(i):
    vid = video_id(i)
    return dict(name='%d.m4a' % i, file_id='f%d' % i, size=SIZE,
                sha256=hashlib.sha256(vid.encode()).hexdigest(), duration=120.0 + i % 90)


def audio_rows(n, path=lambda i: None):
    """Ready recordings, newest last; a few are not ready, retained, or carry a title the rules reject."""
    return [(video_id(i), 'error' if i % 97 == 5 else 'ready', path(i),
             'Track %d' % i + (BAD_TITLE if i % 31 == 7 else ''), 'Artist %d' % (i % 400),
             'https://media.example/%d' % i, int(i % 53 == 8), float(i)) for i in range(n)]


def fill_common(con, n):
    """Rows every library needs: a few disliked, recently played and unplayable recordings."""
    con.executemany('insert into disliked(videoId,title) values(?,?)',
                    [(video_id(i), 'Track %d' % i) for i in range(n) if i % 113 == 3])
    con.executemany("insert into served values(?,datetime('now'))",
                    [(video_id(i),) for i in range(n) if i % 127 == 9])
    con.executemany("insert into unplayable values(?,datetime('now'))",
                    [(video_id(i),) for i in range(n) if i % 1009 == 1])


class Library(unittest.TestCase):
    """A scratch player home: its own database, audio folders, Drive disk cache and RAM cache."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='next-availability-', dir=ROOT / 'cache')
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.disk = self.home / 'drive-audio'
        self.disk.mkdir()

        def no_drive(*args):
            raise AssertionError('a test must not ask Drive for audio')
        self.ram = drive_audio.AudioRAM(loader=no_drive)
        self.prefetched = []
        for target, name, value in (
                (music, 'HERE', str(self.home)), (music, 'DB', str(self.home / 'seed.sqlite')),
                (music, '_dis_cache', dict(at=0.0, ids=set(), titles=set(), pairs=set())),
                (drive_audio, 'DISK', self.disk), (drive_audio, 'RAM', self.ram),
                (drive_audio, 'prefetch', lambda facts: self.prefetched.append(facts['file_id']))):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        clock = patch.object(player.time, 'time', return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)
        self.assertTrue(music.title_rules_fail('Track 7' + BAD_TITLE, ''))

    def seed(self):
        con = music.db()
        player._tables(con)
        local_audio.table(con)
        drive_audio.table(con)
        return con

    def drive_library(self, n, every=50):
        """n recordings on Drive, the only store. One in `every` is in the disk cache (2% unless told), a few
        are only in RAM, and a few have a file of the wrong size or a half-written file, which do not count."""
        with closing(self.seed()) as con:
            con.executemany('insert into local_audio(videoId,state,path,title,artists,source_url,retained,updated) '
                            'values(?,?,?,?,?,?,?,?)', audio_rows(n))
            facts = [drive_facts(i) for i in range(n)]
            con.executemany('insert into drive_audio values(?,?,?,?,?,?,1)',
                            [(video_id(i), f['file_id'], f['name'], f['size'], f['sha256'], f['duration'])
                             for i, f in enumerate(facts)])
            fill_common(con, n)
            drive_audio.enable(con)
            con.commit()
        for i, f in enumerate(facts):
            name = f['sha256'] + '.m4a'
            if i % every == 0:
                (self.disk / name).write_bytes(b'a' * SIZE)
            elif i % 1000 == 25:
                self.ram.entries[(f['file_id'], f['sha256'], f['size'])] = b'a' * SIZE
            elif i % 1000 == 26:
                (self.disk / name).write_bytes(b'a' * (SIZE + 1))
            elif i % 1000 == 27:
                (self.disk / (name + '.part')).write_bytes(b'a' * SIZE)
        (self.disk / 'notes.txt').write_text('not a recording', encoding='utf-8')

    def local_library(self, n):
        """n recordings kept as local files, Drive not primary: complete, truncated and missing files, rows
        without a path, and every fifth recording registered on Drive (cached on disk, in RAM, or not at all)."""
        storage = self.home / 'cache' / 'audio'
        registered = [i for i in range(n) if i % 5 == 0]

        def path(i):
            return None if i % 5 == 0 or i % 8 == 7 else str(storage / str(i) / 'audio.m4a')
        with closing(self.seed()) as con:
            con.executemany('insert into local_audio(videoId,state,path,title,artists,source_url,retained,updated) '
                            'values(?,?,?,?,?,?,?,?)', audio_rows(n, path))
            con.executemany('insert into drive_audio values(?,?,?,?,?,?,1)',
                            [(video_id(i), f['file_id'], f['name'], f['size'], f['sha256'], f['duration'])
                             for i, f in ((i, drive_facts(i)) for i in registered)])
            fill_common(con, n)
            con.commit()
        for i in range(n):
            if path(i) and i % 4 != 2:               # i % 4 == 2: the file is missing
                file = Path(path(i))
                file.parent.mkdir(parents=True)
                file.write_bytes(b'a' * (5 if i % 8 == 3 else 2048))
                if i % 4 == 0:
                    file.with_name('source.json').write_text('{"duration": %d}' % (100 + i), encoding='utf-8')
        for i in registered:
            f = drive_facts(i)
            if i % 10 == 0:
                (self.disk / (f['sha256'] + '.m4a')).write_bytes(b'a' * SIZE)
            elif i % 40 == 5:
                self.ram.entries[(f['file_id'], f['sha256'], f['size'])] = b'a' * SIZE

    def copy(self, name):
        """An identical database per run: a request also writes (queue policy), so runs must not share one."""
        target = self.home / name
        with closing(sqlite3.connect(music.DB)) as source, closing(sqlite3.connect(target)) as copy:
            source.backup(copy)
        return str(target)

    def request(self, old, name, prepare=None, trust=None, **kwargs):
        """One next_tracks() on a fresh copy of the seed database, with the old or the present logic.
        Returns (answer, Drive prefetch requests in order). The ids of the offered options are random in the
        player and break ties in its ordering, so here they count up from -1 in both runs."""
        self.prefetched.clear()
        with ExitStack() as stack:
            stack.enter_context(patch.object(music, 'DB', self.copy(name)))
            if prepare:
                with closing(music.db()) as con:
                    prepare(con)
                    con.commit()
            if trust is not None:
                stack.enter_context(patch.object(play_queue, 'trust_profile', return_value={
                    'selection_trust': trust, 'selection_depth': 1, 'selection_metrics': {}}))
            stack.enter_context(patch.object(secrets, 'randbits', lambda bits, ids=itertools.count(1): next(ids)))
            for target, attribute, function in OLD_LOGIC if old else ():
                stack.enter_context(patch.object(target, attribute, function))
            answer = player.next_tracks(**kwargs)
        return answer, list(self.prefetched)

    def assert_same_offer(self, new, old):
        """The same answer as the old logic, which offered no spares (#441). The spares come on top: none of them is
        offered already, and the options and their order stay what they were, so the page chooses as before."""
        self.assertEqual(old.get('spare'), [])
        offered = {t['videoId'] for t in new['tracks'] + new['exploration']}
        self.assertFalse(offered & {t['videoId'] for t in new['spare']})
        self.assertLessEqual(len(new['spare']), player.SPARE_OPTIONS)
        self.assertEqual({**new, 'spare': []}, old)

    def assert_same_request(self, label, **kwargs):
        old, old_prefetch = self.request(True, label + '-old.sqlite', **kwargs)
        new, new_prefetch = self.request(False, label + '-new.sqlite', **kwargs)
        self.assertEqual([t['videoId'] for t in new['exploration']], [t['videoId'] for t in old['exploration']])
        self.assert_same_offer(new, old)
        # #518: the same recordings asked from Drive in the same order, but only the first COLD_PREFETCH of them:
        # the queue holds 8, and kept tracks (none here) are asked first.
        # A committed track's own request (not the walk's) may come after them.
        self.assertEqual(new_prefetch[:player.COLD_PREFETCH], old_prefetch[:player.COLD_PREFETCH])
        self.assertLessEqual(set(new_prefetch), set(old_prefetch))
        self.old_prefetch = old_prefetch
        return new, new_prefetch


class SamePlayableTracks(Library):
    def test_drive_library_offers_the_same_tracks_and_prefetches_the_same_recordings(self):
        self.drive_library(1500, every=10)       # enough cached recordings: the walk stops after a few chunks
        for current in ('v0000000033', 'v0000000034'):
            with self.subTest(current=current):
                view, prefetch = self.assert_same_request('dense' + current, current=current, view=True, explore=True)
                self.assertEqual(len(view['exploration']), view['discovery_reserve'])
                self.assertEqual(len(view['spare']), player.SPARE_OPTIONS, 'a burst of skips has spares (#441)')
                self.assertTrue(all(t.get('spare') for t in view['spare']))
                self.assertTrue(all(t['audio_storage'] == 'google_drive' for t in view['exploration'] + view['spare']))
                self.assertGreater(len(self.old_prefetch), 2)     # several chunks were walked, two requests for each
                self.assertEqual(len(prefetch), min(len(self.old_prefetch), player.COLD_PREFETCH))

    def test_sparse_drive_library_is_walked_to_the_end_the_same_way(self):
        self.drive_library(2000)                 # 2% cached: fewer than one pool, every chunk is visited
        view, prefetch = self.assert_same_request('sparse', current='v0000000033', view=True, explore=True)
        self.assertEqual(len(view['exploration']), view['discovery_reserve'])
        self.assertGreater(len(self.old_prefetch), 30)
        self.assertEqual(len(prefetch), player.COLD_PREFETCH, 'of the many cold recordings walked, a few are asked (#518)')

    def test_drive_library_with_a_committed_queue_and_a_trusted_selection(self):
        self.drive_library(1500, every=10)
        queued = [dict(videoId=video_id(i), title='Track %d' % i, artists='Artist %d' % (i % 400))
                  for i in (100, 101, 150, 160)]       # in the disk cache, not cached, and two more in the cache

        def commit(con):
            play_queue.append(con, queued, len(queued))
        view, _ = self.assert_same_request('queued', prepare=commit, trust=70, current='v0000000033',
                                           view=True, explore=True)
        self.assertEqual([t['videoId'] for t in view['tracks']], [video_id(100)])
        self.assertEqual([t['videoId'] for t in view['exploration'][:2]], [video_id(150), video_id(160)])

    def test_a_ready_recording_missing_on_drive_never_adds_a_prefetch(self):
        """Drive as the only store means every ready recording is registered there. If one is not, the offered
        tracks are still the same; the walk may ask Drive for fewer recordings than before, never for more."""
        self.drive_library(1500, every=10)
        with closing(music.db()) as con:
            con.executemany('delete from drive_audio where videoId=?', [(video_id(i),) for i in range(1, 1500, 7)])
            con.commit()
        old, old_prefetch = self.request(True, 'gaps-old.sqlite', current='v0000000033', view=True, explore=True)
        new, new_prefetch = self.request(False, 'gaps-new.sqlite', current='v0000000033', view=True, explore=True)
        self.assert_same_offer(new, old)
        self.assertTrue(new_prefetch)
        self.assertLessEqual(set(new_prefetch), set(old_prefetch))
        self.assertLessEqual(len(new_prefetch), len(old_prefetch))

    def test_local_files_offer_the_same_tracks(self):
        self.local_library(400)
        for current in ('v0000000033', 'v0000000034'):
            with self.subTest(current=current):
                view, _ = self.assert_same_request('local' + current, current=current, view=True, explore=True)
                self.assertEqual(len(view['exploration']), view['discovery_reserve'])

    def test_a_small_and_an_empty_library(self):
        self.drive_library(40)
        self.assert_same_request('small', current='v0000000033', view=True, explore=True)
        with closing(music.db()) as con:
            con.execute('delete from local_audio')
            con.commit()
        view, prefetch = self.assert_same_request('empty', current='v0000000033', view=True, explore=True)
        self.assertEqual((view['exploration'], prefetch), ([], []))

    def test_the_request_that_fills_the_queue_is_unchanged(self):
        self.local_library(60)
        pool = [dict(videoId=video_id(i), title='Track %d' % i, artists='Artist %d' % (i % 400)) for i in range(60)]
        with patch.object(music, 'pool_ready', return_value=pool), patch.object(local_audio, 'prepare'), \
             patch.object(retention, 'pick', side_effect=lambda con, tracks, n, **kw: [dict(t) for t in tracks[:n]]):
            old, old_prefetch = self.request(True, 'fill-old.sqlite', n=3, view=True)
            new, new_prefetch = self.request(False, 'fill-new.sqlite', n=3, view=True)
        self.assertTrue(new['tracks'])
        self.assertEqual(new, old)
        self.assertEqual(new_prefetch, old_prefetch)


class SameNumbers(Library):
    def numbers(self, exclude):
        with closing(music.db()) as con:
            old = _old_status(con, exclude)
            new = local_audio.status(con, exclude)
        self.assertEqual(new, old)
        return new

    def tracks(self, n):
        asked = [dict(videoId=video_id(i), title='Track %d' % i) for i in range(n)]
        return asked + [dict(videoId='unknown'), dict(asked[0], title='asked twice')]

    def test_status_counts_the_same_drive_recordings(self):
        self.drive_library(1500)
        every = self.numbers(())
        self.assertEqual(every['available'], every['prepared'] + every['library'])
        self.assertGreater(every['library'], 0)
        self.assertGreater(every['available'], every['primary_available'])
        some = self.numbers({video_id(i) for i in range(0, 1500, 100)})
        self.assertLess(some['available'], every['available'])

    def test_status_counts_the_same_local_files(self):
        self.local_library(400)
        every = self.numbers(())
        self.assertGreater(every['library'], 0)
        self.assertGreater(every['available'], every['primary_available'])
        self.assertLess(self.numbers({video_id(i) for i in range(0, 400, 4)})['available'], every['available'])

    def test_status_without_any_drive_registration(self):
        self.local_library(60)
        with closing(music.db()) as con:
            con.execute('drop table drive_audio')
            con.commit()
        self.assertGreater(self.numbers(())['available'], 0)

    def same_ready_tracks(self, n):
        with closing(music.db()) as con:
            for asked in (self.tracks(n), self.tracks(n)[40:43], []):
                self.prefetched.clear()
                old = _old_ready_tracks(con, asked)
                old_prefetch = list(self.prefetched)
                self.prefetched.clear()
                self.assertEqual(local_audio.ready_tracks(con, asked), old)
                self.assertEqual(self.prefetched, old_prefetch)
            self.assertTrue(_old_ready_tracks(con, self.tracks(n)))

    def test_ready_tracks_answers_the_same_for_drive_recordings(self):
        self.drive_library(600)
        self.same_ready_tracks(600)

    def test_ready_tracks_answers_the_same_for_local_files(self):
        self.local_library(400)
        self.same_ready_tracks(400)

    def test_ready_tracks_answers_the_same_when_asked_about_most_of_the_library(self):
        self.local_library(400)
        with patch.object(local_audio, 'KEYED_LOOKUPS', 2):      # more ids than this: one pass over the tables
            self.same_ready_tracks(400)


class BoundedWork(Library):
    def test_55000_ready_recordings_cost_no_more_than_the_options_considered(self):
        ready = 55000
        self.drive_library(ready)
        statements, stats, listings = [], [], []
        connect, real_stat, real_scandir = music.db, os.stat, os.scandir

        def traced():
            con = connect()
            con.set_trace_callback(statements.append)
            return con

        def stat(*args, **kwargs):
            stats.append(args[0])
            return real_stat(*args, **kwargs)

        def scandir(*args, **kwargs):
            listings.append(args)
            return real_scandir(*args, **kwargs)
        with patch.object(music, 'DB', self.copy('large.sqlite')), patch.object(music, 'db', traced), \
             patch.object(os, 'stat', stat), patch.object(os, 'scandir', scandir), \
             patch.object(local_audio, 'ready_tracks', wraps=local_audio.ready_tracks) as ready_tracks:
            view = player.next_tracks(current='v0000000033', view=True, explore=True)
        options = view['exploration']
        self.assertEqual(len(options), view['discovery_reserve'])
        self.assertTrue(all(t['audio_storage'] == 'google_drive' for t in options))
        # The request considers a pool of this many playable candidates and returns the best few of them.
        pool = max(view['discovery_reserve'] * 12, player._EXPLORATION_POOL)
        audio_sql = [s for s in statements if re.search(r'\b(local_audio|drive_audio)\b', s)]
        whole_tables = [s for s in audio_sql
                        if re.fullmatch(r"select [\w,]+ from (local_audio|drive_audio)( where state='ready')?", s.strip())]
        work = dict(audio_statements=len(audio_sql), statements=len(statements), stat_calls=len(stats),
                    listings=len(listings), ready_tracks_calls=ready_tracks.call_count, whole_tables=len(whole_tables))
        # Before: two whole-table reads per chunk of candidates (about 50 chunks here) and one stat() per ready
        # recording. Now: a fixed number of statements, one directory listing, and one stat() per candidate in
        # the pool (the last chunk may bring up to one more pool of them). The list of candidates itself is
        # still read once per request: the order of the options depends on all of it.
        self.assertEqual(whole_tables, [], work)
        self.assertLessEqual(len(audio_sql), 30, work)
        self.assertLessEqual(len(stats), 2 * pool + 20, work)
        self.assertLessEqual(len(listings), 1, work)
        self.assertLessEqual(ready_tracks.call_count, 2, work)
        self.assertGreater(len(self.prefetched), 2, work)
        self.assertLess(len(stats) + len(statements), ready // 50, work)


if __name__ == '__main__':
    unittest.main()
